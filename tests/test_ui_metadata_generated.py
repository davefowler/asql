"""`asql/ui-metadata.json` is generated: the registry, with the overlay of
what the registry does not hold (`asql/ui-overlay.json`) laid under it."""

from __future__ import annotations

import json

import asql
from asql import ui_schema
from asql.stdlib import REGISTRY

DESCRIBED = REGISTRY.describe()
REGISTERED = {function["name"] for function in DESCRIBED["functions"]} | {
    alias for function in DESCRIBED["functions"] for alias in function["aliases"]
}
OVERLAY = json.loads(ui_schema.OVERLAY_PATH.read_text())


def test_the_committed_file_is_what_the_registry_gives():
    assert ui_schema.SCHEMA_PATH.read_text() == ui_schema.schema_json(), (
        "asql/ui-metadata.json is out of date: run `just ui-metadata`"
    )
    assert ui_schema.get_schema() == ui_schema.build_schema(REGISTRY)


class TestWhatTheRegistryGives:
    def test_a_function_is_described_by_its_registration(self):
        plugin = asql.Plugin("acme")

        @plugin.function(category="math", label="percent", returns="number")
        def pct(num, den, scale=None):
            """Share of `den`, as a percentage."""
            return num / den

        plugin.macro("twice(x)", "x * 2", doc="Double it.")
        schema = ui_schema.build_schema(REGISTRY.extended([plugin]))
        assert schema["functions"]["math"]["pct"] == {
            "label": "percent",
            "description": "Share of `den`, as a percentage.",
            "args": ["num", "den", "scale?"],
            "returns": "number",
        }
        assert schema["functions"][ui_schema.PLUGIN_CATEGORY]["twice"] == {
            "label": "twice",
            "description": "Double it.",
            "args": ["x"],
            "returns": "any",
        }

    def test_every_registered_function_has_an_entry_made_from_it(self):
        schema = ui_schema.get_schema()
        entries = {**schema["aggregates"]}
        for functions in schema["functions"].values():
            entries.update(functions)
        for function in DESCRIBED["functions"]:
            entry = entries[function["name"]]
            assert entry["description"] == function["doc"], function["name"]
            assert entry["args"] == function["args"], function["name"]
            assert entry.get("aliases", []) == function["aliases"], function["name"]
            # Filed by the registration, not under "plugin".
            assert function["category"], function["name"]
        assert ui_schema.PLUGIN_CATEGORY not in schema["functions"]

    def test_names_the_hand_written_file_had_wrong(self):
        schema = ui_schema.get_schema()
        # `prior` and `next` are functions of their own, not names of lag/lead.
        assert {"prior", "next"} <= set(schema["functions"]["window"])
        # `count_distinct(x)` is no ASQL function and `unique` no alias.
        assert "count_distinct" not in schema["aggregates"]
        # `where` has one keyword; `filter` and `if` start no step.
        assert schema["transforms"]["where"]["keywords"] == ["WHERE"]
        # `||` concatenates text; it is not `or`.
        assert "symbol" not in schema["operators"]["logical"]["or"]

    def test_a_step_is_described_by_its_registration(self):
        steps = {step["keyword"]: step for step in DESCRIBED["steps"]}
        transforms = ui_schema.get_schema()["transforms"]
        for keyword, step in steps.items():
            entry = transforms[keyword.replace(" ", "_")]
            assert entry["keywords"] == [keyword.upper()]
            assert entry["description"] == step["doc"], keyword
            assert entry["category"] != ui_schema.PLUGIN_CATEGORY, keyword

    def test_a_word_operator_is_described_by_its_registration(self):
        operators = ui_schema.get_schema()["operators"]
        for position, listed in DESCRIBED["operators"].items():
            for operator in listed:
                group = operator["category"] or "words"
                assert operators[group][operator["spelling"]] == {
                    "label": operator["spelling"],
                    "description": operator["doc"],
                    "position": position,
                }


class TestTheOverlayHoldsOnlyWhatTheRegistryLacks:
    def test_no_function_asql_registers(self):
        written = set(OVERLAY["aggregates"])
        for functions in OVERLAY["functions"].values():
            for name, entry in functions.items():
                written |= {name, *entry.get("aliases", [])}
        assert not written & REGISTERED

    def test_no_word_operator_asql_registers(self):
        registered = {
            operator["spelling"]
            for listed in DESCRIBED["operators"].values()
            for operator in listed
        }
        written = {name for group in OVERLAY["operators"].values() for name in group}
        assert not written & registered

    def test_a_step_entry_is_layout_for_a_registered_step(self):
        steps = {step["keyword"].replace(" ", "_") for step in DESCRIBED["steps"]}
        for name, entry in OVERLAY["transforms"].items():
            if name == "from":
                continue  # the source: no step registers it
            assert name in steps, f"{name}: no such step is registered"
            # What it is called and what it does are the registration's.
            assert not {"keywords", "description"} & set(entry), name
