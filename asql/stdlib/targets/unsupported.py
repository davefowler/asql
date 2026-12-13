"""What sqlglot's generator refuses for a target, as an ASQL error.

sqlglot describes the construct in its own words ("PIVOT unsupported",
"Named columns are not supported in table alias"), and for some it gives
advice about its own API. `REFUSALS` is the table of the ones ASQL knows the
feature behind: each has a code of its own, a message that names the ASQL
feature and a fix that is ASQL the target compiles. Any other is
`ERR-TARGET-UNSUPPORTED` with sqlglot's description.

A step the target has no clause for and that can be written with what it
has (`unpivot`, `sample N%`) never gets here: `capabilities.py` rewrites it.

sqlglot reports everything it could not write in one error, a description
to a paragraph. One kind of refusal is reported under its code. Several
kinds are all reported, under `ERR-TARGET-UNSUPPORTED`, each as ASQL
describes it: none is hidden behind the first.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

from asql.core.diagnostics import DiagnosticDef
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_INTERVAL_NEEDS_TYPE,
    TARGET_NO_EXPLODE,
    TARGET_NO_FILL,
    TARGET_NO_PIVOT,
    TARGET_UNSUPPORTED,
)


def _no_fields(ast: exp.Expr) -> dict[str, str] | None:
    return {}


def _a_pivot(ast: exp.Expr) -> dict[str, str] | None:
    pivots = list(ast.find_all(exp.Pivot))
    if pivots and not any(pivot.args.get("unpivot") for pivot in pivots):
        return {}
    return None


def _a_fill(ast: exp.Expr) -> dict[str, str] | None:
    """Which of `fill_forward` and `fill_backward` the IGNORE NULLS is."""
    for node in ast.find_all(exp.IgnoreNulls):
        backward = isinstance(node.this, exp.FirstValue)
        return {"function": "fill_backward" if backward else "fill_forward"}
    return None


def _an_unnest(ast: exp.Expr) -> dict[str, str] | None:
    return {} if ast.find(exp.Unnest) is not None else None


@dataclass(frozen=True)
class Refusal:
    """One description of sqlglot's and the code it is reported under.

    `says` is how the description starts or what it holds. `fields(ast)`
    gives the fields of the message, or None when the query is not the
    feature this entry is about (the description then stays sqlglot's).
    """

    says: str
    definition: DiagnosticDef
    fields: t.Callable[[exp.Expr], dict[str, str] | None] = _no_fields


REFUSALS: tuple[Refusal, ...] = (
    Refusal("PIVOT unsupported", TARGET_NO_PIVOT, _a_pivot),
    # `d + INTERVAL ...` for a `d` of unknown type.
    Refusal(
        "SQLite DATE() may discard the time in interval arithmetic",
        TARGET_INTERVAL_NEEDS_TYPE,
    ),
    Refusal("does not support IGNORE NULLS", TARGET_NO_FILL, _a_fill),
    # How it refuses `UNNEST(tags) AS tag(tag)` for SQLite.
    Refusal(
        "Named columns are not supported in table alias",
        TARGET_NO_EXPLODE,
        _an_unnest,
    ),
)


def _one(ast: exp.Expr, target: str, feature: str) -> ASQLDialectError:
    """The error for one description of sqlglot's."""
    for known in REFUSALS:
        if known.says not in feature:
            continue
        fields = known.fields(ast)
        if fields is not None:
            return ASQLDialectError.from_code(
                known.definition, None, target=target, **fields
            )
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
