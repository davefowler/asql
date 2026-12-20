"""`try_cast` on Snowflake, whose TRY_CAST accepts a text operand only."""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types


def _is_text(operand: exp.Expr) -> bool:
    """Whether the operand's type can be told to be text without a schema."""
    typed = annotate_types(operand.copy(), dialect="snowflake")
    return typed.is_type(*exp.DataType.TEXT_TYPES)


def transform_snowflake_try_cast(ast: exp.Expr) -> exp.Expr:
    """Keep `try_cast(x as type)` a TRY_CAST by handing it text.

    sqlglot's Snowflake generator prints a TRY_CAST whose operand is not
    known to be text as a plain CAST, which raises on the rows `try_cast` is
    there to turn into NULL. `TRY_CAST(CAST(x AS VARCHAR) AS type)` is the
    form Snowflake accepts for any operand; a text operand is left as written.
    """
    for node in list(ast.find_all(exp.TryCast)):
        if not _is_text(node.this):
            node.set("this", exp.cast(node.this.copy(), exp.DataType.Type.TEXT))
        # Tells the generator the operand is text, so it does not fall back.
        node.set("requires_string", True)
    return ast
