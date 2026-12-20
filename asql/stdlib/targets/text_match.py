"""`contains`, `starts with`, `ends with`: the text as written, in each
target's SQL.

The operators parse to ASQL's `TextContains`, `TextStartsWith` and
`TextEndsWith` (the SQL functions `contains(a, b)`, `starts_with(a, b)` are
sqlglot's nodes and the database's own), which say
what is asked and nothing about how: the value is text, not a pattern, and
its case counts (the `i` forms lower both sides). This is the one place
that writes them as SQL, and `WAYS` the one table of what each target needs.

- A string literal becomes `LIKE`, with `%`, `_` and the escape character
  escaped and an `ESCAPE` clause when the text has any of them.
- Anything else (a column, an expression) is found by position: `STRPOS(a, b)
  > 0`, `= 1` for a prefix, and the last `LENGTH(b)` characters for a suffix.
- Where `LIKE` does not mean that, the position form is used for literals
  too: SQLite's `LIKE` ignores case, and BigQuery's and ClickHouse's take no
  `ESCAPE` clause, so there it is used for a text with a character to escape.
- MySQL compares text by the column's collation, which ignores case by
  default: the value is cast to `BINARY`, so the comparison is of bytes.
- Where the position function does not agree with `LIKE` (SQL Server's
  CHARINDEX finds no empty text and its LEN drops trailing spaces; Oracle's
  empty text is NULL), a column is matched with `LIKE` too, its wildcards
  escaped with REPLACE.
- So is it on the other targets the tests cannot run (Snowflake, Redshift,
  Trino, Spark and theirs): `LIKE ... ESCAPE`, REPLACE and `||` are the
  standard's for every input, where a position function's answer for an
  empty value is each vendor's. The same SQL is run on DuckDB and
  PostgreSQL by `tests/execution/test_text_match.py`.
- A target with no entry gets `LIKE ... ESCAPE` for a literal and the
  position function as sqlglot writes it for that dialect. The case rule is
  then the standard's, which holds where the database's default collation
  compares case.
- An operand known not to be text (`zip contains 94`) is cast to it.

Not held:

- SQL Server compares by the column's collation too, and has no cast that
  changes it for every column, so under its default collation the match
  ignores case there.
- SQL Server's `LIKE` ignores the trailing spaces of the text that is
  matched (Transact-SQL reference, LIKE, "Pattern matching by using LIKE"),
  so `'ab  ' ends with 'b'` is true there.
- Oracle's empty text is NULL, and `'%' || NULL || '%'` is `'%%'` there: a
  value that is NULL matches every text that is not, where the other
  targets give NULL. A guard on the value being NULL would make `x
  contains ''` NULL instead, which is true everywhere else; Oracle cannot
  tell the two apart.
"""

from __future__ import annotations

import dataclasses
import typing as t

from sqlglot import exp

from asql import expressions as own
from asql.core.targets import TargetTable
from asql.stdlib.targets import written
from asql.stdlib.targets.date_parts import types_on_copy


@dataclasses.dataclass(frozen=True)
class _Way:
    """What one target needs for a text match to mean the text."""

    # Its LIKE respects case.
    like: bool = True
    # Its LIKE takes an ESCAPE clause.
    escape: bool = True
    # Characters its LIKE reads as wildcards besides `%` and `_`.
    wildcards: str = ""
    # It has STARTS_WITH and ENDS_WITH, as sqlglot prints them.
    affixes: bool = False
    # Text is compared without case unless the value is binary.
    binary: bool = False
    # Its position function and length agree with LIKE: an empty text is
    # found at 1, and trailing spaces count.
    position: bool = True
    # The name of its position function, where sqlglot prints another.
    position_function: str = ""
    # The type an operand that is not text is cast to, in the target's own
    # spelling; "TEXT" is the one sqlglot writes for it (VARCHAR(MAX),
    # STRING, CHAR). None: no cast, the target converts as it does.
    text: str | None = "TEXT"


WAYS = TargetTable(
    "`contains`, `starts with` and `ends with`",
    {
        # By position, each run by the execution tests with an empty value,
        # a NULL, and a value longer than the text: STRPOS(x, '') is 1 and
        # a SUBSTRING that starts before the text is cut to the text.
        ("duckdb", "postgres"): _Way(),
        # Its LIKE ignores case; INSTR(x, '') is 1 (run by the tests).
        "sqlite": _Way(like=False),
        # `[a-z]` is a set of characters there. CHARINDEX('', x) is 0 and
        # LEN('b ') is 1 (Transact-SQL reference, CHARINDEX and LEN).
        ("tsql", "fabric"): _Way(wildcards="[", position=False),
        # '' is NULL there, so INSTR(x, '') is NULL where LIKE '%%' is true
        # (Oracle SQL Language Reference, "Nulls").
        # CAST takes no LOB type (SQL Language Reference, CAST), which is
        # what sqlglot writes TEXT as there; VARCHAR2's limit is 4000 bytes.
        "oracle": _Way(position=False, text="VARCHAR2(4000)"),
        # LOCATE compares as LIKE does, by collation, so the value is BINARY
        # (MySQL manual, "String Comparison Functions"). The manual does not
        # say what LOCATE('', x) is; MySQL gives 1, as LIKE '%%' matches.
        "mysql": _Way(binary=True),
        # No ESCAPE clause on either, so the LIKE of the standard is not
        # theirs. BigQuery: STARTS_WITH and ENDS_WITH are the question
        # asked, and STRPOS is "0 if not found" (functions reference),
        # which an empty value is not; sqlglot prints INSTR, which takes
        # more arguments. ClickHouse: startsWith and endsWith, and
        # position() is 1 for an empty needle (functions reference,
        # "Functions for Searching in Strings").
        "bigquery": _Way(escape=False, affixes=True, position_function="STRPOS"),
        "clickhouse": _Way(escape=False, affixes=True),
        # None of these runs in the tests, and each documents LIKE with an
        # ESCAPE clause, REPLACE and `||` on text: only those are used, and
        # no position function, whose answer for an empty value, and no
        # SUBSTRING from before the text, whose answer is each vendor's and
        # not always documented.
        (
            "snowflake",
            "redshift",
            "trino",
            "presto",
            "athena",
            "spark",
            "databricks",
        ): _Way(position=False),
    },
    # A dialect with no entry: by position, as sqlglot writes it there (not
    # every one has REPLACE or `||` for text: Teradata, Solr).
    standard=_Way(text=None),
)

_ESCAPE = "!"
_WILDCARDS = "%_"
# With no ESCAPE clause a backslash escapes on PostgreSQL, MySQL and others:
# a text that has one gets the clause, which makes `!` the only escape.
_NEEDS_CLAUSE = _WILDCARDS + _ESCAPE + "\\"

_WRAPS: dict[type[exp.Expr], tuple[str, str]] = {
    own.TextContains: ("%", "%"),
    own.TextStartsWith: ("", "%"),
    own.TextEndsWith: ("%", ""),
}


def _literal(value: exp.Expr) -> tuple[exp.Literal, bool] | None:
    """The string literal `value` is, and whether it is lowered."""
    lowered = isinstance(value, exp.Lower)
    inner = value.this if lowered else value
    if isinstance(inner, exp.Literal) and inner.is_string:
        return inner, lowered
    return None


def _like(
    node: exp.Expr, text: exp.Expr, value: exp.Expr, way: _Way
) -> exp.Expr | None:
    """The match as a LIKE, where `way` has one that means it."""
    found = _literal(value)
    if found is None or not way.like:
        return None
    literal, lowered = found
    wildcards = _WILDCARDS + way.wildcards
    escaped = any(char in literal.this for char in _NEEDS_CLAUSE + wildcards)
    if escaped and not way.escape:
        return None
    written = "".join(
        _ESCAPE + char if char in wildcards + _ESCAPE else char for char in literal.this
    )
    before, after = _WRAPS[type(node)]
    pattern: exp.Expr = exp.Literal.string(f"{before}{written}{after}")
    if lowered:
        pattern = exp.Lower(this=pattern)
    if way.binary:
        pattern = exp.cast(pattern, exp.DataType.Type.BINARY)
    like: exp.Expr = exp.Like(this=text, expression=pattern)
    if escaped:
        like = exp.Escape(this=like, expression=exp.Literal.string(_ESCAPE))
    return like


def _like_escaped(
    node: exp.Expr, text: exp.Expr, value: exp.Expr, way: _Way
) -> exp.Expr:
    """`text LIKE '%' || value || '%' ESCAPE '!'`, with the wildcards in
    `value` escaped where it is evaluated."""
    escaped = value
    for char in _ESCAPE + _WILDCARDS + way.wildcards:
        escaped = exp.func(
            "REPLACE",
            escaped,
            exp.Literal.string(char),
            exp.Literal.string(_ESCAPE + char),
        )
    before, after = _WRAPS[type(node)]
    pattern = escaped
    if before:
        pattern = exp.DPipe(this=exp.Literal.string(before), expression=pattern)
    if after:
        pattern = exp.DPipe(this=pattern, expression=exp.Literal.string(after))
    return exp.Escape(
        this=exp.Like(this=text, expression=pattern),
        expression=exp.Literal.string(_ESCAPE),
    )


def _by_position(
    node: exp.Expr, text: exp.Expr, value: exp.Expr, way: _Way
) -> exp.Expr:
    if way.affixes and not isinstance(node, own.TextContains):
        affix = exp.StartsWith if isinstance(node, own.TextStartsWith) else exp.EndsWith
        return affix(this=text, expression=value)
    if isinstance(node, own.TextEndsWith):
        # The last LENGTH(value) characters. A value longer than the text
        # gives a start before it, and whatever a target makes of that is
        # shorter than the value.
        start = exp.Add(
            this=exp.Sub(
                this=exp.Length(this=text.copy()),
                expression=exp.Length(this=value.copy()),
            ),
            expression=exp.Literal.number(1),
        )
        text = exp.Substring(
            this=text, start=start, length=exp.Length(this=value.copy())
        )
    if way.binary:
        value = exp.cast(value, exp.DataType.Type.BINARY)
    position: exp.Expr = exp.StrPosition(this=text, substr=value)
    if way.position_function:
        position = exp.Anonymous(this=way.position_function, expressions=[text, value])
    if isinstance(node, own.TextContains):
        return exp.GT(this=position, expression=exp.Literal.number(0))
    return exp.EQ(this=position, expression=exp.Literal.number(1))


# On an operand known to be something other than text.
_NOT_TEXT = "asql_not_text"


def _mark_what_is_not_text(ast: exp.Expr, schema: t.Any) -> None:
    """`zip contains 94`: an operand known to be something other than text
    (a number written out, a column the schema types) is marked, to be cast
    to text, which is what the match is of, when its match is written. One
    whose type is not known stays as written. The tree is not changed here:
    it is typed once, as the query wrote it."""
    operands = [
        side.this if isinstance(side, exp.Lower) else side
        for node in ast.find_all(*_WRAPS)
        for side in (node.this, node.expression)
    ]
    for operand, kind in zip(
        operands, types_on_copy(ast, operands, schema, "duckdb"), strict=True
    ):
        if kind is not None and not kind.is_type(*exp.DataType.TEXT_TYPES, "null"):
            operand.meta[_NOT_TEXT] = True


def _as_text(side: exp.Expr, way: _Way, target: str) -> exp.Expr:
    """A copy of one side of a match, cast to the target's text type where
    it is marked as not text and the target has a type to cast to."""
    side = side.copy()
    operand = side.this if isinstance(side, exp.Lower) else side
    if way.text is None or not operand.meta.pop(_NOT_TEXT, False):
        return side
    cast = exp.cast(operand.copy(), exp.DataType.build(way.text, dialect=target))
    if operand is side:
        return cast
    operand.replace(cast)
    return side


def write_text_matches(ast: exp.Expr, target: str, schema: t.Any = None) -> exp.Expr:
    """`ast` with every text match written as `target`'s SQL."""
    if ast.find(*_WRAPS) is None:
        return ast
    _mark_what_is_not_text(ast, schema)

    def step(ast: exp.Expr, node: exp.Expr) -> exp.Expr:
        way = WAYS.of(target, node)
        text = _as_text(node.this, way, target)
        value = _as_text(node.expression, way, target)
        match = _like(node, text, value, way) or (
            _by_position if way.position else _like_escaped
        )(node, text, value, way)
        return written.put(ast, node, match, WAYS.what, target)

    return written.each(ast, tuple(_WRAPS), step)
