"""UI schema for the visual ASQL editor.

Two sources, joined here:

- `ui-metadata.json` holds what only a person can write: labels,
  descriptions, categories and the widgets a step's parameters use.
- The registry holds what the language itself knows: which functions, steps
  and operators exist, their aliases and their paren-free spellings.

`get_schema()` lays the registry's facts over the file, so they are never
written twice, and anything a plugin registers appears in the editor (under
the category "plugin") with the one-line `doc` it was registered with.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from asql.core import Registry

_SCHEMA_PATH = Path(__file__).parent / "ui-metadata.json"
PLUGIN_CATEGORY = "plugin"
_prose_cache: dict[str, Any] | None = None
_schema_cache: dict[str, Any] | None = None


def _prose() -> dict[str, Any]:
    """The hand-written file, read once."""
    global _prose_cache
    if _prose_cache is None:
        _prose_cache = json.loads(_SCHEMA_PATH.read_text())
    return _prose_cache


def _function_entries(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every function and aggregate entry by name (a function entry wins)."""
    entries: dict[str, dict[str, Any]] = {}
    for functions in schema["functions"].values():
        entries.update(functions)
    for name, entry in schema["aggregates"].items():
        entries.setdefault(name, entry)
    return entries


def _overlay(schema: dict[str, Any], registry: Registry) -> dict[str, Any]:
    """Lay the registry's facts over the hand-written entries."""
    entries = _function_entries(schema)
    known = set(entries)
    for listed_entry in entries.values():
        known.update(alias.lower() for alias in listed_entry.get("aliases", []))

    for function in registry.describe()["functions"]:
        name = function["name"]
        entry = entries.get(name)
        if entry is None:
            if name in known:
                continue  # listed in the file as another entry's alias
            entry = {"label": name, "description": function["doc"], "args": []}
            schema["functions"].setdefault(PLUGIN_CATEGORY, {})[name] = entry
        if function["aliases"]:
            entry["aliases"] = function["aliases"]
        else:
            entry.pop("aliases", None)
        if function["natural"] or function["spoken"]:
            entry["natural_syntax"] = True
        else:
            entry.pop("natural_syntax", None)

    transforms = schema["transforms"]
    listed = {
        keyword.upper()
        for transform in transforms.values()
        for keyword in transform.get("keywords", [])
    }
    for step in registry.steps.values():
        if step.keyword in listed or step.keyword.startswith("ASQL_"):
            continue
        if step.token is not None and not step.doc:
            continue  # a symbol spelling of a listed step (`&`, `*`)
        transforms.setdefault(
            step.keyword.lower().replace(" ", "_"),
            {
                "keywords": [step.keyword],
                "label": step.keyword.capitalize(),
                "category": PLUGIN_CATEGORY,
                "description": step.doc,
                "parameters": [],
            },
        )

    operators = schema["operators"]
    described = {spelling for group in operators.values() for spelling in group}
    for position in ("infix", "prefix"):
        for operator in registry.operators_at(position):
            if operator.spelling not in described:
                operators.setdefault("words", {})[operator.spelling] = {
                    "label": operator.spelling,
                    "description": operator.doc,
                    "position": position,
                }
    return schema


def get_schema(registry: Registry | None = None) -> dict[str, Any]:
    """The full UI schema, for the standard language or for `registry`."""
    global _schema_cache
    if registry is not None:
        return _overlay(copy.deepcopy(_prose()), registry)
    if _schema_cache is None:
        from asql.stdlib import REGISTRY

        _schema_cache = _overlay(copy.deepcopy(_prose()), REGISTRY)
    return _schema_cache


def get_operation_schema(operation_type: str) -> dict[str, Any]:
    """
    Get UI schema for an operation type.

    Args:
        operation_type: Type of operation (e.g., 'where', 'join')

    Returns:
        Dict with schema metadata, or empty dict if not found
    """
    return get_schema().get("transforms", {}).get(operation_type, {})


def list_all_operations() -> list[dict[str, Any]]:
    """
    List all available operations with their metadata.

    Returns:
        List of operation metadata dicts
    """
    operations = []
    transforms = get_schema().get("transforms", {})
    for op_type, schema in transforms.items():
        operations.append(
            {
                "type": op_type,
                "label": schema.get("label", op_type.title()),
                "description": schema.get("description", ""),
                "category": schema.get("category", "other"),
            }
        )
    return operations


def get_aggregate_options() -> list[dict[str, Any]]:
    """Get aggregate function options for UI dropdown."""
    options = []
    aggregates = get_schema().get("aggregates", {})
    for name, agg_data in aggregates.items():
        option = {
            "value": name,
            "label": agg_data.get("label", name),
            "description": agg_data.get("description", ""),
        }
        # Include additional metadata
        if "aliases" in agg_data:
            option["aliases"] = agg_data["aliases"]
        if "types" in agg_data:
            option["types"] = agg_data["types"]
        if agg_data.get("natural_syntax"):
            option["natural_syntax"] = True
        options.append(option)
    return options


def get_function_options(category: str | None = None) -> list[dict[str, Any]]:
    """Get function options for UI dropdown.

    Args:
        category: Optional category filter (e.g., 'date', 'window', 'string')

    Returns:
        List of function metadata dicts
    """
    options = []
    functions = get_schema().get("functions", {})

    for cat_name, funcs in functions.items():
        # Skip if category filter doesn't match
        if category and cat_name != category:
            continue

        for name, func_data in funcs.items():
            option = {
                "value": name,
                "label": func_data.get("label", name),
                "description": func_data.get("description", ""),
                "category": cat_name,
                "args": func_data.get("args", []),
                "returns": func_data.get("returns", "any"),
            }
            # Include additional metadata
            if "aliases" in func_data:
                option["aliases"] = func_data["aliases"]
            if func_data.get("asql_only"):
                option["asql_only"] = True
            if func_data.get("natural_syntax"):
                option["natural_syntax"] = True
            options.append(option)

    return options


def get_function_categories() -> list[dict[str, Any]]:
    """Get function categories with their functions.

    Returns:
        List of category dicts with functions
    """
    categories = []
    functions = get_schema().get("functions", {})

    for cat_name, funcs in functions.items():
        category = {
            "name": cat_name,
            "label": cat_name.replace("_", " ").title(),
            "functions": [],
        }
        for name, func_data in funcs.items():
            category["functions"].append(
                {
                    "value": name,
                    "label": func_data.get("label", name),
                }
            )
        categories.append(category)

    return categories


def get_operators() -> dict[str, Any]:
    """Get all operator definitions.

    Returns:
        Dict with operator categories (comparison, string, null, list, logical)
    """
    return get_schema().get("operators", {})


def get_metadata() -> dict[str, Any]:
    """Get all visual editor metadata in a single call.

    Returns:
        Dict with operators, aggregates, functions, transforms, joins, data_types, time_units
    """
    schema = get_schema()
    return {
        "operators": schema.get("operators", {}),
        "aggregates": schema.get("aggregates", {}),
        "functions": schema.get("functions", {}),
        "transforms": schema.get("transforms", {}),
        "joins": schema.get("joins", {}),
        "data_types": schema.get("data_types", []),
        "time_units": schema.get("time_units", []),
    }
