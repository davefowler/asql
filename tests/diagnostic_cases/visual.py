"""Visual ASQL JSON, read (`read="visual_asql"`) and written."""

from __future__ import annotations

import json
import typing as t

from sqlglot import exp

from asql import Plugin


def _a_shape_step() -> Plugin:
    plugin = Plugin("top")

    @plugin.step("top", shape="<n:number> by <key:ordering>", writes=("order", "limit"))
    def top(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.order_by(*operands.key, copy=False).limit(operands.n, copy=False)

    return plugin


def _json(query: object) -> dict[str, object]:
    return {"sql": json.dumps(query), "read": "visual_asql"}


CASES: dict[str, dict[str, object]] = {
    "ERR-JSON-NO-PIPELINE": _json([]),
    "ERR-JSON-NO-SOURCE": _json({"from": {}, "transforms": []}),
    "ERR-JSON-UNKNOWN-TYPE": _json(
        {"from": {"table": "orders"}, "transforms": [{"type": "cohort"}]}
    ),
    # `top <n> by <key>` without its key.
    "ERR-JSON-MISSING-OPERAND": {
        **_json(
            {"from": {"table": "orders"}, "transforms": [{"type": "top", "n": "5"}]}
        ),
        "plugins": [_a_shape_step()],
    },
    # A number where the condition of a `where` belongs.
    "ERR-JSON-WRONG-VALUE": _json(
        {
            "from": {"table": "orders"},
            "transforms": [{"type": "where", "condition": 5}],
        }
    ),
    "ERR-STAR-MODIFIER": {
        "sql": "SELECT * REPLACE (a + 1 AS a) FROM t",
        "read": "duckdb",
        "write": "visual_asql",
    },
}
