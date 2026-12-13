"""Joins, and `explode`, which is a cross join with an UNNEST."""

from __future__ import annotations

from sqlglot import exp

from asql.core.shapes import Operands
from asql.core.steps import Stage
from asql.dialect.generator import no_spelling
from asql.stdlib.diagnostics import reverse as dx
from asql.stdlib.operands import Joined

# (side, kind) as SQL has them → the join type.
_TYPES: dict[str, str] = {
    "INNER": "inner",
    "LEFT": "left",
    "LEFT OUTER": "left",
    "RIGHT": "right",
    "RIGHT OUTER": "right",
    "FULL": "full",
    "FULL OUTER": "full",
    "CROSS": "cross",
}
_READ_ARGS = frozenset({"this", "on", "side", "kind", "using", "method"})
_WRITE_ON = "Write the join with ON, naming the table each column comes from."


def join(stage: Stage | None, join: exp.Join) -> Joined:
    """The join and its type; CROSS JOIN and `FROM a, b` are `cross join`.
    NATURAL, SEMI, ANTI and ASOF are refused: ASQL has no such join."""
    method = join.text("method").upper()
    if method:
        raise no_spelling(f"{method} JOIN", _WRITE_ON, dx.SQL_JOIN_KIND, join)
    if join.args.get("using"):
        # The generator rewrites USING in a SELECT; a join on its own cannot be.
        raise no_spelling(
            "JOIN ... USING outside a SELECT", _WRITE_ON, dx.SQL_JOIN_USING, join
        )
    for arg, value in join.args.items():
        if value and arg not in _READ_ARGS:
            raise no_spelling(
                f"a join's {arg.strip('_').upper().replace('_', ' ')}",
                "Keep this query in SQL.",
            )

    kind = (join.args.get("kind") or "").upper()
    side = (join.args.get("side") or "").upper()
    on = join.args.get("on")
    # `FROM a, b` is every pair of rows; `& b` would ask ASQL to find a
    # relationship to join on.
    written = " ".join(part for part in (side, kind) if part) or (
        "CROSS" if on is None else "INNER"
    )
    join_type = _TYPES.get(written)
    if join_type is None:
        raise no_spelling(
            f"{written} JOIN",
            "Filter with `in (...)` or `exists (...)` on a subquery instead.",
            dx.SQL_JOIN_KIND,
            join,
        )
    return Joined(join_type, join.this, on)


def explode(stage: Stage | None, join: exp.Join) -> Operands | None:
    """`CROSS JOIN UNNEST(array) AS x(x)`: one array, the element named as
    the alias (`explode tags as tag`)."""
    unnest = join.this
    alias = unnest.args.get("alias") if isinstance(unnest, exp.Unnest) else None
    if not (
        isinstance(unnest, exp.Unnest)
        and (join.args.get("kind") or "").upper() == "CROSS"
        and not any(
            value for key, value in join.args.items() if key not in ("this", "kind")
        )
        and len(unnest.expressions) == 1
        and not unnest.args.get("offset")
        and bool(unnest.alias)
        and isinstance(alias, exp.TableAlias)
        and [column.name for column in alias.columns] == [unnest.alias]
    ):
        return None
    return Operands(array=unnest.expressions[0], name=alias.this)
