"""The operands of the steps that read their own tokens, and how each prints.

A step whose grammar is words and operands in a fixed order says so in a
shape (`asql.core.shapes`) and needs nothing here. The others return one of
these records from their `parse` half; the function beside each record is
the step's `print`. It is called with the record and a writer, and looks at
nothing inside a field: `w.sql(x)` writes one, `w.name(x)` one that is a
name. So the same function prints the operands the parser read and the
transform the visual JSON holds for the step, whose fields are these, each
expression as text.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

Lines = str | list[str]


def _list(items: t.Iterable[t.Any], w: t.Any) -> str:
    """Items after commas; more than three, one to a line."""
    written = [w.sql(item) for item in items]
    if not written:
        raise TypeError("a list with nothing in it")
    return (",\n    " if len(written) > 3 else ", ").join(written)


@dataclass
class Projection:
    """`select [distinct [on (...)]] expression, ...`."""

    columns: list[exp.Expr]
    distinct: bool = False
    on: list[exp.Expr] | None = None


def print_select(o: t.Any, w: t.Any) -> Lines:
    keyword = "select distinct" if o.distinct or o.on else "select"
    if o.on:
        keyword += f" on ({', '.join(w.sql(key) for key in o.on)})"
    return f"{keyword} {_list(o.columns, w)}"


@dataclass
class Limited:
    """`limit [skip,] count [percent] [with ties]`."""

    count: exp.Expr
    percent: bool = False
    ties: bool = False
    skip: exp.Expr | None = None


def print_limit(o: t.Any, w: t.Any) -> Lines:
    skip = f"{w.sql(o.skip)}, " if o.skip is not None else ""
    return (
        f"limit {skip}{w.sql(o.count)}"
        f"{' percent' if o.percent else ''}{' with ties' if o.ties else ''}"
    )


@dataclass
class Grouping:
    """`key, ... [( aggregate, ... )]`: without a block, `aggregates` is None."""

    dimensions: list[exp.Expr]
    aggregates: list[exp.Expr] | None = None


def grouping_printer(keyword: str) -> t.Callable[[t.Any, t.Any], Lines]:
    """The `print` of `group by` and `spine by`."""

    def print_(o: t.Any, w: t.Any) -> Lines:
        keys = ", ".join(w.sql(key) for key in o.dimensions)
        if not o.aggregates:
            return f"{keyword} {keys}"
        block = [f"  {w.sql(each)}" for each in o.aggregates]
        return [
            f"{keyword} {keys} (",
            *(f"{line}," for line in block[:-1]),
            block[-1],
            ")",
        ]

    return print_


# The join types, and the symbol each is written with.
JOIN_SYMBOLS: dict[str, str] = {
    "inner": "&",
    "left": "&?",
    "right": "?&",
    "full": "?&?",
    "cross": "cross join",
}


@dataclass
class Joined:
    """`<join> table [as alias] [on condition]`; `join_type` is one of
    `JOIN_SYMBOLS`."""

    join_type: str
    table: exp.Expr
    on: exp.Expr | None = None


def print_join(o: t.Any, w: t.Any) -> Lines:
    symbol = JOIN_SYMBOLS[w.word(o.join_type or "inner", JOIN_SYMBOLS)]
    condition = f" on {w.sql(o.on)}" if o.on is not None else ""
    return f"{symbol} {w.sql(o.table)}{condition}"


@dataclass
class Ranked:
    """`per <partition> first|last|number|rank|dense rank by <ordering>
    [as <name>]`."""

    partition: list[exp.Expr]
    operation: str
    ordering: list[exp.Expr]
    name: exp.Expr | None = None


RANKINGS = ("first", "last", "number", "rank", "dense rank")


def print_per(o: t.Any, w: t.Any) -> Lines:
    keys = ", ".join(w.sql(key) for key in o.partition)
    ordering = ", ".join(w.sql(key) for key in o.ordering)
    name = f" as {w.name(o.name)}" if o.name is not None else ""
    return f"per {keys} {w.word(o.operation, RANKINGS)} by {ordering}{name}"


@dataclass
class Sample:
    """`sample N`, `sample N%`, `sample N per col`."""

    size: exp.Expr
    percent: bool = False
    per: exp.Expr | None = None


def print_sample(o: t.Any, w: t.Any) -> Lines:
    if o.percent:
        return f"sample {w.sql(o.size)}%"
    per = f" per {w.sql(o.per)}" if o.per is not None else ""
    return f"sample {w.sql(o.size)}{per}"


@dataclass
class Pivoted:
    """`pivot <aggregate> by <column> [values (...)]`."""

    aggregate: exp.Expr
    column: exp.Expr
    values: list[exp.Expr] | None = None


def print_pivot(o: t.Any, w: t.Any) -> Lines:
    if getattr(o, "sql", None) is not None:
        return str(w.sql(o.sql)).strip()  # SQL's own PIVOT(...), as it is
    line = f"pivot {w.sql(o.aggregate)} by {w.sql(o.column)}"
    if o.values:
        line += f" values ({', '.join(w.sql(value) for value in o.values)})"
    return line


@dataclass
class Unpivoted:
    """`unpivot <columns> into <name>, <value>`."""

    columns: list[exp.Expr]
    name: exp.Expr
    value: exp.Expr


def print_unpivot(o: t.Any, w: t.Any) -> Lines:
    if getattr(o, "sql", None) is not None:
        return str(w.sql(o.sql)).strip()
    columns = ", ".join(w.sql(column) for column in o.columns)
    return f"unpivot {columns} into {w.name(o.name)}, {w.name(o.value)}"


@dataclass
class Renamed:
    """One `old as new` of `rename`."""

    column: exp.Expr
    name: exp.Expr


@dataclass
class Replaced:
    """One `column with expression` of `replace`."""

    column: exp.Expr
    expression: exp.Expr


@dataclass
class Pairs:
    """The `columns` of `rename` (`Renamed`) or `replace` (`Replaced`)."""

    columns: list[t.Any]


def print_rename(o: t.Any, w: t.Any) -> Lines:
    pairs = [f"{w.sql(each.column)} as {w.name(each.name)}" for each in o.columns]
    return f"rename {', '.join(pairs)}"


def print_replace(o: t.Any, w: t.Any) -> Lines:
    pairs = [
        f"{w.sql(each.column)} with {w.sql(each.expression)}" for each in o.columns
    ]
    return f"replace {', '.join(pairs)}"
