"""`regexp_replace(text, pattern, replacement, 'i')` where the target has
no flags argument.

DuckDB and PostgreSQL take flags as the fourth argument. sqlglot prints the
flags there for every target, and most read that argument as the position to
start at (Snowflake, MySQL, Oracle), take three arguments only, or have the
flags dropped (Spark): SQL that fails when it is run, or runs without the
flag. Those are refused. The advice is a pattern that says what the flag
would (`[A-Za-z]`), which any regular expression reads; a flag inside the
pattern (`(?i)`) only for the engines that document one, which Snowflake,
Oracle and Redshift do not.
"""

from __future__ import annotations

from sqlglot import exp

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_REGEXP_FLAGS

# The targets whose REGEXP_REPLACE reads a fourth argument of text as flags.
TAKE_FLAGS = ("duckdb", "postgres")


def reject_regexp_flags(ast: exp.Expr, target: str) -> exp.Expr:
    """Refuse a `regexp_replace` with flags, for a `target` that is none of
    `TAKE_FLAGS`; `ast` as it is otherwise."""
    for call in ast.find_all(exp.RegexpReplace):
        flags = call.args.get("modifiers")
        if flags is not None:
            raise ASQLDialectError.from_code(
                TARGET_REGEXP_FLAGS, node=call, target=target, flags=flags.name
            )
    return ast
