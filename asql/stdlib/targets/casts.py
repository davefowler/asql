"""`try_cast` on targets that have no cast returning NULL on failure."""

from __future__ import annotations

from sqlglot import exp

from asql.dialect.generator import cast_operand_sql
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_NO_TRY_CAST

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
    test = "<a test that the value converts>"
    kept = ""
    if dialect == "sqlite":
        # SQLite's cast never fails, and stock SQLite has no REGEXP for `matches`.
        why = (
            ", and a cast there does not fail: a value that does not convert "
            "to a number becomes 0, or the number it starts with ('12abc' "
            "becomes 12), instead of NULL"
        )
        if integer:
            # '12' and '-3' survive the trip to a number and back; 'abc',
            # '12abc', '007' and ' 5' do not.
            test = f"{cast}::TEXT = {value}"
            kept = ", which keeps text that is exactly an integer"
    else:
        why = (
            ": a cast there fails on a value that does not convert, and "
            "nothing returns NULL instead"
        )
        if integer:
            test = f"{value} matches '^-?[0-9]+$'"
    raise ASQLDialectError.from_code(
        TARGET_NO_TRY_CAST,
        node=node,
        target=dialect,
        why=why,
        cast=cast,
        test=test,
        kept=kept,
    )
