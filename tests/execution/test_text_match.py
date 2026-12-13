"""`contains`, `starts with` and `ends with` match the text as written,
with the case as written, on every database; the `i` forms ignore case."""

from __future__ import annotations

import pytest

import asql

from .engines import Tables, normalized, same_rows

NAMES = [
    "alice",
    "a_ice",
    "a%ice",
    "Alice",
    "ALICE",
    "under_score",
    "50% off",
    "back\\slash",
    "bang!",
    "br[a]cket",
    "a*b?c",
    "",
    None,
]
TABLES: Tables = {
    "users": (
        {"id": "INT", "name": "VARCHAR", "part": "VARCHAR"},
        [
            (i, name, part)
            for i, name in enumerate(NAMES)
            for part in ("_", "%", "ice", "A", "\\", "!", "[", "*", "", None)
        ],
    )
}


def _python(op: str, text: str | None, value: str | None) -> bool | None:
    if text is None or value is None:
        return None
    if op.startswith("i"):
        op, text, value = op[1:], text.lower(), value.lower()
    return {
        "contains": value in text,
        "starts with": text.startswith(value),
        "ends with": text.endswith(value),
    }[op]


OPERATORS = [
    "contains",
    "starts with",
    "ends with",
    "icontains",
    "istarts with",
    "iends with",
]
VALUES = [
    "_",
    "%",
    "a_",
    "ice",
    "A",
    "ALICE",
    "\\",
    "!",
    "[a]",
    "[",
    "*",
    "?",
    "%%",
    "e",
    "",
]


@pytest.mark.parametrize("op", OPERATORS)
@pytest.mark.parametrize("value", VALUES)
def test_a_literal_is_matched_as_text(op: str, value: str) -> None:
    query = f"from users where part = 'ice' and name {op} '{value}' select id"
    expected = normalized(
        (i,) for i, name in enumerate(NAMES) if _python(op, name, value)
    )
    assert same_rows(TABLES, query) == expected


@pytest.mark.parametrize("op", OPERATORS)
def test_a_column_is_matched_as_text(op: str) -> None:
    query = f"from users where name {op} part select id, part"
    expected = normalized(
        (
            (i, part)
            for i, name in enumerate(NAMES)
            for part in ("_", "%", "ice", "A", "\\", "!", "[", "*", "")
            if _python(op, name, part)
        )
    )
    assert same_rows(TABLES, query) == expected


@pytest.mark.parametrize("op", OPERATORS)
def test_not_is_the_other_rows_that_have_a_value(op: str) -> None:
    query = f"from users where part = 'ice' and not name {op} 'a_' select id"
    expected = normalized(
        (i,) for i, name in enumerate(NAMES) if _python(op, name, "a_") is False
    )
    assert same_rows(TABLES, query) == expected


def test_the_audit_counts() -> None:
    tables: Tables = {
        "users": (
            {"name": "VARCHAR", "email": "VARCHAR"},
            [
                ("a_b", "x@example.com"),
                ("ab", "Bob@EXAMPLE.com"),
                ("a%", "y@Example.com"),
                ("a_", "50%@example.com"),
            ],
        )
    }
    count = "select count(*) as n"
    assert same_rows(tables, f"from users where name contains '_' {count}") == [(2,)]
    assert same_rows(tables, f"from users where name starts with 'a_' {count}") == [
        (2,)
    ]
    assert same_rows(tables, f"from users where email contains '%' {count}") == [(1,)]
    assert same_rows(
        tables, f"from users where email contains '@example.com' {count}"
    ) == [(2,)]
    assert same_rows(
        tables, f"from users where email icontains '@example.com' {count}"
    ) == [(4,)]


def test_a_plain_literal_is_a_plain_like() -> None:
    sql = asql.transpile("from users where name contains 'ice'", write="postgres")[0]
    assert sql == "SELECT * FROM users WHERE name LIKE '%ice%'"
