"""Statements of a SQL text: splitting with offsets, the statement at the caret, and the
risk analysis that decides whether a statement needs a confirmation before it runs.

Everything works on **sqlparse tokens** (strings, quoted names, comments and dollar-quoted
bodies are single tokens), never on regular expressions over the text. Offsets are
character offsets into the text given (the editor's API positions).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

import sqlparse
from sqlparse import tokens as T

# -- splitting --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Statement:
    """One statement: ``text[start:end]`` is the SQL sent to the database (from its first
    code token to its last one; leading comments, the closing ``;`` and trailing comments
    are outside). ``zone_end`` is where its zone ends for the caret (after its ``;``)."""

    start: int
    end: int
    zone_start: int
    zone_end: int
    sql: str

    def as_json(self) -> dict[str, object]:
        return {"start": self.start, "end": self.end, "sql": self.sql}


@dataclass(frozen=True, slots=True)
class _Leaf:
    ttype: object
    value: str
    start: int

    @property
    def end(self) -> int:
        return self.start + len(self.value)


def _is_code(ttype: object) -> bool:
    return not (ttype in T.Whitespace or ttype in T.Comment or ttype in T.Newline)


def _leaves(stmt: sqlparse.sql.Statement, offset: int) -> list[_Leaf]:
    out: list[_Leaf] = []
    pos = offset
    for tok in stmt.flatten():
        out.append(_Leaf(tok.ttype, tok.value, pos))
        pos += len(tok.value)
    return out


def split(text: str) -> list[Statement]:
    """Every statement of ``text`` with its offsets; comment-only parts are skipped."""
    out: list[Statement] = []
    pos = 0
    for stmt in sqlparse.parse(text):
        raw = str(stmt)
        zone_start, zone_end = pos, pos + len(raw)
        code = [lf for lf in _leaves(stmt, pos) if _is_code(lf.ttype)]
        pos = zone_end
        semicolon = None
        if code and code[-1].ttype in T.Punctuation and code[-1].value == ";":
            semicolon = code.pop()
        if not code:
            continue
        start, end = code[0].start, code[-1].end
        if semicolon is not None:
            zone_end = semicolon.end
        out.append(Statement(start, end, zone_start, zone_end, text[start:end]))
    # zones cover the text without gaps: each one ends where the next begins
    fixed: list[Statement] = []
    for i, s in enumerate(out):
        zs = 0 if i == 0 else fixed[i - 1].zone_end
        ze = s.zone_end if i < len(out) - 1 else len(text)
        fixed.append(Statement(s.start, s.end, zs, max(ze, s.end), s.sql))
    return fixed


def statement_at(text: str, caret: int, statements: Sequence[Statement] | None = None) -> int:
    """Index of the statement to run for a caret at ``caret`` (-1: none).

    The caret belongs to the statement whose zone holds it — from after the previous
    statement's ``;`` up to and including its own ``;``. A caret after a ``;`` on the same
    line (behind a trailing comment, say) still means that statement."""
    stmts = split(text) if statements is None else statements
    if not stmts:
        return -1
    for i, s in enumerate(stmts):
        if caret <= s.zone_end or i == len(stmts) - 1:
            if i > 0 and caret < s.start and "\n" not in text[stmts[i - 1].end : caret]:
                return i - 1
            return i
    return len(stmts) - 1


def select(
    text: str, mode: str, *, caret: int = 0, sel_start: int = 0, sel_end: int = 0
) -> list[Statement]:
    """The statements to run: ``mode`` ``"caret"`` (the statement at the caret),
    ``"selection"`` (every statement inside ``text[sel_start:sel_end]``, offsets into the
    whole text) or ``"file"`` (all of them)."""
    if mode == "selection":
        part = text[sel_start:sel_end]
        return [
            Statement(
                s.start + sel_start,
                s.end + sel_start,
                s.zone_start + sel_start,
                s.zone_end + sel_start,
                s.sql,
            )
            for s in split(part)
        ]
    stmts = split(text)
    if mode == "file":
        return stmts
    i = statement_at(text, caret, stmts)
    return [] if i < 0 else [stmts[i]]


# -- risk analysis ------------------------------------------------------------------------------

SAFE_VERBS = frozenset(
    """SELECT INSERT VALUES TABLE SHOW DESCRIBE DESC CREATE SET RESET USE BEGIN START COMMIT
    END ROLLBACK SAVEPOINT RELEASE PRAGMA ANALYZE ANALYSE VACUUM REINDEX CHECKPOINT GRANT
    REVOKE COMMENT COPY LOAD LOCK UNLOCK LISTEN NOTIFY UNLISTEN DISCARD PREPARE DEALLOCATE
    DECLARE FETCH MOVE CLOSE CLUSTER REFRESH ATTACH DETACH RENAME HANDLER OPTIMIZE REPAIR
    CHECKSUM CHECK FLUSH KILL REPLACE ABORT""".split()
)
"""Statements that never ask (they read, add, or change settings / transactions)."""

UNCHECKED_VERBS = frozenset("CALL DO EXEC EXECUTE".split())
"""Statements whose effect cannot be seen in their text: they ask on writable connections."""

_EXPLAIN_OPTIONS = frozenset("( ) ANALYZE ANALYSE VERBOSE".split())
_ALTER_DROP_HARMLESS = frozenset(
    "DEFAULT NOT IDENTITY EXPRESSION CONSTRAINT INDEX KEY PRIMARY FOREIGN CHECK TRIGGER".split()
)


@dataclass(frozen=True, slots=True)
class Risk:
    """Why a statement needs a confirmation. ``kind``: ``delete_all``, ``update_all``,
    ``drop``, ``truncate``, ``alter``, ``unchecked``. ``count_sql``: a ``SELECT COUNT(*)``
    that tells how many rows a DELETE / UPDATE without WHERE touches (None when it cannot
    be built safely); ``limit``: its LIMIT, if any."""

    kind: str
    reason: str
    count_sql: str | None = None
    limit: int | None = None

    def as_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "reason": self.reason,
            "count_sql": self.count_sql,
            "limit": self.limit,
        }


@dataclass(slots=True)
class _Tok:
    ttype: object
    value: str
    depth: int
    upper: str = field(init=False)

    def __post_init__(self) -> None:
        self.upper = self.value.upper()

    @property
    def keyword(self) -> bool:
        return self.ttype in T.Keyword

    @property
    def name(self) -> bool:
        return self.ttype in T.Name or self.ttype in T.Literal.String.Symbol


def _tokens(sql: str) -> list[_Tok]:
    out: list[_Tok] = []
    depth = 0
    for stmt in sqlparse.parse(sql):
        for tok in stmt.flatten():
            if not _is_code(tok.ttype):
                continue
            if tok.ttype in T.Punctuation and tok.value == ")":
                depth = max(depth - 1, 0)
            out.append(_Tok(tok.ttype, tok.value, depth))
            if tok.ttype in T.Punctuation and tok.value == "(":
                depth += 1
    return out


def _top(toks: Sequence[_Tok], depth: int = 0) -> list[_Tok]:
    return [t for t in toks if t.depth == depth]


def _verb_index(toks: Sequence[_Tok], begin: int = 0) -> int:
    """Index of the first keyword at depth 0 from ``begin`` (-1: none)."""
    for i in range(begin, len(toks)):
        t = toks[i]
        if t.depth == 0 and (t.keyword or t.ttype in T.Name):
            return i
    return -1


def _cte_bodies(toks: Sequence[_Tok], start: int) -> tuple[list[list[_Tok]], int]:
    """After ``WITH`` at ``start``: the bodies of the CTEs (tokens re-based to depth 0)
    and the index of the main statement's verb."""
    bodies: list[list[_Tok]] = []
    i = start + 1
    n = len(toks)
    while i < n:
        t = toks[i]
        if (
            t.depth == 0
            and t.upper == "("
            and i > 0
            and toks[i - 1].upper
            in (
                "AS",
                "MATERIALIZED",
            )
        ):
            j = i + 1
            body: list[_Tok] = []
            while j < n and toks[j].depth >= 1:
                body.append(_Tok(toks[j].ttype, toks[j].value, toks[j].depth - 1))
                j += 1
            bodies.append(body)
            i = j + 1  # past ")"
            continue
        if t.depth == 0 and t.ttype in T.Keyword.DML:
            return bodies, i
        i += 1
    return bodies, -1


def _limit(top: Sequence[_Tok]) -> int | None:
    for i, t in enumerate(top):
        if t.upper == "LIMIT" and t.keyword and i + 1 < len(top):
            try:
                return int(top[i + 1].value)
            except ValueError:
                return None
    return None


def _count_sql(kind: str, rest: Sequence[_Tok]) -> str | None:
    """``SELECT COUNT(*) FROM <table>`` for ``DELETE FROM <table>`` / ``UPDATE <table> SET``
    of one plain table (no JOIN, USING, FROM list or comma)."""
    names: list[str] = []
    i = 0
    if kind == "DELETE":
        if not rest or rest[0].upper != "FROM":
            return None
        i = 1
        stop = None
    else:
        stop = "SET"
    while i < len(rest):
        t = rest[i]
        if t.depth != 0:
            return None
        if stop and t.upper == stop and t.keyword:
            break
        if t.upper in ("JOIN", "USING", ",", "FROM", "INNER", "LEFT", "RIGHT", "CROSS"):
            return None
        if kind == "DELETE" and t.keyword and t.upper not in ("ONLY",):
            break
        names.append(t.value)
        i += 1
    if not names:
        return None
    ident = _table_name(names)
    return None if ident is None else f"SELECT COUNT(*) FROM {ident}"


def _table_name(parts: Sequence[str]) -> str | None:
    """``schema . table`` (an optional alias after it is dropped): the qualified name."""
    out: list[str] = []
    expect_name = True
    for p in parts:
        if p.upper() in ("ONLY",):
            continue
        if expect_name:
            if p == ".":
                return None
            out.append(p)
            expect_name = False
        elif p == ".":
            out.append(p)
            expect_name = True
        else:
            break  # an alias (with or without AS)
    if expect_name or not out:
        return None
    return "".join(out)


def _dml_risk(verb: str, toks: Sequence[_Tok], verb_i: int) -> Risk | None:
    rest = list(toks[verb_i + 1 :])
    top = _top(rest)
    if any(t.upper == "WHERE" and t.keyword for t in top):
        return None
    limit = _limit(top)
    what = "DELETE" if verb == "DELETE" else "UPDATE"
    tail = f" (LIMIT {limit})" if limit is not None else ""
    if what == "DELETE":
        reason = f"DELETE without a WHERE clause deletes every row{tail}"
    else:
        reason = f"UPDATE without a WHERE clause changes every row{tail}"
    return Risk(
        "delete_all" if what == "DELETE" else "update_all",
        reason,
        _count_sql(what, rest),
        limit,
    )


def _alter_risk(toks: Sequence[_Tok], verb_i: int) -> Risk | None:
    top = _top(toks[verb_i + 1 :])
    for i, t in enumerate(top):
        if not t.keyword:
            continue
        nxt = top[i + 1].upper.split()[0] if i + 1 < len(top) else ""
        if t.upper == "DROP" and nxt not in _ALTER_DROP_HARMLESS:
            return Risk("alter", "ALTER … DROP removes a column or partition and its data")
        if t.upper == "TRUNCATE":
            return Risk("alter", "ALTER … TRUNCATE PARTITION deletes rows")
        if t.upper in ("MODIFY", "CHANGE"):
            return Risk("alter", f"ALTER … {t.upper} changes a column's type (data may be lost)")
        if t.upper == "TYPE" and any(x.upper == "ALTER" for x in top[:i]):
            return Risk("alter", "ALTER COLUMN … TYPE changes a column's type (data may be lost)")
    return None


def _analyze(toks: Sequence[_Tok]) -> list[Risk]:
    i = _verb_index(toks)
    if i < 0:
        return []
    verb = toks[i].upper
    risks: list[Risk] = []
    if verb == "WITH":
        bodies, i = _cte_bodies(toks, i)
        for body in bodies:
            risks += _analyze(body)
        if i < 0:
            return risks
        verb = toks[i].upper
    if verb == "EXPLAIN":
        # EXPLAIN ANALYZE runs the statement: look at it (after the options)
        j = i + 1
        while j < len(toks) and (toks[j].depth > 0 or toks[j].upper in _EXPLAIN_OPTIONS):
            j += 1
        if not any(t.upper in ("ANALYZE", "ANALYSE") for t in toks[i + 1 : j]):
            return risks
        return risks + _analyze(toks[j:])
    if verb in ("DELETE", "UPDATE"):
        r = _dml_risk(verb, toks, i)
        return risks + ([r] if r else [])
    if verb == "DROP":
        what = toks[i + 1].upper if i + 1 < len(toks) else ""
        return [*risks, Risk("drop", f"DROP {what} removes it and everything in it".strip())]
    if verb == "TRUNCATE":
        return [*risks, Risk("truncate", "TRUNCATE deletes every row")]
    if verb == "ALTER":
        r = _alter_risk(toks, i)
        return risks + ([r] if r else [])
    if verb == "MERGE":
        if any(t.upper == "DELETE" and t.keyword for t in _top(toks[i + 1 :])):
            return [*risks, Risk("delete_all", "MERGE … DELETE deletes the rows it matches")]
        return risks
    if verb in SAFE_VERBS:
        return risks
    if verb in UNCHECKED_VERBS:
        return [*risks, Risk("unchecked", f"{verb} runs code whose effect cannot be checked")]
    return [*risks, Risk("unchecked", f"{verb} is not a statement the safety check knows")]


def analyze(sql: str) -> list[Risk]:
    """Why ``sql`` (one statement) needs a confirmation on a writable connection; ``[]``
    for a safe statement."""
    return _analyze(_tokens(sql))


def iter_risky(statements: Sequence[Statement]) -> Iterator[tuple[int, list[Risk]]]:
    for i, s in enumerate(statements):
        risks = analyze(s.sql)
        if risks:
            yield i, risks


def is_query(sql: str) -> bool:
    """A plain query (SELECT / VALUES / TABLE, or WITH … SELECT without data-modifying
    CTEs and without INTO): it may be run again (e.g. for a CSV export of all rows) and it
    can be read through a PostgreSQL server-side cursor."""
    toks = _tokens(sql)
    i = _verb_index(toks)
    if i < 0:
        return False
    verb = toks[i].upper
    if verb == "WITH":
        bodies, i = _cte_bodies(toks, i)
        for body in bodies:
            j = _verb_index(body)
            if j < 0 or body[j].upper not in ("SELECT", "VALUES", "TABLE", "WITH"):
                return False
        if i < 0:
            return False
        verb = toks[i].upper
    if verb not in ("SELECT", "VALUES", "TABLE"):
        return False
    return not any(t.upper in ("INTO", "FOR") and t.keyword for t in _top(toks[i + 1 :]))


SCHEMA_VERBS = frozenset("CREATE DROP ALTER RENAME COMMENT ATTACH DETACH".split())
"""Statements that change what the database contains (tables, views, routines …)."""


def changes_schema(sql: str) -> bool:
    """``sql`` creates, drops, alters or renames something: the schema browser and the
    completion read the database's catalog again after it ran (``CREATE TEMP …`` too)."""
    toks = _tokens(sql)
    i = _verb_index(toks)
    if i < 0:
        return False
    verb = toks[i].upper
    if verb == "EXPLAIN":
        return False
    if verb in SCHEMA_VERBS:
        return True
    # sqlparse reads CREATE OR REPLACE … as one DDL token: "CREATE OR REPLACE"
    return toks[i].ttype in T.Keyword.DDL and verb.split()[0] in SCHEMA_VERBS
