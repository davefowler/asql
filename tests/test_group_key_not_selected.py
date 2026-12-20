"""`group by k select ...` without `k`: the SQL is what was written, and the
caller is told that the rows no longer say which group each is.

    from users group by country select count(*) as n

returns one count per country and no country. The block form keeps the keys
(`group by country (count(*) as n)`), which is the usual meaning.
"""

from __future__ import annotations

import pytest

import asql

WARNING = "WARN-GROUP-KEY-NOT-SELECTED"


def _codes(query: str, **options: object) -> list[str]:
    result = asql.compile(query, **options)  # type: ignore[arg-type]
    return [each.code for each in result.diagnostics]


def test_a_key_the_select_leaves_out_is_warned_about() -> None:
    result = asql.compile("from users group by country select count(*) as n")
    # The query is the one written.
    assert result.sql == ["SELECT COUNT(*) AS n FROM users GROUP BY country"]
    (warning,) = result.warnings
    assert warning.code == WARNING
    assert "`country`" in warning.message
    assert warning.fix.startswith("Add `country` to the `select`, or ")
    assert "`group by country (count(*) as n)`" in warning.fix
    assert warning.span is not None
    assert (warning.span.line, warning.span.column) == (1, 21)


@pytest.mark.parametrize(
    ("query", "keys"),
    [
        ("from users group by country, city select country, count(*) as n", "`city`"),
        (
            "from users group by country, city select count(*) as n",
            "`country`, `city`",
        ),
        ("from o group by month(created_at) select sum(total) as t", "`month("),
        ("from o group by month(created_at) as m select sum(total) as t", "`m`"),
        ("from o group by u.country select count(*) as n", "`u.country`"),
        # Another column of that name is not the key.
        ("from o group by upper(country) select lower(country), # as n", "`upper("),
        # Each stage is looked at.
        (
            "from users group by country select count(*) as n "
            "group by n (count(*) as countries)",
            "`country`",
        ),
    ],
)
def test_the_keys_left_out_are_named(query: str, keys: str) -> None:
    (warning,) = asql.compile(query).warnings
    assert warning.code == WARNING
    assert f"{keys}" in warning.message.lower()


@pytest.mark.parametrize(
    "query",
    [
        # The block form: the keys are columns already.
        "from users group by country (count(*) as n)",
        "from users group by country, city (count(*) as n)",
        # Selected.
        "from users group by country select country, count(*) as n",
        "from users group by country select count(*) as n, country",
        "from users group by country, city select city, country, count(*) as n",
        # ... under another name.
        "from users group by country select country as c, count(*) as n",
        # ... with or without its table.
        "from users group by users.country select country, count(*) as n",
        "from users group by country select users.country, count(*) as n",
        # ... inside an expression.
        "from users group by country select upper(country) as c, count(*) as n",
        "from users group by first, last select first || ' ' || last as name, # as n",
        # ... as the expression it is, or by the name it was given.
        "from o group by month(created_at) select month(created_at), sum(total) as t",
        "from o group by month(created_at) as m select m, sum(total) as t",
        "from o group by month(created_at) as m select month(created_at), # as n",
        "from o group by spine(month(created_at)) select month(created_at), # as n",
        # Every column.
        "from users group by country select *",
        # No select: the keys are the columns.
        "from users group by country",
        "from users group by country, city",
        # A constant or a position is no column to miss.
        "from users group by 1 select count(*) as n",
        # A select with no grouping before it, or after a block.
        "from users select count(*) as n",
        "from users group by country (count(*) as n) select n",
        # SQL, which is not a pipeline.
        "select count(*) as n from users group by country",
    ],
)
def test_no_warning(query: str) -> None:
    assert _codes(query) == []


def test_it_is_silenced_by_its_code() -> None:
    query = "from users group by country select count(*) as n"
    assert _codes(query, ignore_diagnostics=WARNING) == []
    assert _codes(f"set ignore_diagnostics = '{WARNING}'; {query}") == []


def test_every_target_is_warned_the_same() -> None:
    query = "from users group by country select count(*) as n"
    for target in ("duckdb", "postgres", "bigquery", "snowflake", "tsql"):
        assert _codes(query, write=target) == [WARNING], target
