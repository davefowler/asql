"""Queries over a semantic graph: metrics and relationship attributes."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from asql.schema import Schema
from asql.semantic import SemanticGraph

_GRAPH = yaml.safe_load(
    (Path(__file__).parent.parent / "semantic" / "marketplace.graph.yaml").read_text()
)


def _schema(data: dict[str, object] = _GRAPH) -> Schema:
    return Schema.from_graph(SemanticGraph.from_dict(data))


def _country_on_two_models() -> Schema:
    data = copy.deepcopy(_GRAPH)
    attributes = data["models"]["user_settings"]["relationships"]["user"]["attributes"]
    attributes["country"] = "theme"
    return _schema(data)


_ITEMS = (
    "from transactions & line_items "
    "on transactions.transaction_id = line_items.transaction_id "
)

CASES: dict[str, dict[str, object]] = {
    "ERR-METRIC-UNSAFE-JOIN": {
        "sql": _ITEMS + "group by line_items.quantity ( volume )",
        "schema": _schema(),
    },
    "ERR-METRIC-IN-WHERE": {
        "sql": "from transactions where volume > 100 group by status ( volume )",
        "schema": _schema(),
    },
    "ERR-METRIC-JOIN-NEEDS-GROUP-BY": {
        "sql": _ITEMS + "select volume",
        "schema": _schema(),
    },
    "ERR-METRIC-JOIN-NEEDS-FANOUT-PROTECTION": {
        "sql": _ITEMS + "group by transactions.status ( volume )",
        "schema": _schema(),
        "fanout_protection": False,
    },
    "ERR-METRIC-WRONG-MODEL": {
        "sql": "from line_items group by quantity ( volume )",
        "schema": _schema(),
    },
    "ERR-RELATIONSHIP-ALIAS-CLASH": {
        "sql": "from transactions & (from user_profiles) as buyer "
        "on transactions.buyer_id = buyer.user_id "
        "group by buyer.country ( # as n )",
        "schema": _schema(),
    },
    "ERR-RELATIONSHIP-PREDICATE-KEY": {
        "sql": "from user_addresses select as_of.ts",
        "schema": _schema(),
    },
    "ERR-ATTRIBUTE-AMBIGUOUS": {
        "sql": "from transactions group by buyer.country ( volume )",
        "schema": _country_on_two_models(),
    },
    "ERR-ATTRIBUTE-GRAIN-NOT-UNIQUE": {
        "sql": "from transactions group by buyer.region ( volume )",
        "schema": _schema(),
    },
    "ERR-ATTRIBUTE-NOT-FOUND": {
        "sql": "from transactions group by buyer.nickname ( volume )",
        "schema": _schema(),
    },
}
