"""What a database contains, read from its catalog: schemas (MySQL: databases), the tables,
views, routines and sequences of a schema, a table's columns, indexes and foreign keys,
and the DDL of an object where the database can give it.

* PostgreSQL — ``pg_catalog`` (materialized views, sequences, functions and procedures;
  objects of extensions left out); a table's DDL is put together from the catalog.
* MySQL / MariaDB — ``information_schema`` (MariaDB's sequences too) and ``SHOW CREATE``.
* SQLite — ``sqlite_master`` and ``PRAGMA table_info / index_list / index_info /
  foreign_key_list``.

Every function takes an open DB-API connection of its dialect; the results are plain JSON
values (the backend sends them to the editor as they are).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

MYSQL_SYSTEM = frozenset({"information_schema", "performance_schema", "mysql", "sys"})

KINDS = ("tables", "views", "matviews", "functions", "sequences")

_PLAIN = re.compile(r"^[a-z_][a-z0-9_$]*$")
_PG_RESERVED = frozenset(
    """all analyse analyze and any array as asc asymmetric both case cast check collate column
    constraint create current_catalog current_date current_role current_time
    current_timestamp current_user default deferrable desc distinct do else end except false
    fetch for foreign from grant group having in initially intersect into lateral leading
    limit localtime localtimestamp not null offset on only or order placing primary
    references returning select session_user some symmetric system_user table then to
    trailing true union unique user using variadic when where window with""".split()
)


def empty_objects() -> dict[str, list[dict[str, Any]]]:
    return {k: [] for k in KINDS}


def pg_ident(name: str) -> str:
    if _PLAIN.match(name) and name not in _PG_RESERVED:
        return name
    return '"' + name.replace('"', '""') + '"'


def mysql_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def sqlite_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def index_columns(indexdef: str) -> list[str]:
    """The column list of ``CREATE INDEX … USING btree (a, lower(b))`` → ``["a",
    "lower(b)"]``."""
    i = indexdef.find(" USING ")
    i = indexdef.find("(", i if i >= 0 else 0)
    if i < 0:
        return []
    depth, start, out = 0, i + 1, []
    quote = False
    for j in range(i, len(indexdef)):
        ch = indexdef[j]
        if ch == '"':
            quote = not quote
        elif quote:
            continue
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                out.append(indexdef[start:j].strip())
                break
        elif ch == "," and depth == 1:
            out.append(indexdef[start:j].strip())
            start = j + 1
    return [c for c in out if c]


def _rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> list[Any]:
    cur = conn.cursor()
    try:
        if params:
            cur.execute(sql, tuple(params))
        else:  # no parameters: a "%" in the text is a "%" (psycopg / PyMySQL format them)
            cur.execute(sql)
        return list(cur.fetchall())
    finally:
        cur.close()


def _text(v: Any) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return "" if v is None else str(v)


# -- PostgreSQL --------------------------------------------------------------------------------
class PostgresMeta:
    def schemas(self, conn: Any) -> dict[str, Any]:
        rows = _rows(
            conn,
            "SELECT nspname FROM pg_catalog.pg_namespace"
            " WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'"
            " ORDER BY nspname",
        )
        (row,) = _rows(conn, "SELECT current_schema(), current_schemas(false)::text[]")
        return {
            "schemas": [r[0] for r in rows],
            "current": row[0],
            "search": [str(s) for s in (row[1] or [])],
        }

    def objects(self, conn: Any, schema: str) -> dict[str, list[dict[str, Any]]]:
        out = empty_objects()
        rows = _rows(
            conn,
            "SELECT c.relname, c.relkind, pg_catalog.obj_description(c.oid, 'pg_class')"
            " FROM pg_catalog.pg_class c"
            " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'f', 'v', 'm', 'S')"
            " ORDER BY c.relname",
            (schema,),
        )
        kinds = {"r": "tables", "p": "tables", "f": "tables", "v": "views", "m": "matviews"}
        for name, kind, comment in rows:
            item: dict[str, Any] = {"name": name, "comment": comment or ""}
            if kind == "p":
                item["detail"] = "partitioned"
            elif kind == "f":
                item["detail"] = "foreign"
            out["sequences" if kind == "S" else kinds[kind]].append(item)
        rows = _rows(
            conn,
            "SELECT p.proname, pg_catalog.pg_get_function_identity_arguments(p.oid), p.prokind,"
            " pg_catalog.pg_get_function_result(p.oid)"
            " FROM pg_catalog.pg_proc p"
            " JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace"
            " WHERE n.nspname = %s AND p.prokind IN ('f', 'p', 'w')"
            " AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d"
            "   WHERE d.classid = 'pg_catalog.pg_proc'::regclass AND d.objid = p.oid"
            "   AND d.deptype = 'e')"
            " ORDER BY 1, 2",
            (schema,),
        )
        for name, args, kind, result in rows:
            out["functions"].append(
                {
                    "name": name,
                    "args": args or "",
                    "kind": "procedure" if kind == "p" else "function",
                    "result": result or "",
                }
            )
        return out

    def _oid(self, conn: Any, schema: str, name: str, kinds: str = "rpfvm") -> Any:
        rows = _rows(
            conn,
            "SELECT c.oid, c.relkind FROM pg_catalog.pg_class c"
            " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relname = %s AND c.relkind = ANY(%s)",
            (schema, name, list(kinds)),
        )
        return rows[0] if rows else (None, None)

    def table(self, conn: Any, schema: str, table: str) -> dict[str, Any] | None:
        oid, _kind = self._oid(conn, schema, table)
        if oid is None:
            return None
        cols = _rows(
            conn,
            "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull,"
            " pg_catalog.pg_get_expr(d.adbin, d.adrelid),"
            " EXISTS (SELECT 1 FROM pg_catalog.pg_index i WHERE i.indrelid = a.attrelid"
            "   AND i.indisprimary AND a.attnum = ANY(i.indkey))"
            " FROM pg_catalog.pg_attribute a"
            " LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
            " WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped"
            " ORDER BY a.attnum",
            (oid,),
        )
        indexes = _rows(
            conn,
            "SELECT ic.relname, i.indisunique, i.indisprimary,"
            " pg_catalog.pg_get_indexdef(i.indexrelid)"
            " FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class ic ON ic.oid = i.indexrelid"
            " WHERE i.indrelid = %s ORDER BY ic.relname",
            (oid,),
        )
        fks = _rows(
            conn,
            "SELECT con.conname, rn.nspname, rc.relname,"
            " ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(n, o)"
            "   JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.n"
            "   ORDER BY k.o),"
            " ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(n, o)"
            "   JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.n"
            "   ORDER BY k.o)"
            " FROM pg_catalog.pg_constraint con"
            " JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid"
            " JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace"
            " WHERE con.conrelid = %s AND con.contype = 'f' ORDER BY con.conname",
            (oid,),
        )
        return {
            "columns": [
                {
                    "name": r[0],
                    "type": r[1],
                    "nullable": not r[2],
                    "default": r[3],
                    "pk": bool(r[4]),
                }
                for r in cols
            ],
            "indexes": [
                {"name": r[0], "unique": r[1], "primary": r[2], "columns": index_columns(r[3])}
                for r in indexes
            ],
            "foreign_keys": [
                {
                    "name": r[0],
                    "ref_schema": r[1],
                    "ref_table": r[2],
                    "columns": list(r[3] or []),
                    "ref_columns": list(r[4] or []),
                }
                for r in fks
            ],
        }

    def ddl(
        self, conn: Any, schema: str, name: str, kind: str, args: str | None = None
    ) -> str | None:
        q = f"{pg_ident(schema)}.{pg_ident(name)}"
        if kind in ("view", "matview"):
            oid, relkind = self._oid(conn, schema, name, "vm")
            if oid is None:
                return None
            (row,) = _rows(conn, "SELECT pg_catalog.pg_get_viewdef(%s, true)", (oid,))
            what = "MATERIALIZED VIEW" if relkind == "m" else "OR REPLACE VIEW"
            return f"CREATE {what} {q} AS\n{str(row[0]).rstrip().rstrip(';')};\n"
        if kind == "function":
            rows = _rows(
                conn,
                "SELECT pg_catalog.pg_get_functiondef(p.oid) FROM pg_catalog.pg_proc p"
                " JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace"
                " WHERE n.nspname = %s AND p.proname = %s"
                " AND pg_catalog.pg_get_function_identity_arguments(p.oid) = %s",
                (schema, name, args or ""),
            )
            return f"{str(rows[0][0]).rstrip()};\n" if rows else None
        if kind == "sequence":
            rows = _rows(
                conn,
                "SELECT data_type::text, increment_by, min_value, max_value, start_value,"
                " cache_size, cycle FROM pg_catalog.pg_sequences"
                " WHERE schemaname = %s AND sequencename = %s",
                (schema, name),
            )
            if not rows:
                return None
            t, inc, lo, hi, start, cache, cycle = rows[0]
            return (
                f"CREATE SEQUENCE {q}\n    AS {t}\n    INCREMENT BY {inc}\n"
                f"    MINVALUE {lo}\n    MAXVALUE {hi}\n    START WITH {start}\n"
                f"    CACHE {cache}\n    {'CYCLE' if cycle else 'NO CYCLE'};\n"
            )
        if kind == "index":
            rows = _rows(
                conn,
                "SELECT pg_catalog.pg_get_indexdef(c.oid) FROM pg_catalog.pg_class c"
                " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('i', 'I')",
                (schema, name),
            )
            return f"{rows[0][0]};\n" if rows else None
        if kind == "table":
            return self._table_ddl(conn, schema, name, q)
        return None

    def _table_ddl(self, conn: Any, schema: str, name: str, q: str) -> str | None:
        oid, relkind = self._oid(conn, schema, name, "rpf")
        info = self.table(conn, schema, name)
        if oid is None or info is None:
            return None
        lines = []
        for c in info["columns"]:
            line = f"    {pg_ident(c['name'])} {c['type']}"
            if c["default"] is not None:
                line += f" DEFAULT {c['default']}"
            if not c["nullable"]:
                line += " NOT NULL"
            lines.append(line)
        for cname, cdef in _rows(
            conn,
            "SELECT conname, pg_catalog.pg_get_constraintdef(oid, true)"
            " FROM pg_catalog.pg_constraint WHERE conrelid = %s"
            " AND contype IN ('p', 'u', 'c', 'f', 'x')"
            " ORDER BY contype <> 'p', contype, conname",
            (oid,),
        ):
            lines.append(f"    CONSTRAINT {pg_ident(cname)} {cdef}")
        out = "-- put together from the catalog (pg_catalog)\n"
        out += f"CREATE TABLE {q} (\n" + ",\n".join(lines) + "\n)"
        if relkind == "p":
            (row,) = _rows(conn, "SELECT pg_catalog.pg_get_partkeydef(%s)", (oid,))
            out += f" PARTITION BY {row[0]}"
        out += ";\n"
        for (idx,) in _rows(
            conn,
            "SELECT pg_catalog.pg_get_indexdef(i.indexrelid) FROM pg_catalog.pg_index i"
            " WHERE i.indrelid = %s AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c"
            "   WHERE c.conindid = i.indexrelid AND c.conrelid = i.indrelid)"
            " ORDER BY 1",
            (oid,),
        ):
            out += f"{idx};\n"
        (comment,) = _rows(conn, "SELECT pg_catalog.obj_description(%s, 'pg_class')", (oid,))[0]
        if comment:
            out += f"COMMENT ON TABLE {q} IS '{str(comment).replace(chr(39), chr(39) * 2)}';\n"
        return out


# -- MySQL / MariaDB ---------------------------------------------------------------------------
class MySQLMeta:
    def schemas(self, conn: Any) -> dict[str, Any]:
        names = [_text(r[0]) for r in _rows(conn, "SHOW DATABASES")]
        (row,) = _rows(conn, "SELECT DATABASE()")
        current = _text(row[0]) or None
        shown = [n for n in names if n.lower() not in MYSQL_SYSTEM or n == current]
        return {"schemas": shown, "current": current, "search": [current] if current else []}

    def objects(self, conn: Any, schema: str) -> dict[str, list[dict[str, Any]]]:
        out = empty_objects()
        for name, ttype, comment in _rows(
            conn,
            "SELECT table_name, table_type, table_comment FROM information_schema.tables"
            " WHERE table_schema = %s ORDER BY table_name",
            (schema,),
        ):
            ttype = _text(ttype).upper()
            item = {"name": _text(name), "comment": _text(comment)}
            if ttype == "SEQUENCE":
                out["sequences"].append(item)
            elif "VIEW" in ttype:
                out["views"].append(item)
            else:
                out["tables"].append(item)
        for name, rtype, result in _rows(
            conn,
            "SELECT routine_name, routine_type, dtd_identifier FROM information_schema.routines"
            " WHERE routine_schema = %s ORDER BY routine_name",
            (schema,),
        ):
            out["functions"].append(
                {
                    "name": _text(name),
                    "args": "",
                    "kind": _text(rtype).lower() or "function",
                    "result": _text(result),
                }
            )
        return out

    def table(self, conn: Any, schema: str, table: str) -> dict[str, Any] | None:
        cols = _rows(
            conn,
            "SELECT column_name, column_type, is_nullable, column_default, column_key"
            " FROM information_schema.columns WHERE table_schema = %s AND table_name = %s"
            " ORDER BY ordinal_position",
            (schema, table),
        )
        if not cols:
            return None
        expression = "expression" if self._has_expression(conn) else "NULL"
        stats = _rows(
            conn,
            f"SELECT index_name, non_unique, column_name, {expression}"
            " FROM information_schema.statistics WHERE table_schema = %s AND table_name = %s"
            " ORDER BY index_name, seq_in_index",
            (schema, table),
        )
        indexes: dict[str, dict[str, Any]] = {}
        for name, non_unique, col, expr in stats:
            name = _text(name)
            ix = indexes.setdefault(
                name,
                {
                    "name": name,
                    "unique": not int(non_unique),
                    "primary": name == "PRIMARY",
                    "columns": [],
                },
            )
            ix["columns"].append(_text(col) or _text(expr))
        fks: dict[str, dict[str, Any]] = {}
        for name, col, rschema, rtable, rcol in _rows(
            conn,
            "SELECT constraint_name, column_name, referenced_table_schema,"
            " referenced_table_name, referenced_column_name"
            " FROM information_schema.key_column_usage"
            " WHERE table_schema = %s AND table_name = %s AND referenced_table_name IS NOT NULL"
            " ORDER BY constraint_name, ordinal_position",
            (schema, table),
        ):
            fk = fks.setdefault(
                _text(name),
                {
                    "name": _text(name),
                    "ref_schema": _text(rschema),
                    "ref_table": _text(rtable),
                    "columns": [],
                    "ref_columns": [],
                },
            )
            fk["columns"].append(_text(col))
            fk["ref_columns"].append(_text(rcol))
        return {
            "columns": [
                {
                    "name": _text(r[0]),
                    "type": _text(r[1]),
                    "nullable": _text(r[2]) == "YES",
                    "default": None if r[3] is None else _text(r[3]),
                    "pk": _text(r[4]) == "PRI",
                }
                for r in cols
            ],
            "indexes": list(indexes.values()),
            "foreign_keys": list(fks.values()),
        }

    @staticmethod
    def _has_expression(conn: Any) -> bool:
        """MySQL 8 has ``statistics.expression`` (functional indexes); MariaDB has not."""
        rows = _rows(
            conn,
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'information_schema'"
            " AND table_name = 'STATISTICS' AND column_name = 'EXPRESSION'",
        )
        return bool(rows)

    def ddl(
        self, conn: Any, schema: str, name: str, kind: str, args: str | None = None
    ) -> str | None:
        q = f"{mysql_ident(schema)}.{mysql_ident(name)}"
        if kind == "index":
            return None
        what = {
            "table": "TABLE",
            "view": "VIEW",
            "sequence": "SEQUENCE",
            "function": "FUNCTION",
            "procedure": "PROCEDURE",
        }.get(kind)
        if what is None:
            return None
        rows = _rows(conn, f"SHOW CREATE {what} {q}")
        if not rows:
            return None
        row = rows[0]
        text = _text(row[2] if what in ("FUNCTION", "PROCEDURE") else row[1])
        return f"{text.rstrip().rstrip(';')};\n" if text else None


# -- SQLite ------------------------------------------------------------------------------------
class SQLiteMeta:
    def schemas(self, conn: Any) -> dict[str, Any]:
        names = [r[1] for r in _rows(conn, "PRAGMA database_list") if r[1] != "temp"]
        return {"schemas": names, "current": "main", "search": ["main"]}

    def objects(self, conn: Any, schema: str) -> dict[str, list[dict[str, Any]]]:
        out = empty_objects()
        for name, otype in _rows(
            conn,
            f"SELECT name, type FROM {sqlite_ident(schema)}.sqlite_master"
            " WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
            " ORDER BY name",
        ):
            out["views" if otype == "view" else "tables"].append({"name": name, "comment": ""})
        return out

    def table(self, conn: Any, schema: str, table: str) -> dict[str, Any] | None:
        s, t = sqlite_ident(schema), sqlite_ident(table)
        cols = _rows(conn, f"PRAGMA {s}.table_info({t})")
        if not cols:
            return None
        indexes = []
        for row in _rows(conn, f"PRAGMA {s}.index_list({t})"):
            name, unique, origin = row[1], row[2], row[3] if len(row) > 3 else "c"
            info = _rows(conn, f"PRAGMA {s}.index_info({sqlite_ident(name)})")
            indexes.append(
                {
                    "name": name,
                    "unique": bool(unique),
                    "primary": origin == "pk",
                    "columns": [r[2] if r[2] is not None else "<expression>" for r in info],
                }
            )
        fks: dict[int, dict[str, Any]] = {}
        for row in _rows(conn, f"PRAGMA {s}.foreign_key_list({t})"):
            fid, _seq, rtable, col, rcol = row[0], row[1], row[2], row[3], row[4]
            fk = fks.setdefault(
                fid,
                {
                    "name": f"fk_{fid}",
                    "ref_schema": schema,
                    "ref_table": rtable,
                    "columns": [],
                    "ref_columns": [],
                },
            )
            fk["columns"].append(col)
            fk["ref_columns"].append(rcol or "")
        return {
            "columns": [
                {
                    "name": r[1],
                    "type": r[2] or "",
                    "nullable": not r[3] and not r[5],
                    "default": r[4],
                    "pk": bool(r[5]),
                }
                for r in cols
            ],
            "indexes": sorted(indexes, key=lambda i: i["name"]),
            "foreign_keys": list(fks.values()),
        }

    def ddl(
        self, conn: Any, schema: str, name: str, kind: str, args: str | None = None
    ) -> str | None:
        master = f"{sqlite_ident(schema)}.sqlite_master"
        rows = _rows(conn, f"SELECT sql FROM {master} WHERE name = ?", (name,))
        if not rows or not rows[0][0]:
            return None
        out = f"{str(rows[0][0]).rstrip().rstrip(';')};\n"
        if kind == "table":
            for (sql,) in _rows(
                conn,
                f"SELECT sql FROM {master} WHERE tbl_name = ? AND type IN ('index', 'trigger')"
                " AND sql IS NOT NULL ORDER BY type, name",
                (name,),
            ):
                out += f"{str(sql).rstrip().rstrip(';')};\n"
        return out


def meta_for(dialect: str) -> PostgresMeta | MySQLMeta | SQLiteMeta:
    if dialect == "postgresql":
        return PostgresMeta()
    if dialect == "mysql":
        return MySQLMeta()
    if dialect == "sqlite":
        return SQLiteMeta()
    raise ValueError(f"unknown dialect {dialect!r}")
