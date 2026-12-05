"""Malformed schema descriptions: a wrong value at every level of the form
`Schema.from_dict` reads. Shared by the unit tests of the loader and the
tests of the `asql` command's `--schema`."""

from __future__ import annotations

import copy
import typing as t

GOOD: dict[str, t.Any] = {
    "tables": {
        "orders": {
            "columns": [
                "id",
                {"name": "user_id", "type": "int", "unique": False},
                {"name": "status", "distinct_values": ["open", "paid"]},
            ]
        },
        "users": ["id", "name"],
        "items": {"columns": {"id": "int", "sku": {"type": "text"}, "note": None}},
    },
    "relationships": [
        {
            "from_table": "orders",
            "from_column": "user_id",
            "to_table": "users",
            "to_column": "id",
            "alias": "buyer",
            "source": "explicit",
        },
        {"from": "orders.user_id", "to": "users.id"},
    ],
}

VALUES: dict[str, t.Any] = {
    "null": None,
    "a number": 5,
    "text": "nope",
    "empty text": "",
    "a list": [1],
    "a mapping": {"x": 1},
    "true": True,
}

# Where a wrong value goes: the path to it, the kinds of value that are
# wrong there, and the path the message must name.
_SPOTS: list[tuple[tuple[t.Any, ...], str, str]] = [
    ((), "null,a number,text,empty text,a list,true", "the schema"),
    (("tables",), "null,a number,text,empty text,a list,true", "tables"),
    # null is not here: a table or its columns left null is a table with none.
    (("tables", "orders"), "a number,text,empty text,true", "tables.orders"),
    (
        ("tables", "orders", "columns"),
        "a number,text,empty text,true",
        "tables.orders.columns",
    ),
    (
        ("tables", "orders", "columns", 0),
        "null,a number,empty text,a list,true",
        "tables.orders.columns[0]",
    ),
    (("tables", "users", 1), "null,a number,empty text,a list,true", "tables.users[1]"),
    (
        ("tables", "orders", "columns", 1, "name"),
        "null,a number,empty text,a list,a mapping,true",
        "tables.orders.columns[1].name",
    ),
    (
        ("tables", "orders", "columns", 1, "type"),
        "a number,empty text,a list,a mapping,true",
        "tables.orders.columns[1].type",
    ),
    (
        ("tables", "orders", "columns", 1, "unique"),
        "null,a number,text,empty text,a list,a mapping",
        "tables.orders.columns[1].unique",
    ),
    (
        ("tables", "orders", "columns", 1, "primary_key"),
        "null,a number,text,a list",
        "tables.orders.columns[1].primary_key",
    ),
    (
        ("tables", "orders", "columns", 2, "distinct_values"),
        "a number,text,empty text,a mapping,true",
        "tables.orders.columns[2].distinct_values",
    ),
    (
        ("tables", "items", "columns", "id"),
        "a number,empty text,a list,true",
        "tables.items.columns.id",
    ),
    (
        ("tables", "items", "columns", "sku", "type"),
        "a number,empty text,a list,true",
        "tables.items.columns.sku.type",
    ),
    (
        ("relationships",),
        "null,a number,text,empty text,a mapping,true",
        "relationships",
    ),
    (
        ("relationships", 0),
        "null,a number,text,empty text,a list,true",
        "relationships[0]",
    ),
    *[
        (
            ("relationships", 0, end),
            "null,a number,empty text,a list,a mapping,true",
            f"relationships[0].{end}",
        )
        for end in ("from_table", "from_column", "to_table", "to_column")
    ],
    (
        ("relationships", 0, "alias"),
        "a number,empty text,a list,a mapping,true",
        "relationships[0].alias",
    ),
    (
        ("relationships", 0, "source"),
        "null,a number,text,empty text,a list,a mapping,true",
        "relationships[0].source",
    ),
    *[
        (
            ("relationships", 1, end),
            "null,a number,text,empty text,a list,a mapping,true",
            f"relationships[1].{end}",
        )
        for end in ("from", "to")
    ],
]


def _with(path: tuple[t.Any, ...], value: t.Any) -> t.Any:
    if not path:
        return value
    data = copy.deepcopy(GOOD)
    spot: t.Any = data
    for key in path[:-1]:
        spot = spot[key]
    spot[path[-1]] = value
    return data


def _without(path: tuple[t.Any, ...]) -> t.Any:
    data = copy.deepcopy(GOOD)
    spot: t.Any = data
    for key in path[:-1]:
        spot = spot[key]
    del spot[path[-1]]
    return data


# name -> (the description, the path its message names)
MALFORMED: dict[str, tuple[t.Any, str]] = {
    f"{names}: {kind}": (_with(path, VALUES[kind]), names)
    for path, kinds, names in _SPOTS
    for kind in kinds.split(",")
}
MALFORMED.update(
    {
        "a column without a name": (
            _without(("tables", "orders", "columns", 1, "name")),
            "tables.orders.columns[1].name",
        ),
        "a relationship without from_table": (
            _without(("relationships", 0, "from_table")),
            "relationships[0].from_table",
        ),
        "a relationship without to": (
            _without(("relationships", 1, "to")),
            "relationships[1].to",
        ),
        "a relationship end without a column": (
            _with(("relationships", 1, "from"), "orders."),
            "relationships[1].from",
        ),
    }
)
