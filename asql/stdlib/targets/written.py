"""A node of the query replaced by the SQL a target needs for it.

Every target pass puts what it wrote in place through `put`, the one place
that checks what no rewrite may do: evaluate more often than the query did
a value that is not the same each time.
"""

from __future__ import annotations

import collections

from sqlglot import exp

from asql.errors import ASQLDialectError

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
        "UUID_GENERATE_V4",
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
    if isinstance(node, (exp.Subquery, exp.Select)):
        return "a subquery, which would run each time"
    if isinstance(node, (exp.Rand, exp.Randn, exp.Uuid)) or (
        isinstance(node, exp.Func)
        and (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
        in _VOLATILE_CALLS
    ):
        return "a different value each time it is evaluated"
    return None


def _unrepeatable(tree: exp.Expr) -> collections.Counter[exp.Expr]:
    return collections.Counter(
        node for node in tree.walk() if _why_not_twice(node) is not None
    )


def _refusal(found: exp.Expr, what: str, target: str) -> ASQLDialectError:
    text = found.sql(dialect="asql")
    return ASQLDialectError(
        f"{what} on {target or 'this dialect'} evaluates each value more "
        f"than once, and `{text}` is {_why_not_twice(found)}. Compute it in "
        f"an earlier step (`select ..., {text} as x`) and use that column."
    )


def repeated(what: str, target: str, *operands: exp.Expr) -> None:
    """Refuse operands the target's own SQL will evaluate more than once,
    where it is sqlglot that writes them out and not a pass (`put` sees what
    a pass wrote)."""
    for operand in operands:
        for found in _unrepeatable(operand):
            raise _refusal(found, what, target)


def put(
    ast: exp.Expr, node: exp.Expr, written: exp.Expr, what: str, target: str
) -> exp.Expr:
    """`ast` with `written` where `node` was. Refused when `written` holds
    more often than `node` did a value that cannot be evaluated twice."""
    before = _unrepeatable(node)
    for found, count in _unrepeatable(written).items():
        if count > before[found]:
            raise _refusal(found, what, target)
    written.comments = node.comments
    if node is ast:
        return written
    node.replace(written)
    return ast
