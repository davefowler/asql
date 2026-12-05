"""The playground's settings form, read from the settings registry.

Which settings exist, their defaults, their allowed values, which group they
belong to and what they do are the registry's facts
(`asql/stdlib/settings.py`). This module only adds what a form needs on top:
nicer labels for some names and values. A label for a setting or a value the
registry does not have is never shown, so the form cannot drift from the
compiler.
"""

from __future__ import annotations

import typing as t

from asql.core import Registry
from asql.core.settings import Setting

_GROUPS: dict[str, dict[str, str]] = {
    "compile": {
        "title": "Compile Settings",
        "description": "Settings that affect how ASQL is compiled to SQL",
    },
    "style": {
        "title": "Style Settings",
        "description": "Settings that affect ASQL output style (for SQL → ASQL)",
    },
}

# Presentation only. Anything missing falls back to the name itself.
_LABELS: dict[str, str] = {
    "include_transpilation_comments": "Transpilation Comments",
    "equality": "Equality Operator",
    "count": "Count Notation",
    "coalesce": "Null Coalescing",
    "descending": "Descending Order",
    "cast": "Type Casting",
    "quotes": "String Quotes",
    "squash_empty_ctes": "Squash Empty CTEs",
    "keep_final_empty_cte": "Keep Final Empty CTE",
}
_CHOICE_LABELS: dict[str, dict[str, str]] = {
    "equality": {"single": "= (SQL style)", "double": "== (Python style)"},
    "count": {"hash": "# (shorthand)", "function": "count(*) (function)"},
    "coalesce": {"operator": "?? (operator)", "function": "coalesce() (function)"},
    "descending": {"prefix": "-col (prefix)", "suffix": "col DESC (suffix)"},
    "cast": {
        "double_colon": ":: (PostgreSQL)",
        "function": "CAST() (SQL standard)",
    },
    "quotes": {"double": '"double"', "single": "'single'"},
    "function_shorthand": {
        "underscore": "sum_amount (underscore)",
        "space": "sum amount (space)",
        "parens": "sum(amount) (parens)",
    },
}


def _field(setting: Setting) -> dict[str, t.Any] | None:
    """One form field, or None for a setting the form has no control for
    (free text and mappings: `extend_dialect`, `schema`, the alias templates)."""
    field: dict[str, t.Any] = {
        "name": setting.name,
        "label": _LABELS.get(setting.name, setting.name.replace("_", " ").title()),
        "default": setting.default,
        "description": setting.description,
    }
    if setting.boolean:
        return {**field, "type": "boolean"}
    if setting.choices:
        labels = _CHOICE_LABELS.get(setting.name, {})
        options: list[t.Any] = [
            {"value": choice, "label": labels[choice]} if choice in labels else choice
            for choice in setting.choices
        ]
        return {**field, "type": "select", "options": options}
    return None


def settings_schema(registry: Registry) -> dict[str, t.Any]:
    """`{"compile": {title, description, fields}, "style": {...}}` for `registry`."""
    schema: dict[str, t.Any] = {
        group: {**prose, "fields": []} for group, prose in _GROUPS.items()
    }
    for setting in registry.settings.values():
        field = _field(setting)
        if field is not None:
            schema[setting.group]["fields"].append(field)
    return schema
