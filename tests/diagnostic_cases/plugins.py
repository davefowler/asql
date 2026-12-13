"""A plugin's hook that misbehaves: the codes `asql.core` reports about the
plugin and not about the query (`asql/core/checked.py`)."""

from __future__ import annotations

import typing as t

from asql import Plugin


def _careless() -> Plugin:
    plugin = Plugin("careless")

    @plugin.step("keep_some", writes=("limit",))
    def keep_some(lowering: t.Any, query: t.Any, operands: None) -> t.Any:
        query.limit(10, copy=False)  # and no `return`

    @plugin.function
    def ratio(part: t.Any, whole: t.Any) -> t.Any:
        return {}["scale"]

    return plugin


_CARELESS = _careless()

CASES: dict[str, dict[str, object]] = {
    "ERR-PLUGIN-HOOK-RESULT": {"sql": "from orders keep_some", "plugins": [_CARELESS]},
    "ERR-PLUGIN-HOOK-RAISED": {
        "sql": "from orders select ratio(amount, total) as r",
        "plugins": [_CARELESS],
    },
}
