"""`try_cast` on targets that have no cast returning NULL on failure."""

from __future__ import annotations

from sqlglot import exp

from asql.dialect.generator import cast_operand_sql
from asql.errors import ASQLDialectError

# sqlglot reports TRY_CAST as unsupported for these and would print CAST.
NO_TRY_CAST = ("postgres", "mysql", "sqlite")


def reject_try_cast(stmt: exp.Expr, dialect: str) -> exp.Expr:
    """Raise for `try_cast`, naming what to write instead.

    A plain CAST fails on the rows `try_cast` is there for, so it is not a
    substitute the compiler may pick.
    """
    node = stmt.find(exp.TryCast)
    if node is None:
        return stmt
    # The ASQL printer parenthesizes an operand `::` would not cover: `(a + 1)::INT`.
    cast = exp.Cast(this=node.this.copy(), to=node.to.copy()).sql(dialect="asql")
    # The argument where it stands alone, parenthesized by the same rule.
    value = cast_operand_sql(node.this, node.this.sql(dialect="asql"))
    integer = node.to.is_type(*exp.DataType.INTEGER_TYPES)
    if dialect == "sqlite":
        raise ASQLDialectError(_sqlite_message(cast, value, integer))
    if integer:
        test = f"{value} matches '^-?[0-9]+$'"
    else:
        test = "<a test that the value converts>"
    raise ASQLDialectError(
        f"{dialect} has no try_cast: a cast there fails on a value that does not "
        f"convert, and nothing returns NULL instead. Write a plain cast (`{cast}`) "
        f"where the input is clean, or test the value first (`{test} ? {cast} : null`)."
    )


def _sqlite_message(cast: str, value: str, integer: bool) -> str:
    """SQLite's cast never fails, and stock SQLite has no REGEXP for `matches`."""
    if integer:
        # '12' and '-3' survive the trip to a number and back; 'abc', '12abc',
        # '007' and ' 5' do not.
        test = f"{cast}::TEXT = {value}"
        kept = ", which keeps text that is exactly an integer"
    else:
        test = "<a test that the value converts>"
        kept = ""
    return (
        "sqlite has no try_cast, and a cast there does not fail: a value that "
        "does not convert to a number becomes 0, or the number it starts with "
        "('12abc' becomes 12), instead of NULL. Write a plain cast "
        f"(`{cast}`) where the input is clean, or test the value first "
        f"(`{test} ? {cast} : null`{kept})."
    )
