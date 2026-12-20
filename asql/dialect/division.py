"""SQL's `/`, read from a database where two integers divide to an integer.

PostgreSQL, SQLite, SQL Server and Trino truncate `7 / 2` to 3 (sqlglot's
`typed` division). ASQL's `/` never truncates. So such a division is written
`/` only where an operand is visibly a fraction, `div` where both are visibly
whole, and is refused where the SQL does not say: the query would mean
something else.

Decided on the tree before it is printed, for every division in it: sqlglot
prints a chain of one operator (`a / 2 / 2.0`) in one go, and only the
outermost of the chain would pass through a printer for the node.
"""

from __future__ import annotations

from sqlglot import exp

from asql.dialect import diagnostics as dx
from asql.errors import ASQLCompilationError

# On a division: the database it was read from divides decimals to the
# scale of its operands (Trino: `1 / 3.0` is 0.3), so only a floating-point
# operand makes it the division ASQL's `/` is.
DECIMAL_SCALE_META = "asql_decimal_scale"

# Trino and its family (Presto, Athena).
_DECIMAL_SCALE = frozenset({"trino", "presto", "athena"})


def mark_source(tree: exp.Expr, read: str) -> exp.Expr:
    """Record on the divisions of SQL read from `read` what the printer
    cannot see in the tree: how that database divides decimals."""
    if read in _DECIMAL_SCALE:
        for node in tree.find_all(exp.Div):
            node.meta[DECIMAL_SCALE_META] = True
    return tree


_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Mod, exp.Neg, exp.Paren)


def _is_fraction(node: exp.Expr | None, decimals: bool) -> bool:
    """`node` has a fractional type whatever its columns hold: a literal
    with a decimal point, a cast to one, or arithmetic on either."""
    if isinstance(node, exp.Literal):
        if not node.is_number or node.is_int:
            return False
        return decimals or "e" in node.name.lower()
    if isinstance(node, exp.Cast):
        types = exp.DataType.REAL_TYPES if decimals else exp.DataType.FLOAT_TYPES
        return node.is_type(*types)
    if isinstance(node, exp.Extract):
        return node.name.upper() == "EPOCH"  # seconds, with their fraction
    if isinstance(node, exp.Div):
        # One already settled as ASQL's `/`, or with a fraction of its own.
        return not node.args.get("typed") or any(
            _is_fraction(side, decimals) for side in (node.this, node.expression)
        )
    if isinstance(node, _ARITHMETIC):
        return any(
            _is_fraction(side, decimals)
            for side in (node.this, node.args.get("expression"))
        )
    return False


def _is_whole(node: exp.Expr | None) -> bool:
    """`node` is an integer whatever its columns hold."""
    if isinstance(node, exp.Literal):
        return node.is_int
    if isinstance(node, exp.Cast):
        return node.is_type(*exp.DataType.INTEGER_TYPES)
    if isinstance(node, exp.IntDiv):
        return True
    if isinstance(node, (exp.Neg, exp.Paren)):
        return _is_whole(node.this)
    if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Mod)):
        return _is_whole(node.this) and _is_whole(node.expression)
    return False


def settle_divisions(tree: exp.Expr) -> exp.Expr:
    """Make each `typed` division of `tree` ASQL's `/` or `div`, in place,
    or raise for the first that is neither as written."""
    # Innermost first: what a division is decides the one around it.
    for node in reversed(list(tree.find_all(exp.Div))):
        if not node.args.get("typed"):
            continue
        left, right = node.this, node.expression
        decimals = not node.meta.get(DECIMAL_SCALE_META)
        if _is_fraction(left, decimals) or _is_fraction(right, decimals):
            node.set("typed", False)
        elif _is_whole(left) and _is_whole(right):
            # NULL for a zero divisor, there.
            if node.args.get("safe") and not (right.is_int and right.name != "0"):
                right = exp.Nullif(this=right, expression=exp.Literal.number(0))
            node.replace(exp.IntDiv(this=left, expression=right))
        else:
            raise ASQLCompilationError.from_code(
                dx.NO_ASQL_SPELLING,
                node=node,
                clause=f"`{node.sql()}`, a division that is whole when both "
                "operands are integers and a fraction otherwise: ASQL's `/` "
                "is always a fraction",
                advice="Say which in the SQL: for a fraction cast an operand "
                f"(`CAST({left.sql()} AS DOUBLE PRECISION) / {right.sql()}`); "
                "for whole division cast both to an integer type, which ASQL "
                "writes `a div b`.",
            )
    return tree
