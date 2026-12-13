"""`fill_forward` / `fill_backward` on targets without IGNORE NULLS.

PostgreSQL, MySQL and SQLite lack it. The functions are refused there
(`ERR-TARGET-NO-FILL`): the message names every fill, and the fix describes
the two steps to write instead, in words. The two examples of those steps
in the functions reference are run here against DuckDB's own fill.
"""

from __future__ import annotations

import re
import typing as t
from pathlib import Path

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLDialectError

NO_IGNORE_NULLS = ["postgres", "mysql", "sqlite"]
REFERENCE = Path(__file__).parents[2] / "docs" / "reference" / "functions.md"

# The symbols are interleaved in the ordering and two rows have no date, so
# a count that forgets the partition, or where the NULLs go, gives other rows.
ROWS = [
    ("a", 1, None),
    ("b", 1, 3),
    ("a", 2, 5),
    ("c", 1, None),
    ("b", 2, None),
    ("a", 3, None),
    ("a", None, None),
    ("b", 3, None),
    ("a", 4, 7),
    ("b", None, 6),
    ("b", 4, 1),
    ("a", 5, None),
]


def _refusal(query: str, target: str) -> t.Any:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-NO-FILL", str(refused.value)
    return diagnostic


FILLS = {
    "one fill": (
        "from prices order by day select day, fill_forward(price) as p",
        "fill_forward(price)",
    ),
    "two fills in one stage": (
        "from prices select fill_backward(price) over (order by day) as a, "
        "fill_forward(qty) over (partition by sym order by day) as b",
        "fill_backward(price) and fill_forward(qty)",
    ),
    # Named in the order they are written, not the order of the SQL.
    "fills in two stages": (
        "from prices where price > 0 order by day select day, "
        "fill_forward(price) as p limit 3 "
        "select day, fill_backward(p) over (order by day) as q",
        "fill_forward(price) and fill_backward(p)",
    ),
    "after a group by": (
        "from prices group by day (sum(price) as total) "
        "select day, fill_forward(total) over (order by day) as f",
        "fill_forward(total)",
    ),
    "a quoted column": (
        "from prices select fill_forward(`My Price`) over (order by day) as f",
        "fill_forward(`My Price`)",
    ),
    "with nulls last": (
        "from prices select fill_backward(price) over (order by day nulls last) as f",
        "fill_backward(price)",
    ),
}


@pytest.mark.parametrize("target", NO_IGNORE_NULLS)
@pytest.mark.parametrize("case", FILLS)
def test_the_refusal_names_every_fill_as_written(case: str, target: str) -> None:
    query, written = FILLS[case]
    if target == "mysql" and "nulls last" in query:
        pytest.skip("MySQL has no NULLS LAST either: two refusals, the general code")
    diagnostic = _refusal(query, target)
    assert diagnostic.message.endswith(f"needed by {written}")


def test_the_fix_holds_nothing_of_the_query() -> None:
    """The fix is the technique in words, the same for every query: no
    expression of the user's, no name of a stage."""
    fixes = {_refusal(query, "postgres").fix for query, _ in FILLS.values()}
    assert len(fixes) == 1
    (fix,) = fixes
    assert "reference/functions.html#gap-filling-functions" in fix
    assert "price" not in fix and "__tmp" not in fix


def test_another_window_refused_beside_a_fill_is_named_too() -> None:
    diagnostic = _refusal(
        "from prices select fill_forward(price) over (order by day) as f, "
        "last_value(qty ignore nulls) over (order by day rows between "
        "unbounded preceding and unbounded following) as a",
        "postgres",
    )
    assert "needed by fill_forward(price). Refused with it, and no fill: " in (
        diagnostic.message
    )
    assert "LAST_VALUE(qty) IGNORE NULLS" in diagnostic.message


@pytest.mark.parametrize(
    "window",
    [
        "last_value(price ignore nulls) over (order by day rows between "
        "unbounded preceding and unbounded following)",
        "first_value(price ignore nulls) over (order by day)",
    ],
)
def test_an_ignore_nulls_that_is_no_fill_keeps_the_general_refusal(window: str) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(f"from prices select {window} as p", write="postgres")
    assert refused.value.code == "ERR-TARGET-UNSUPPORTED"


# --- the two steps the reference shows -----------------------------------------


def _documented() -> list[tuple[str, str]]:
    """(the fill, the two steps) for each example of the reference: a line
    that ends with the fill in backticks and a colon, then an `asql` block."""
    found = re.findall(
        r"`(fill_\w+\([^`]+\) over \([^`]+\))`:\n\n```asql\n(.*?)```",
        REFERENCE.read_text(),
        flags=re.DOTALL,
    )
    assert len(found) == 2, found
    return [(fill, steps) for fill, steps in found]


@pytest.fixture(scope="module")
def daily() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE daily_prices (symbol VARCHAR, date INTEGER, price INTEGER)"
    )
    con.executemany("INSERT INTO daily_prices VALUES (?, ?, ?)", ROWS)
    return con


@pytest.mark.parametrize(("fill", "steps"), _documented())
def test_the_documented_steps_return_what_the_fill_returns(
    daily: duckdb.DuckDBPyConnection, fill: str, steps: str
) -> None:
    """Compared by the rows a fill is defined on: where the ordering is
    total. Two rows of one symbol never share a date here."""
    native = f"from daily_prices select symbol, date, {fill} as price"
    if "symbol" not in steps:
        native = native.replace("symbol, date", "date")
        daily = daily.cursor()
        daily.execute("CREATE TEMP TABLE one AS FROM daily_prices WHERE symbol = 'a'")
        native, steps = (q.replace("daily_prices", "one") for q in (native, steps))

    def rows(query: str) -> list[tuple[str, ...]]:
        (sql,) = asql.transpile(query, write="duckdb")
        return sorted(tuple(map(str, row)) for row in daily.execute(sql).fetchall())

    expected = rows(native)
    assert any(row[-1] == "None" for row in expected)  # a gap nothing fills
    assert any(row[-1] != "None" for row in expected)
    assert rows(steps) == expected


@pytest.mark.parametrize("target", NO_IGNORE_NULLS)
@pytest.mark.parametrize(("fill", "steps"), _documented())
def test_the_documented_steps_compile_where_the_fill_is_refused(
    fill: str, steps: str, target: str
) -> None:
    with pytest.raises(ASQLDialectError):
        asql.transpile(f"from daily_prices select {fill} as price", write=target)
    (sql,) = asql.transpile(steps, write=target)
    sqlglot.parse_one(sql, read=target)


def test_the_data_tells_a_count_that_forgets_the_nulls_ordering(
    daily: duckdb.DuckDBPyConnection,
) -> None:
    """The documented steps with `nulls first` left out of the count are
    other rows than the fill's: the comparison above would see it."""
    (_, steps) = _documented()[1]
    assert " nulls first" in steps

    def rows(query: str) -> list[tuple[t.Any, ...]]:
        (sql,) = asql.transpile(query, write="duckdb")
        return sorted(map(str, daily.execute(sql).fetchall()))  # type: ignore[arg-type]

    assert rows(steps) != rows(steps.replace(" nulls first", " nulls last"))
