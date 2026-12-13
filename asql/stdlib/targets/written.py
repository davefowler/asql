"""A node of the query replaced by the SQL a target needs for it.

Every target pass walks with `each` and puts what it wrote in place with
`put`, which refuses a form that would evaluate more often than the query
did a value that is not the same each time. It counts in the tree the pass
built and in the SQL sqlglot generates from it, so a form sqlglot spells
out at print time (`MAX(COALESCE(a, b), COALESCE(b, a))` for SQLite) is
counted like one a pass built.

That covers what ASQL writes for its own spellings, which is all that
comes through here. A SQL function the query calls is passed to sqlglot as
it is, and what sqlglot makes of it for a target is not counted.
"""

from __future__ import annotations

import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_EVALUATES_TWICE


def each(ast: exp.Expr, *kinds: type[exp.Expr]) -> t.Iterator[exp.Expr]:
    """The nodes of `kinds` in `ast`, innermost first: an operand is written
    before what holds it copies it into its own SQL. The one order every
    pass that replaces nodes walks in."""
    return reversed(list(ast.find_all(*kinds)))


# Calls that give a new value each time they are evaluated, by any target's
# name for them. `now()` and CURRENT_TIMESTAMP are one value per statement
# everywhere; PostgreSQL's clock_timestamp() and timeofday(), MySQL's
# SYSDATE() and SQL Server's SYSDATETIME() family read the clock at each call.
_VOLATILE_CALLS = frozenset(
    {
        "RANDOM",
        "RAND",
        "RANDN",
        "RANDOMBLOB",
        "SETSEED",
        "UUID",
        "UUIDV4",
        "UUIDV7",
        "UUID_STRING",
        "GEN_RANDOM_UUID",
        "GENERATE_UUID",
        "UUID_GENERATE_V1",
        "UUID_GENERATE_V1MC",
        "UUID_GENERATE_V4",
        "RANDOM_UUID",
        "UUID_SHORT",
        "UUIDV1",
        "GENERATEUUIDV4",
        "GENERATEUUIDV7",
        "NEWSEQUENTIALID",
        "SYS_GUID",
        "NEWID",
        "CLOCK_TIMESTAMP",
        "TIMEOFDAY",
        "SYSDATE",
        "SYSDATETIME",
        "SYSTIMESTAMP",
        "NEXTVAL",
    }
)


def _why_not_twice(node: exp.Expr) -> str | None:
    """Why `node` is not the same value each time it is evaluated, or None.

    A column, a literal, `now()` (one value per statement on every target)
    and any expression of them are; repeating one costs time, not meaning.
    """
    if isinstance(node, exp.Subquery) or (
        isinstance(node, exp.Select) and not isinstance(node.parent, exp.Subquery)
    ):
        return "a subquery, which would run each time"
    if isinstance(node, (exp.Rand, exp.Randn, exp.Uuid)) or (
        isinstance(node, exp.Func)
        and (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
        in _VOLATILE_CALLS
    ):
        return "a different value each time it is evaluated"
    return None


def unrepeatable(tree: exp.Expr) -> list[exp.Expr]:
    """The values in `tree` that are not the same each time they are
    evaluated, one entry for each place one stands."""
    return [node for node in tree.walk() if _why_not_twice(node) is not None]


def _times(tree: exp.Expr, value: exp.Expr) -> int:
    return sum(1 for node in tree.walk() if node == value)


def _as_the_target_reads(tree: exp.Expr, target: str) -> exp.Expr | None:
    """`tree` generated for the target and parsed back: what sqlglot's
    generator repeats is in it as often as the database evaluates it. None
    where it cannot be generated yet (a node another pass has still to
    write) or read back."""
    try:
        return sqlglot.parse_one(tree.sql(dialect=target or None), read=target or None)
    except (SqlglotError, ValueError):
        return None


def _is_written_more_often(
    node: exp.Expr, written: exp.Expr, value: exp.Expr, target: str
) -> bool:
    """Whether `value`, which stands in `node`, stands more often in the
    target's SQL for `written`. Nodes are compared with nodes: in the tree
    the pass built, and in the generated SQL read back, where the value
    read back the same way is what is looked for."""
    times = _times(node, value)
    if written is not node and _times(written, value) > times:
        return True
    read, read_value = (
        _as_the_target_reads(written, target),
        _as_the_target_reads(value, target),
    )
    return (
        read is not None and read_value is not None and _times(read, read_value) > times
    )


# ASQL's names for the calls sqlglot prints under SQL's.
_ASQL_SPELLING: dict[type[exp.Expr], str] = {exp.Rand: "random()", exp.Uuid: "uuid()"}


def _in_asql(node: exp.Expr) -> str:
    text = _ASQL_SPELLING.get(type(node)) or node.sql(dialect="asql")
    return " ".join(text.split())


def put(
    ast: exp.Expr, node: exp.Expr, written: exp.Expr, what: str, target: str
) -> exp.Expr:
    """`ast` with `written` where `node` was; `written` may be `node`
    itself, left for sqlglot to spell. Refused when the target's SQL for it
    holds more often than `node` did a value that cannot be evaluated twice.
    """
    for value in unrepeatable(node):
        if _is_written_more_often(node, written, value, target):
            raise ASQLDialectError.from_code(
                TARGET_EVALUATES_TWICE,
                node=node,
                what=what,
                target=target or "this dialect",
                value=_in_asql(value),
                reason=_why_not_twice(value),
            )
    if written is node:
        return ast
    written.comments = node.comments
    if node is ast:
        return written
    node.replace(written)
    return ast
