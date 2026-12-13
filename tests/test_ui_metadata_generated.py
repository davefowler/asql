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
            "asql_only": True,
        }
        assert schema["functions"][ui_schema.PLUGIN_CATEGORY]["twice"] == {
            "label": "twice",
            "description": "Double it.",
            "args": ["x"],
            "returns": "any",
            "asql_only": True,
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
            # By its transform type, which `left` and `cross` share with `join`.
            (entry,) = [
                entry
                for entry in transforms.values()
                if keyword.upper() in entry["keywords"]
            ]
            if entry["keywords"][0] == keyword.upper():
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


class TestTheRegistryWinsOverTheOverlay:
    """A name a plugin registers is described by its registration, wherever
    the overlay lists it: one rule for functions, aggregates and operators."""

    def _schema(self) -> dict:
        from sqlglot import exp

        plugin = asql.Plugin("acme")
        plugin.builder(
            "ROUND",
            exp.Round.from_arg_list,
            category="math",
            args=["number"],
            doc="Round half to even.",
        )
        plugin.builder("MEDIAN", exp.Median.from_arg_list, doc="The middle value.")
        plugin.builder(
            "STDDEV",
            exp.Stddev.from_arg_list,
            category=ui_schema.AGGREGATE_CATEGORY,
            doc="Spread.",
        )
        return ui_schema.build_schema(REGISTRY.extended([plugin]))

    def test_a_function_the_overlay_lists(self):
        schema = self._schema()
        assert schema["functions"]["math"]["round"]["description"] == (
            "Round half to even."
        )
        assert schema["functions"]["math"]["round"]["args"] == ["number"]

    def test_an_aggregate_the_overlay_lists(self):
        schema = self._schema()
        assert schema["aggregates"]["stddev"]["description"] == "Spread."
        # Registered with no category: listed once, with the plugin's.
        assert "median" not in schema["aggregates"]
        assert schema["functions"][ui_schema.PLUGIN_CATEGORY]["median"][
            "description"
        ] == ("The middle value.")

    def test_no_name_is_listed_twice(self):
        schema = self._schema()
        names = list(schema["aggregates"])
        for functions in schema["functions"].values():
            names.extend(functions)
        assert len(names) == len(set(names))
        spellings = [s for group in schema["operators"].values() for s in group]
        assert len(spellings) == len(set(spellings))

    def test_the_overlay_names_no_function_inside_a_step_s_layout(self):
        # `group_by` carried its own list of aggregates (with `count_distinct`).
        text = ui_schema.OVERLAY_PATH.read_text()
        assert "count_distinct" not in text
        for name, entry in OVERLAY["transforms"].items():
            for parameter in entry.get("parameters", []):
                assert "functions" not in parameter, name


class TestTheEndpoints:
    """`/api/visual/aggregates` and `/api/visual/functions` keep the keys
    they returned, derived from the registrations."""

    @staticmethod
    def _get(endpoint, *args):
        import asyncio

        return asyncio.run(endpoint(*args))

    def test_aggregates_say_which_types_they_take(self):
        import importlib

        app = importlib.import_module("asql.playground.app")

        listed = self._get(app.list_aggregate_functions)["aggregates"]
        by_name = {option["value"]: option for option in listed}
        assert all(option["types"] for option in listed)
        assert by_name["sum"]["types"] == ["number", "integer", "float"]
        assert by_name["median"]["types"] == ["number", "integer", "float"]
        assert by_name["count"]["types"] == ["any"]
        assert by_name["string_agg"]["types"] == ["string"]
        assert by_name["sum"]["aliases"] == ["total"]
        assert by_name["sum"]["natural_syntax"] is True

    def test_functions_say_which_are_asql_s(self):
        import importlib

        app = importlib.import_module("asql.playground.app")

        listed = self._get(app.list_functions, None)["functions"]
        by_name = {option["value"]: option for option in listed}
        # The call is ASQL's: sqlglot alone would not expand it.
        for name in ("days_since", "running_sum", "bucket", "prior", "slugify"):
            assert by_name[name]["asql_only"] is True, name
        # SQL's own.
        for name in ("coalesce", "upper", "row_number", "lag"):
            assert "asql_only" not in by_name[name], name
        assert by_name["days_since"]["natural_syntax"] is True
        assert by_name["round"]["returns"] == "number"

    def test_asql_only_is_the_registration_s_call(self):
        calls = {f["name"]: f["call"] for f in DESCRIBED["functions"]}
        schema = ui_schema.get_schema()
        entries = {**schema["aggregates"]}
        for functions in schema["functions"].values():
            entries.update(functions)
        for name, entry in entries.items():
            assert bool(entry.get("asql_only")) == calls.get(name, False), name
        # `sum(x)` is SQL's call; ASQL adds `sum x`.
        assert calls["sum"] is False and calls["uniq"] is True
