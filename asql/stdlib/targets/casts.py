"""`try_cast` on targets that have no cast returning NULL on failure."""

from __future__ import annotations

from sqlglot import exp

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
    cast = exp.Cast(this=node.this.copy(), to=node.to.copy()).sql(dialect="asql")
    if node.to.is_type(*exp.DataType.INTEGER_TYPES):
        test = f"{node.this.sql(dialect='asql')} matches '^-?[0-9]+$'"
    else:
        test = "<a test that the value converts>"
    raise ASQLDialectError(
        f"{dialect} has no try_cast: a cast there fails on a value that does not "
        f"convert, and nothing returns NULL instead. Write a plain cast (`{cast}`) "
        f"where the input is clean, or test the value first (`{test} ? {cast} : null`)."
    )
