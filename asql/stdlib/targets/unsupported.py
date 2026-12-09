"""What sqlglot's generator refuses for a target, as an ASQL error.

sqlglot describes the construct in its own words ("PIVOT unsupported"), and
for some it gives advice about its own API. A refusal ASQL can say more
about, with what to write instead, has a code of its own here; any other is
`ERR-TARGET-UNSUPPORTED` with sqlglot's description.
"""

from __future__ import annotations

from sqlglot import exp

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_INTERVAL_NEEDS_TYPE,
    TARGET_NO_PIVOT,
    TARGET_UNSUPPORTED,
)

# How sqlglot's SQLite generator starts its refusal of `d + INTERVAL ...`
# for a `d` of unknown type.
_SQLITE_INTERVAL = "SQLite DATE() may discard the time in interval arithmetic"


def refusal(ast: exp.Expr, target: str | None, feature: str) -> ASQLDialectError:
    """The error for `feature`, sqlglot's description of what it cannot
    write of `ast` for `target`."""
    name = target or "the target"
    pivots = list(ast.find_all(exp.Pivot))
    if (
        feature == "PIVOT unsupported"
        and pivots
        and not any(pivot.args.get("unpivot") for pivot in pivots)
    ):
        return ASQLDialectError.from_code(TARGET_NO_PIVOT, target=name)
    if feature.startswith(_SQLITE_INTERVAL):
        return ASQLDialectError.from_code(TARGET_INTERVAL_NEEDS_TYPE, target=name)
    return ASQLDialectError.from_code(TARGET_UNSUPPORTED, target=name, feature=feature)
