"""What sqlglot's generator refuses for a target, as an ASQL error.

sqlglot describes the construct in its own words ("PIVOT unsupported"), and
for some it gives advice about its own API. A refusal ASQL can say more
about, with what to write instead, has a code of its own here; any other is
`ERR-TARGET-UNSUPPORTED` with sqlglot's description.

sqlglot reports everything it could not write in one error, a description
to a paragraph. One kind of refusal is reported under its code. Several
kinds are all reported, under `ERR-TARGET-UNSUPPORTED`, each as ASQL
describes it: none is hidden behind the first.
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


def _one(ast: exp.Expr, target: str, feature: str) -> ASQLDialectError:
    """The error for one description of sqlglot's."""
    pivots = list(ast.find_all(exp.Pivot))
    if (
        feature == "PIVOT unsupported"
        and pivots
        and not any(pivot.args.get("unpivot") for pivot in pivots)
    ):
        return ASQLDialectError.from_code(TARGET_NO_PIVOT, target=target)
    if feature.startswith(_SQLITE_INTERVAL):
        return ASQLDialectError.from_code(TARGET_INTERVAL_NEEDS_TYPE, target=target)
    return ASQLDialectError.from_code(
        TARGET_UNSUPPORTED, target=target, feature=feature
    )


def refusal(ast: exp.Expr, target: str | None, feature: str) -> ASQLDialectError:
    """The error for `feature`, sqlglot's description of what it cannot
    write of `ast` for `target`: one description, or several with a blank
    line between them."""
    name = target or "the target"
    described = dict.fromkeys(
        part.strip() for part in feature.split("\n\n") if part.strip()
    )
    errors = [_one(ast, name, part) for part in described] or [_one(ast, name, feature)]
    codes = {error.code for error in errors}
    if len(codes) == 1 and (len(errors) == 1 or codes != {TARGET_UNSUPPORTED.code}):
        return errors[0]
    said = []
    for part, error in zip(described, errors, strict=True):
        diagnostic = error.diagnostic
        if error.code == TARGET_UNSUPPORTED.code or diagnostic is None:
            said.append(part)
        else:
            said.append(f"{diagnostic.message}. {diagnostic.fix}".rstrip(". "))
    return ASQLDialectError.from_code(
        TARGET_UNSUPPORTED,
        target=name,
        feature="; ".join(f"({at}) {each}" for at, each in enumerate(said, 1)),
    )
