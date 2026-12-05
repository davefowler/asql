"""Visual ASQL JSON, read (`read="visual_asql"`) and written."""

from __future__ import annotations

import json


def _json(query: object) -> dict[str, object]:
    return {"sql": json.dumps(query), "read": "visual_asql"}


CASES: dict[str, dict[str, object]] = {
    "ERR-JSON-NO-PIPELINE": _json([]),
    "ERR-JSON-NO-SOURCE": _json({"from": {}, "transforms": []}),
    "ERR-JSON-UNKNOWN-TYPE": _json(
        {"from": {"table": "orders"}, "transforms": [{"type": "cohort"}]}
    ),
    "ERR-STAR-MODIFIER": {
        "sql": "SELECT * REPLACE (a + 1 AS a) FROM t",
        "read": "duckdb",
        "write": "visual_asql",
    },
}
