"""Completion of SQL while typing: what the caret is in (:func:`context`, on sqlparse's
tokens) and what to offer there (:func:`candidates`, from the schema cache).

* after ``FROM`` / ``JOIN`` / ``INTO`` / ``UPDATE`` / ``TABLE`` (and a ``,`` in a ``FROM``
  list): tables and views of the schemas a plain name is looked for in, and the schemas;
* ``schema.`` → its tables, views (and functions where an expression goes);
  ``alias.`` / ``table.`` → the columns of that table of the statement (aliases resolved,
  also when ``FROM`` comes after the caret); ``schema.table.`` → its columns;
* ``INSERT INTO t (`` → the columns of ``t``;
* where an expression goes (``SELECT``, ``WHERE``, ``ON``, ``SET``, ``BY`` …): the columns
  of the statement's tables, their names and aliases, functions and keywords;
* at the start of a statement: keywords. Nothing inside a string or a comment.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlparse import lexer
from sqlparse import tokens as T

from .catalog import split_name, unquote

MAX_ITEMS = 2000

# -- keywords and functions per dialect -----------------------------------------------------------
KEYWORDS_COMMON = """SELECT FROM WHERE JOIN LEFT RIGHT INNER OUTER FULL CROSS ON USING GROUP BY
ORDER HAVING LIMIT OFFSET UNION INTERSECT EXCEPT ALL DISTINCT AS AND OR NOT IN IS NULL LIKE
BETWEEN EXISTS CASE WHEN THEN ELSE END INSERT INTO VALUES UPDATE SET DELETE CREATE TABLE VIEW
INDEX DROP ALTER ADD COLUMN RENAME TO PRIMARY KEY FOREIGN REFERENCES DEFAULT UNIQUE CHECK
CONSTRAINT BEGIN COMMIT ROLLBACK SAVEPOINT WITH RECURSIVE ASC DESC TRUE FALSE EXPLAIN IF
TEMPORARY TRIGGER CAST""".split()
KEYWORDS = {
    "postgresql": KEYWORDS_COMMON
    + """RETURNING ILIKE SIMILAR LATERAL MATERIALIZED SCHEMA SEQUENCE TRUNCATE ANALYZE VACUUM
    FETCH FIRST ROWS ONLY CONFLICT DO NOTHING NULLS LAST FILTER OVER PARTITION WINDOW GRANT
    REVOKE COPY FUNCTION PROCEDURE RETURNS LANGUAGE EXTENSION TYPE DOMAIN CASCADE RESTRICT
    REFRESH SHOW""".split(),
    "mysql": KEYWORDS_COMMON
    + """SHOW DATABASES TABLES COLUMNS DESCRIBE USE REPLACE IGNORE DUPLICATE AUTO_INCREMENT
    ENGINE STRAIGHT_JOIN TRUNCATE DATABASE PROCEDURE FUNCTION CALL OVER PARTITION WINDOW
    GRANT REVOKE MODIFY CHANGE REGEXP UNSIGNED CHARSET COLLATE""".split(),
    "sqlite": KEYWORDS_COMMON
    + """PRAGMA AUTOINCREMENT GLOB ATTACH DETACH DATABASE VACUUM WITHOUT ROWID REPLACE IGNORE
    CONFLICT DO NOTHING RETURNING NULLS FIRST LAST OVER PARTITION WINDOW FILTER INDEXED
    STRICT""".split(),
}
FUNCTIONS_COMMON = """count sum avg min max coalesce nullif lower upper length substr trim
ltrim rtrim replace round abs row_number rank dense_rank lag lead""".split()
FUNCTIONS = {
    "postgresql": FUNCTIONS_COMMON
    + """now current_date current_timestamp string_agg array_agg date_trunc date_part
    to_char to_date to_timestamp generate_series jsonb_build_object json_build_object
    jsonb_agg json_agg greatest least concat concat_ws position split_part regexp_replace
    regexp_matches left right age extract format md5 random""".split(),
    "mysql": FUNCTIONS_COMMON
    + """now curdate curtime date_format str_to_date ifnull if group_concat concat concat_ws
    datediff date_add date_sub timestampdiff json_extract json_object json_arrayagg
    greatest least left right locate format md5 rand unix_timestamp""".split(),
    "sqlite": FUNCTIONS_COMMON
    + """ifnull iif group_concat strftime date time datetime julianday unixepoch printf
    format instr random total json_extract json_object json_group_array hex quote
    typeof""".split(),
}

TABLE_KEYWORDS = frozenset({"FROM", "INTO", "UPDATE", "TABLE", "JOIN", "DESCRIBE", "VIEW"})
STOP_WORDS = frozenset(
    """WHERE ON USING GROUP ORDER HAVING LIMIT OFFSET UNION INTERSECT EXCEPT JOIN LEFT RIGHT
    INNER OUTER FULL CROSS NATURAL SET VALUES SELECT RETURNING WINDOW FETCH FOR AS
    STRAIGHT_JOIN""".split()
)
START_KEYWORDS = frozenset(
    """CREATE DROP ALTER TRUNCATE GRANT REVOKE BEGIN COMMIT ROLLBACK EXPLAIN SHOW USE PRAGMA
    VACUUM ANALYZE WITH""".split()
)

_WORD = re.compile(r"[\w$]*$")
_QUALIFIER = re.compile(r'((?:(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|[\w$]+)\.){1,2})$')


@dataclass(frozen=True, slots=True)
class TableRef:
    """A table named in the statement: ``schema.name alias``."""

    name: str
    schema: str | None = None
    alias: str | None = None


@dataclass
class Context:
    """``kind``: ``none`` (string, comment), ``keyword`` (statement start), ``after``
    (after a name or a value: keywords), ``table``, ``column``, ``qualified``,
    ``insert_columns``. ``qualifier``: the names before the dot (``["i"]``,
    ``["public", "items"]``); ``into``: tables only (``INSERT INTO``)."""

    kind: str
    prefix: str = ""
    qualifier: list[str] = field(default_factory=list)
    tables: list[TableRef] = field(default_factory=list)
    into: bool = False
    target: TableRef | None = None
    clause: str = ""


@dataclass(frozen=True, slots=True)
class _Tok:
    ttype: Any
    value: str
    start: int

    @property
    def end(self) -> int:
        return self.start + len(self.value)

    @property
    def upper(self) -> str:
        return " ".join(self.value.upper().split())

    @property
    def is_keyword(self) -> bool:
        return self.ttype in T.Keyword

    @property
    def is_name(self) -> bool:
        return self.ttype in T.Name or self.ttype in T.Literal.String.Symbol

    @property
    def is_code(self) -> bool:
        return not (
            self.ttype in T.Whitespace or self.ttype in T.Comment or self.ttype in T.Newline
        )


def _tokens(sql: str) -> list[_Tok]:
    out: list[_Tok] = []
    pos = 0
    for ttype, value in lexer.tokenize(sql):
        out.append(_Tok(ttype, value, pos))
        pos += len(value)
    return out


def _name_value(tok: _Tok) -> str:
    return unquote(tok.value)


def _keyword_word(tok: _Tok) -> str:
    """The last word of a keyword token (``LEFT OUTER JOIN`` → ``JOIN``, ``ORDER BY`` →
    ``BY``)."""
    return tok.upper.split()[-1] if tok.upper else ""


def _read_ref(code: Sequence[_Tok], i: int) -> tuple[list[str], int]:
    """``schema.name`` from ``code[i]``: the parts and the index after them."""
    parts: list[str] = []
    while i < len(code):
        t = code[i]
        usable = t.is_name or (
            t.is_keyword and t.ttype not in T.Keyword.DML and _keyword_word(t) not in STOP_WORDS
        )
        if not usable:
            break
        parts.append(_name_value(t))
        i += 1
        if i < len(code) and code[i].value == ".":
            i += 1
            continue
        break
    return parts, i


FROM_CLAUSES = frozenset({"FROM", "JOIN", "ON", "USING"})
"""After one of these a ``,`` starts another table of the ``FROM`` list."""


def statement_tables(toks: Sequence[_Tok]) -> list[TableRef]:
    """The tables a statement names after ``FROM`` / ``JOIN`` / ``UPDATE`` / ``INTO`` /
    ``TABLE`` and in a ``FROM`` list, with their aliases (subqueries too)."""
    code = [t for t in toks if t.is_code]
    out: list[TableRef] = []
    clauses = [""]  # the last keyword per parenthesis depth
    i = 0
    while i < len(code):
        t = code[i]
        i += 1
        if t.value == "(":
            clauses.append("")
            continue
        if t.value == ")":
            if len(clauses) > 1:
                clauses.pop()
            continue
        starts = t.value == "," and clauses[-1] in FROM_CLAUSES
        if t.is_keyword:
            clauses[-1] = _keyword_word(t)
            starts = clauses[-1] in ("FROM", "JOIN", "UPDATE", "INTO", "TABLE")
        if not starts:
            continue
        parts, i = _read_ref(code, i)
        if not parts:
            continue
        alias = None
        if i + 1 < len(code) and code[i].is_keyword and code[i].upper == "AS":
            if code[i + 1].is_name:
                alias = _name_value(code[i + 1])
                i += 2
        elif i < len(code) and code[i].is_name:
            alias = _name_value(code[i])
            i += 1
        out.append(TableRef(parts[-1], parts[-2] if len(parts) >= 2 else None, alias))
    return out


def _in_literal(toks: Sequence[_Tok], caret: int) -> bool:
    """The caret is inside a string, a quoted name or a comment (also one not closed
    yet)."""
    for t in toks:
        if t.start >= caret:
            break
        if t.ttype in T.Error and t.value in ("'", '"', "`"):
            return True
        if caret < t.end and (
            t.ttype in T.Literal.String
            or t.ttype in T.Comment
            or (t.is_name and t.value[:1] in ('"', "`"))
        ):
            return True
        if caret == t.end and t.ttype in T.Comment.Single and t.value[-1:] not in "\r\n":
            return True
    return False


def context(sql: str, caret: int) -> Context:
    """What the caret at ``caret`` (an offset into ``sql``, one statement) is in."""
    caret = max(0, min(caret, len(sql)))
    toks = _tokens(sql)
    if _in_literal(toks, caret):
        return Context("none")
    before = sql[:caret]
    m = _WORD.search(before)
    word = m.group(0) if m else ""
    start = caret - len(word)
    qualifier: list[str] = []
    q = _QUALIFIER.search(before[:start])
    if q:
        qualifier = split_name(q.group(1))
        start -= len(q.group(1))
    ctx = Context("keyword", word, qualifier, statement_tables(toks))
    code = [t for t in toks if t.is_code and t.end <= start]
    ctx.clause = _clause(code)
    last = code[-1] if code else None
    if qualifier:
        ctx.kind = "qualified"
        ctx.into = last is not None and _keyword_word(last) == "INTO"
        if last is not None and last.is_keyword and _keyword_word(last) in TABLE_KEYWORDS:
            ctx.clause = _keyword_word(last)
        return ctx
    if last is None:
        return ctx
    if last.value == "(":
        # INSERT INTO [schema.]t ( → the columns of t
        if len(code) >= 3 and code[-2].is_name and _keyword_word(code[-3]) == "INTO":
            ctx.kind = "insert_columns"
            ctx.target = TableRef(_name_value(code[-2]))
        elif (
            len(code) >= 5
            and code[-2].is_name
            and code[-3].value == "."
            and _keyword_word(code[-5]) == "INTO"
        ):
            ctx.kind = "insert_columns"
            ctx.target = TableRef(_name_value(code[-2]), _name_value(code[-4]))
        else:
            ctx.kind = "column"
        return ctx
    if last.is_keyword and _keyword_word(last) in TABLE_KEYWORDS:
        ctx.kind = "table"
        ctx.into = _keyword_word(last) == "INTO"
    elif last.value == ",":
        ctx.kind = "table" if ctx.clause in FROM_CLAUSES else "column"
    elif last.is_keyword:
        w = _keyword_word(last)
        ctx.kind = "keyword" if w in START_KEYWORDS or w in ("INSERT", "DELETE") else "column"
    elif last.ttype in T.Operator:
        ctx.kind = "column"
    else:
        ctx.kind = "after"
    return ctx


def _clause(code: Sequence[_Tok]) -> str:
    """The last keyword before the caret at the caret's parenthesis depth (``FROM`` for
    ``from a, b, |``)."""
    depth = 0
    for t in reversed(code):
        if t.value == ")":
            depth += 1
        elif t.value == "(":
            if depth == 0:
                return "("
            depth -= 1
        elif depth == 0 and t.is_keyword:
            return _keyword_word(t)
    return ""


# -- candidates --------------------------------------------------------------------------------
class Lookup(Protocol):
    """What :func:`candidates` reads from the schema cache."""

    def schemas(self) -> list[str]: ...

    def search(self) -> list[str]: ...

    def objects(self, schema: str) -> dict[str, list[dict[str, Any]]]: ...

    def find_table(self, name: str, schema: str | None) -> tuple[str, str] | None: ...

    def columns(self, schema: str, table: str) -> list[dict[str, Any]]: ...


def needs_quotes(name: str, dialect: str) -> bool:
    if not re.fullmatch(r"[A-Za-z_][\w$]*", name):
        return True
    return dialect == "postgresql" and name != name.lower()


def quoted(name: str, dialect: str) -> str:
    if not needs_quotes(name, dialect):
        return name
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def _item(
    label: str,
    kind: str,
    sort: str,
    *,
    detail: str | None = None,
    doc: str | None = None,
    insert: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"label": label, "kind": kind, "sort": f"{sort}{label.lower()}"}
    if detail:
        out["detail"] = detail
    if doc:
        out["documentation"] = doc
    if insert is not None and insert != label:
        out["insert"] = insert
    return out


def _column_items(cols: Sequence[dict[str, Any]], table: str, dialect: str) -> list[dict[str, Any]]:
    out = []
    for c in cols:
        notes = []
        if c.get("pk"):
            notes.append("primary key")
        if not c.get("nullable", True):
            notes.append("NOT NULL")
        if c.get("default") is not None:
            notes.append(f"default {c['default']}")
        doc = f"`{table}.{c['name']}` {c.get('type', '')}" + (
            f" — {', '.join(notes)}" if notes else ""
        )
        out.append(
            _item(
                c["name"],
                "field",
                "0",
                detail=f"{c.get('type', '')} · {table}",
                doc=doc,
                insert=quoted(c["name"], dialect),
            )
        )
    return out


def _object_items(
    objs: dict[str, list[dict[str, Any]]], schema: str, dialect: str, *, into: bool = False
) -> list[dict[str, Any]]:
    out = []
    kinds = ("tables",) if into else ("tables", "views", "matviews")
    for k in kinds:
        for o in objs.get(k, []):
            what = {"tables": "table", "views": "view", "matviews": "materialized view"}[k]
            doc = f"{what} `{schema}.{o['name']}`" + (
                f" — {o['comment']}" if o.get("comment") else ""
            )
            out.append(
                _item(
                    o["name"],
                    "class" if k == "tables" else "interface",
                    "1",
                    detail=f"{what} · {schema}",
                    doc=doc,
                    insert=quoted(o["name"], dialect),
                )
            )
    return out


def _function_items(
    objs: dict[str, list[dict[str, Any]]], schema: str, dialect: str
) -> list[dict[str, Any]]:
    return [
        _item(
            f["name"],
            "function",
            "2",
            detail=f"{f.get('kind', 'function')} · {schema}",
            doc=f"`{schema}.{f['name']}({f.get('args', '')})`"
            + (f" → {f['result']}" if f.get("result") else ""),
            insert=quoted(f["name"], dialect),
        )
        for f in objs.get("functions", [])
    ]


def _keyword_items(dialect: str, prefix: str) -> list[dict[str, Any]]:
    lower = bool(prefix) and prefix == prefix.lower()
    seen: set[str] = set()
    out = []
    for k in KEYWORDS.get(dialect, KEYWORDS_COMMON):
        if k in seen:
            continue
        seen.add(k)
        out.append(_item(k, "keyword", "3", insert=k.lower() if lower else k))
    return out


def _builtin_functions(dialect: str) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for f in FUNCTIONS.get(dialect, FUNCTIONS_COMMON):
        if f not in seen:
            seen.add(f)
            out.append(_item(f, "function", "2", detail="function"))
    return out


def _resolve(ctx: Context, name: str) -> TableRef | None:
    """``name`` as an alias or a table of the statement."""
    for t in ctx.tables:
        if t.alias is not None and t.alias.lower() == name.lower():
            return t
    for t in ctx.tables:
        if t.alias is None and t.name.lower() == name.lower():
            return t
    return None


def candidates(ctx: Context, look: Lookup, dialect: str) -> list[dict[str, Any]]:
    """The items to offer in ``ctx`` (``{label, kind, sort, detail?, documentation?,
    insert?}``)."""
    out: list[dict[str, Any]] = []

    def table_columns(ref: TableRef) -> list[dict[str, Any]]:
        found = look.find_table(ref.name, ref.schema)
        if found is None:
            return []
        return _column_items(look.columns(*found), ref.alias or found[1], dialect)

    if ctx.kind == "none":
        return []
    if ctx.kind == "qualified":
        prev = ctx.clause
        if len(ctx.qualifier) >= 2:
            return table_columns(TableRef(ctx.qualifier[-1], ctx.qualifier[-2]))
        q = ctx.qualifier[0]
        ref = _resolve(ctx, q)
        if ref is not None and prev not in TABLE_KEYWORDS:
            out = table_columns(ref)
            if out:
                return out
        schemas = {s.lower(): s for s in look.schemas()}
        if q.lower() in schemas:
            s = schemas[q.lower()]
            objs = look.objects(s)
            out = _object_items(objs, s, dialect, into=ctx.into)
            if prev not in TABLE_KEYWORDS:
                out += _function_items(objs, s, dialect)
            return out
        if prev not in TABLE_KEYWORDS:
            return table_columns(TableRef(q))
        return []
    if ctx.kind == "insert_columns" and ctx.target is not None:
        return table_columns(ctx.target)
    if ctx.kind == "table":
        for s in look.search():
            out += _object_items(look.objects(s), s, dialect, into=ctx.into)
        out += [
            _item(s, "module", "4", detail="schema", insert=quoted(s, dialect))
            for s in look.schemas()
        ]
        return out[:MAX_ITEMS]
    if ctx.kind == "column":
        for ref in ctx.tables:
            out += table_columns(ref)
        for ref in ctx.tables:
            label = ref.alias or ref.name
            out.append(
                _item(
                    label,
                    "variable" if ref.alias else "class",
                    "1",
                    detail=f"alias of {ref.name}" if ref.alias else "table",
                    insert=quoted(label, dialect),
                )
            )
        for s in look.search():
            out += _function_items(look.objects(s), s, dialect)
        out += _builtin_functions(dialect)
        out += _keyword_items(dialect, ctx.prefix)
        return _dedupe(out)[:MAX_ITEMS]
    return _keyword_items(dialect, ctx.prefix)


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out = []
    for it in items:
        key = (it["label"], it.get("insert", it["label"]))
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def statement_around(
    text: str, caret: int, split: Callable[[str], Sequence[Any]]
) -> tuple[str, int]:
    """The statement the caret is in and the caret's offset in it: from the statement's
    start to the end of its zone (the text after the caret too: ``select i.| from items
    i``); after a statement's ``;`` a new one begins."""
    stmts = list(split(text))
    current = None
    for s in stmts:
        if s.start > caret:
            break
        current = s
    if current is None:
        end = stmts[0].start if stmts else len(text)
        return text[:end], caret
    semicolon = text.find(";", current.end, caret)
    if semicolon >= 0:
        later = [s.start for s in stmts if s.start > caret]
        start, end = semicolon + 1, (later[0] if later else len(text))
        return text[start:end], caret - start
    return text[current.start : max(current.zone_end, caret)], caret - current.start
