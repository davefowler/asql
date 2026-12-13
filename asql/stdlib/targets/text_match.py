"""`contains`, `starts with`, `ends with`: the text as written, in each
target's SQL.

The operators parse to `Contains`, `StartsWith` and `EndsWith`, which say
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

Not held: SQL Server compares by the column's collation too, and has no
cast that changes it for every column; under its default collation the
match ignores case there.
"""

from __future__ import annotations

import dataclasses

from sqlglot import exp

from asql.core.targets import TargetTable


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


WAYS = TargetTable(
    "`contains`, `starts with` and `ends with`",
    {
        (
            "duckdb",
            "postgres",
            "redshift",
            "snowflake",
            "oracle",
            "trino",
            "presto",
            "athena",
            "spark",
            "databricks",
        ): _Way(),
        # `[a-z]` is a set of characters there.
        "tsql": _Way(wildcards="["),
        "mysql": _Way(binary=True),
        "sqlite": _Way(like=False),
        ("bigquery", "clickhouse"): _Way(escape=False, affixes=True),
    },
    otherwise="write the pattern with `like`, which is passed on as it is: "
    "`name like '%text%'`",
)

_ESCAPE = "!"
_WILDCARDS = "%_"
# With no ESCAPE clause a backslash escapes on PostgreSQL, MySQL and others:
# a text that has one gets the clause, which makes `!` the only escape.
_NEEDS_CLAUSE = _WILDCARDS + _ESCAPE + "\\"

_WRAPS: dict[type[exp.Expr], tuple[str, str]] = {
    exp.Contains: ("%", "%"),
    exp.StartsWith: ("", "%"),
    exp.EndsWith: ("%", ""),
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


def _by_position(
    node: exp.Expr, text: exp.Expr, value: exp.Expr, way: _Way
) -> exp.Expr:
    if isinstance(node, (exp.StartsWith, exp.EndsWith)) and way.affixes:
        return type(node)(this=text, expression=value)
    if isinstance(node, exp.EndsWith):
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
    position = exp.StrPosition(this=text, substr=value)
    if isinstance(node, exp.Contains):
        return exp.GT(this=position, expression=exp.Literal.number(0))
    return exp.EQ(this=position, expression=exp.Literal.number(1))


def write_text_matches(ast: exp.Expr, target: str) -> exp.Expr:
    """`ast` with every text match written as `target`'s SQL."""
    # Innermost first: an operand may hold a match of its own.
    for node in reversed(list(ast.find_all(*_WRAPS))):
        way = WAYS.of(target, node)
        text, value = node.this.copy(), node.expression.copy()
        written = _like(node, text, value, way) or _by_position(node, text, value, way)
        parent = node.parent
        if isinstance(parent, (exp.Binary, exp.Unary)) and not isinstance(
            parent, (exp.Connector, exp.Not, exp.Paren)
        ):
            written = exp.paren(written)
        written.comments = node.comments
        if node is ast:
            ast = written
        else:
            node.replace(written)
    return ast
