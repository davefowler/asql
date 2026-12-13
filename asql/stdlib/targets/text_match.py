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
- Where the position function does not agree with `LIKE` (SQL Server's
  CHARINDEX finds no empty text and its LEN drops trailing spaces; Oracle's
  empty text is NULL), a column is matched with `LIKE` too, its wildcards
  escaped with REPLACE.
- An operand known not to be text (`zip contains 94`) is cast to it.
- A target with no entry gets the standard's own: `LIKE ... ESCAPE` and the
  position function as sqlglot writes it for that dialect. The case rule is
  then the standard's, which holds where the database's default collation
  compares case.

Not held, both on SQL Server: it compares by the column's collation too,
and has no cast that changes it for every column, so under its default
collation the match ignores case there; and its `LIKE` ignores the trailing
spaces of the text that is matched (Transact-SQL reference, LIKE, "Pattern
matching by using LIKE"), so `'ab  ' ends with 'b'` is true there.
"""

from __future__ import annotations

import dataclasses
import typing as t

from sqlglot import exp

from asql.core.provenance import origin_of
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


WAYS = TargetTable(
    "`contains`, `starts with` and `ends with`",
    {
        (
            "duckdb",
            "postgres",
            "redshift",
            "snowflake",
            "trino",
            "presto",
            "athena",
            "spark",
            "databricks",
        ): _Way(),
        # `[a-z]` is a set of characters there. CHARINDEX('', x) is 0 and
        # LEN('b ') is 1 (Transact-SQL reference, CHARINDEX and LEN).
        ("tsql", "fabric"): _Way(wildcards="[", position=False),
        # '' is NULL there, so INSTR(x, '') is NULL where LIKE '%%' is true.
        "oracle": _Way(position=False),
        "mysql": _Way(binary=True),
        "sqlite": _Way(like=False),
        # STRPOS(x, '') is 1; sqlglot prints INSTR, which takes more
        # arguments and says less about an empty one.
        "bigquery": _Way(escape=False, affixes=True, position_function="STRPOS"),
        "clickhouse": _Way(escape=False, affixes=True),
    },
    standard=_Way(),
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
    position: exp.Expr = exp.StrPosition(this=text, substr=value)
    if way.position_function:
        position = exp.Anonymous(this=way.position_function, expressions=[text, value])
    if isinstance(node, exp.Contains):
        return exp.GT(this=position, expression=exp.Literal.number(0))
    return exp.EQ(this=position, expression=exp.Literal.number(1))


def _cast_what_is_not_text(ast: exp.Expr, nodes: list[exp.Expr], schema: t.Any) -> None:
    """`zip contains 94`: an operand known to be something other than text
    (a number written out, a column the schema types) is cast to text, which
    is what the match is of. One whose type is not known stays as written."""
    operands = [
        side.this if isinstance(side, exp.Lower) else side
        for node in nodes
        for side in (node.this, node.expression)
    ]
    for operand, kind in zip(
        operands, types_on_copy(ast, operands, schema, "duckdb"), strict=True
    ):
        if kind is not None and not kind.is_type(*exp.DataType.TEXT_TYPES, "null"):
            operand.replace(exp.cast(operand.copy(), exp.DataType.Type.TEXT))


def write_text_matches(ast: exp.Expr, target: str, schema: t.Any = None) -> exp.Expr:
    """`ast` with every text match written as `target`'s SQL."""
    nodes = list(ast.find_all(*_WRAPS))
    if not nodes:
        return ast
    _cast_what_is_not_text(ast, nodes, schema)
    # Innermost first: an operand may hold a match of its own.
    for node in reversed(nodes):
        way = WAYS.of(target, node)
        text, value = node.this.copy(), node.expression.copy()
        match = _like(node, text, value, way) or (
            _by_position if way.position else _like_escaped
        )(node, text, value, way)
        if origin_of(node, "infix") is None:
            # Written as a call, `contains(a, b)`, it stood where a function
            # does; the operator stood where a comparison does, and the
            # query has the parentheses that needs.
            match = exp.paren(match)
        ast = written.put(ast, node, match, WAYS.what, target)
    return ast
