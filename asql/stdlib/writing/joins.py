"""Joins, and `explode`, which is a cross join with an UNNEST."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.steps import Stage
from asql.dialect.generator import no_spelling
from asql.stdlib.diagnostics import reverse as dx

Hooks = dict[str, t.Any]

# (side, kind) as SQL has them → the ASQL symbol.
_SYMBOLS: dict[str, str] = {
    "INNER": "&",
    "LEFT": "&?",
    "LEFT OUTER": "&?",
    "RIGHT": "?&",
    "RIGHT OUTER": "?&",
    "FULL": "?&?",
    "FULL OUTER": "?&?",
    "CROSS": "cross join",
}
_PRINTED_ARGS = frozenset({"this", "on", "side", "kind", "using", "method"})
_WRITE_ON = "Write the join with ON, naming the table each column comes from."

# The join types of the JSON, from a join's side and from its kind.
_SIDES = {"LEFT": "left", "RIGHT": "right", "FULL": "full"}
_KINDS = {"CROSS": "cross", "INNER": "inner", **_SIDES}
_JSON_SYMBOLS = {
    "inner": "&",
    "left": "&?",
    "right": "?&",
    "full": "?&?",
    "cross": "*",
}


def _print(stage: Stage | None, join: exp.Join, w: t.Any) -> str:
    """The join with its symbol: `&` inner, `&?` left, `?&` right, `?&?`
    full; CROSS JOIN and `FROM a, b` are `cross join`. NATURAL, SEMI, ANTI
    and ASOF are refused: ASQL has no such join."""
    method = join.text("method").upper()
    if method:
        raise no_spelling(f"{method} JOIN", _WRITE_ON, dx.SQL_JOIN_KIND, join)
    if join.args.get("using"):
        # The generator rewrites USING in a SELECT; a join on its own cannot be.
        raise no_spelling(
            "JOIN ... USING outside a SELECT", _WRITE_ON, dx.SQL_JOIN_USING, join
        )
    for arg, value in join.args.items():
        if value and arg not in _PRINTED_ARGS:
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
    symbol = _SYMBOLS.get(written)
    if symbol is None:
        raise no_spelling(
            f"{written} JOIN",
            "Filter with `in (...)` or `exists (...)` on a subquery instead.",
            dx.SQL_JOIN_KIND,
            join,
        )
    condition = f" on {w.sql(on)}" if on is not None else ""
    return f"{symbol} {w.sql(join.this)}{condition}"


def _to_json(stage: Stage, join: exp.Join, g: t.Any) -> dict[str, t.Any] | None:
    """None for a join the pipeline form has no spelling for (a subquery,
    USING, lateral, semi and anti joins): the SELECT then stays text."""
    table = join.this
    kind = (join.args.get("kind") or "").upper()
    side = (join.args.get("side") or "").upper()
    if (
        any(
            value
            for key, value in join.args.items()
            if key not in ("this", "on", "kind", "side")
        )
        or (kind and kind not in _KINDS)
        or (side and side not in _SIDES)
        or not g.is_plain_table(table)
        or table.args.get("sample")
    ):
        return None
    name = g.table_name(table)
    alias = g.table_alias(table)
    on = join.args.get("on")
    return {
        "type": "join",
        "join_type": _SIDES.get(side) or _KINDS.get(kind) or "inner",
        "table": name,
        "alias": alias if alias != name else None,
        "condition": g.expression(on) if on is not None else None,
        "_more_columns": g.columns_of(name, alias),
    }


def _from_json(transform: dict[str, t.Any], r: t.Any) -> str:
    kind = transform.get("join_type")
    expected = "the name of a join type"
    symbol = "&"
    if not r.nothing(kind):
        symbol = _JSON_SYMBOLS.get(str(r.text(kind, expected)).lower(), "")
        if not symbol:
            raise r.wrong(kind, expected)
    table = r.name(transform.get("table"), "the name of a table")
    table = r.table(table, transform.get("alias"))
    condition = transform.get("condition")
    if r.nothing(condition):
        return f"{symbol} {table}"
    return f"{symbol} {table} on {r.expression(condition, 'a join condition')}"


JOIN: Hooks = {
    "slot": "joins",
    "json": "join",
    "print": _print,
    "to_json": _to_json,
    "from_json": _from_json,
}


# The other words and symbols for a join write it the same way.
JOIN_WORD: Hooks = {"print": _print, "to_json": _to_json}


# -- explode ----------------------------------------------------------------------


def _is_explode(stage: Stage | None, join: exp.Join) -> bool:
    """`CROSS JOIN UNNEST(array) AS x(x)`: one array, the element named as
    the alias (`explode tags as tag`)."""
    unnest = join.this
    alias = unnest.args.get("alias") if isinstance(unnest, exp.Unnest) else None
    return (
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
    )


def _explode_print(stage: Stage | None, join: exp.Join, w: t.Any) -> str:
    unnest = join.this
    alias = w.sql(unnest.args["alias"], "this")
    return f"explode {w.sql(unnest.expressions[0])} as {alias}"


def _explode_json(stage: Stage, join: exp.Join, g: t.Any) -> dict[str, t.Any]:
    unnest = join.this
    return {
        "type": "explode",
        "column": g.name_or_text(unnest.expressions[0]),
        "alias": g.alias_name(unnest),
    }


def _explode_text(transform: dict[str, t.Any], r: t.Any) -> str:
    column = r.name(transform.get("column"), "a column that holds a list")
    alias = transform.get("alias")
    if r.nothing(alias):
        return f"explode {column}"
    return f"explode {column} as {r.alias(alias)}"


EXPLODE: Hooks = {
    "slot": "joins",
    "recognise": _is_explode,
    "json": "explode",
    "print": _explode_print,
    "to_json": _explode_json,
    "from_json": _explode_text,
}
