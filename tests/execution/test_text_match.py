"""`contains`, `starts with` and `ends with` match the text as written,
with the case as written, on every database; the `i` forms ignore case."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot

import asql
from asql.schema import Schema

from .engines import Tables, engines, normalized, run_sql, same_rows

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
    "ab ",
    " ab",
    "b ",
    " ",
    "ice ",
    " Ice",
    "",
    None,
]
PARTS = (
    "_",
    "%",
    "ice",
    "A",
    "\\",
    "!",
    "[",
    "*",
    "b ",
    " a",
    " ",
    "ice ",
    "Ice",
    "",
    None,
)
TABLES: Tables = {
    "users": (
        {"id": "INT", "name": "VARCHAR", "part": "VARCHAR"},
        [(i, name, part) for i, name in enumerate(NAMES) for part in PARTS],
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
    " ",
    "b ",
    " a",
    "ice ",
    "!!",
    "!%",
    "[a",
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
            for part in PARTS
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


@pytest.mark.parametrize("op", OPERATORS)
def test_a_literal_and_a_column_of_the_same_text_agree(op: str) -> None:
    """Every (text, value) pair, the value once as a literal and once as a
    column: the two forms are different SQL and one answer."""
    for part in PARTS:
        if part is None:
            continue
        literal = same_rows(
            TABLES, f"from users where part = 'ice' and name {op} '{part}' select id"
        )
        column = same_rows(
            TABLES,
            f"from users where part = '{part}' and name {op} part select id",
        )
        assert literal == column, part


@pytest.mark.parametrize("op", OPERATORS)
@pytest.mark.parametrize("target", ["oracle", "tsql"])
def test_the_escaped_like_of_a_column_finds_the_same_rows(op: str, target: str) -> None:
    """SQL Server and Oracle match a column with LIKE and REPLACE. Neither
    runs here, so the construction does: the one target-specific piece is
    SQL Server's `+`, written `||`."""
    sql = asql.transpile(
        f"from users where name {op} part select id, part", write=target
    )[0]
    assert "REPLACE(" in sql
    assert " ESCAPE '!'" in sql
    sql = sql.replace(" + ", " || ")
    expected = normalized(
        (i, part)
        for i, name in enumerate(NAMES)
        for part in PARTS
        if _python(op, name, part)
    )
    for engine in engines():
        if engine != "sqlite":  # its LIKE ignores case
            assert normalized(run_sql(engine, TABLES, sql)[1]) == expected, engine


# -- a match under another operator --------------------------------------------

# Each spelling with operands, and the DuckDB function sqlglot reads as the
# same node (the `i` forms: the function of both sides lowered).
INFIX = {
    "contains": ("name contains part", "contains(name, part)"),
    "icontains": ("name icontains part", "contains(lower(name), lower(part))"),
    "starts with": ("name starts with part", "starts_with(name, part)"),
    "istarts with": (
        "name istarts with part",
        "starts_with(lower(name), lower(part))",
    ),
    "ends with": ("name ends with part", "ends_with(name, part)"),
    "iends with": ("name iends with part", "ends_with(lower(name), lower(part))"),
    "matches": ("name matches 'ic'", "regexp_matches(name, 'ic')"),
}
# What can stand over a match: (in ASQL, in SQL, the same in Python).
Truth = bool | None
PARENTS: dict[str, tuple[str, str, t.Callable[[Truth], t.Any]]] = {
    "is null": ("({m}) is null", "{m} IS NULL", lambda m: m is None),
    "??": ("({m}) ?? false", "COALESCE({m}, false)", bool),
    "in": ("({m}) in (true)", "{m} IN (true)", lambda m: m),
    "between": (
        "({m}) between false and true",
        "{m} BETWEEN false AND true",
        lambda m: None if m is None else True,
    ),
    "comparison": ("({m}) = false", "{m} = false", lambda m: m if m is None else not m),
    "arithmetic": (
        "({m})::INT + 1",
        "CAST({m} AS INT) + 1",
        lambda m: m if m is None else int(m) + 1,
    ),
    "function argument": (
        "nullif({m}, false)",
        "NULLIF({m}, false)",
        lambda m: m or None,
    ),
    "not": ("not {m}", "NOT {m}", lambda m: m if m is None else not m),
}
GRID = [(spelling, parent) for spelling in INFIX for parent in PARENTS]


def _duckdb(sql: str) -> list[tuple[t.Any, ...]]:
    return normalized(run_sql("duckdb", TABLES, sql)[1])


@pytest.mark.parametrize(("spelling", "parent"), GRID)
def test_a_match_under_another_operator_is_printed_as_it_was_read(
    spelling: str, parent: str
) -> None:
    """ASQL → ASQL → SQL: the printed text has the parentheses the query
    had, so the match is still what the operator over it applies to."""
    written, _, expected = PARENTS[parent]
    match = INFIX[spelling][0]
    alone = _duckdb(
        asql.transpile(f"from users select id, part, {match} as v", write="duckdb")[0]
    )
    query = f"from users select id, part, {written.format(m=match)} as v"
    rows = _duckdb(asql.transpile(query, write="duckdb")[0])
    assert rows == normalized((i, part, expected(_truth(m))) for i, part, m in alone)
    printed = sqlglot.parse_one(query, read="asql").sql(dialect="asql")
    assert spelling in printed
    assert _duckdb(asql.transpile(printed, write="duckdb")[0]) == rows


@pytest.mark.parametrize(("spelling", "parent"), GRID)
def test_sql_under_another_operator_is_written_as_asql_that_means_it(
    spelling: str, parent: str
) -> None:
    """SQL → ASQL → SQL: a function read from SQL is printed as a call,
    which needs no parentheses under any operator."""
    function = INFIX[spelling][1]
    sql = f"SELECT id, part, {PARENTS[parent][1].format(m=function)} AS v FROM users"
    written = asql.transpile(sql, read="duckdb", write="asql")[0]
    assert _duckdb(asql.transpile(written, write="duckdb")[0]) == _duckdb(sql)


def _truth(value: t.Any) -> Truth:
    return None if value is None else bool(value)


# -- an operand that is not text -----------------------------------------------

CODES: Tables = {
    "places": (
        {"id": "INT", "zip": "VARCHAR", "n": "INT"},
        [
            (1, "94110", 94),
            (2, "10001", 1),
            (3, "30301", 94),
            (4, None, 3),
            (5, "5", None),
            (6, "x", 16),
        ],
    )
}
CODES_SCHEMA = Schema.from_dict(
    {
        "tables": {
            "places": {
                "columns": [
                    {"name": "id", "type": "INT"},
                    {"name": "zip", "type": "VARCHAR"},
                    {"name": "n", "type": "INT"},
                ]
            }
        }
    }
)


@pytest.mark.parametrize(
    ("match", "ids"),
    [
        ("zip contains n", [1, 2]),
        ("zip starts with n", [1, 2]),
        ("zip iends with n", [2]),
        ("n contains '4'", [1, 3]),
        ("n ends with id", [6]),
    ],
)
def test_a_typed_operand_that_is_not_text_is_matched_as_its_text(
    match: str, ids: list[int]
) -> None:
    rows = same_rows(CODES, f"from places where {match} select id", schema=CODES_SCHEMA)
    assert rows == [(i,) for i in ids]


def test_a_number_written_out_is_matched_as_its_text() -> None:
    # No schema: the literal says what it is.
    assert same_rows(CODES, "from places where zip contains 94 select id") == [(1,)]
