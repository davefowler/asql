"""`arg_max`, `arg_min`, `first(x order by k)` and `last(x order by k)`,
wherever each can be written, on every target.

In an aggregate block or a SELECT with a GROUP BY a pick is the aggregate;
before `over` it is the window, with that `over`; with neither, `first` and
`last` are the window over every row and `arg_max` / `arg_min` are refused.
Each compiles to SQL the target's dialect reads, or is refused with the
code stated; what compiles for DuckDB and SQLite is run there.
"""

from __future__ import annotations

import sqlite3

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError

SEED = """
create table t (g text, x int, k int);
insert into t values ('a', 1, 10), ('a', 2, 30), ('a', 3, 20), ('b', 4, 5), ('b', 5, 1)
"""

# pick -> (as written, whether it takes the row where k is largest)
PICKS = {
    "arg_max": ("arg_max(x, k)", True),
    "arg_min": ("arg_min(x, k)", False),
    "first": ("first(x order by k)", False),
    "last": ("last(x order by k)", True),
    "first, descending": ("first(x order by -k)", True),
}
# place -> the query, with the pick as `{pick}`
PLACES = {
    "block": "from t group by g ({pick} as v)",
    "grouped select": "SELECT g, {pick} AS v FROM t GROUP BY g",
    "over": "from t select g, {pick} over (partition by g) as v",
    "over a name": "from t select g, {pick} over g as v",
    "bare": "from t select g, {pick} as v",
}
NATIVE = (
    "duckdb",
    "snowflake",
    "bigquery",
    "clickhouse",
    "spark",
    "databricks",
    "trino",
)
ORDERED_ARRAY = ("postgres", "redshift")
NEITHER = ("sqlite", "mysql", "tsql", "fabric")
TARGETS = (*NATIVE, *ORDERED_ARRAY, *NEITHER)

# x on the row of each group where k is largest, and where it is smallest.
LARGEST, SMALLEST = {"a": 2, "b": 4}, {"a": 1, "b": 5}


def _expected(pick: str, place: str, target: str) -> str | None:
    """The code the query is refused with, or None where it compiles."""
    if place in ("block", "grouped select"):
        return "ERR-TARGET-NO-ARG-MAX" if target in NEITHER else None
    if place == "bare" and pick.startswith("arg_"):
        return "ERR-PICK-OUTSIDE-GROUP"
    return None


def _rows(pick: str, place: str) -> list[tuple[str, int]]:
    largest = PICKS[pick][1]
    per_group = LARGEST if largest else SMALLEST
    if place in ("block", "grouped select"):
        return sorted(per_group.items())
    if place == "bare":  # over every row: the one value
        value = 2 if largest else 5
        return [("a", value)] * 3 + [("b", value)] * 2
    return [("a", per_group["a"])] * 3 + [("b", per_group["b"])] * 2


def _run(target: str, sql: str) -> list[tuple[str, int]]:
    connection = sqlite3.connect(":memory:") if target == "sqlite" else duckdb.connect()
    for statement in SEED.split(";"):
        connection.execute(statement)
    return sorted(connection.execute(sql).fetchall())


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("pick", PICKS)
def test_a_pick_compiles_for_the_target_or_is_refused(
    pick: str, place: str, target: str
) -> None:
    query = PLACES[place].format(pick=PICKS[pick][0])
    code = _expected(pick, place, target)
    if code is not None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(query, write=target)
        assert refused.value.code == code, str(refused.value)
        return
    (sql,) = asql.transpile(query, write=target)
    tree = sqlglot.parse_one(sql, read=target)
    # The dialect reads what was written, and writes the same tree again.
    assert sqlglot.parse_one(tree.sql(dialect=target), read=target) == tree
    windows = list(tree.find_all(exp.Window))
    if place in ("block", "grouped select"):
        assert not windows, sql
    else:
        # One window, on a function call: never `<expression> OVER (...)`.
        (window,) = windows
        assert isinstance(window.this, exp.FirstValue), sql
        assert bool(window.args.get("partition_by")) == (place != "bare"), sql
    if target in ("duckdb", "sqlite"):
        assert _run(target, sql) == _rows(pick, place)


def test_a_pick_with_several_keys_in_a_grouped_select_is_refused() -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile("SELECT g, first(x order by k, x) AS v FROM t GROUP BY g")
    assert refused.value.code == "ERR-ORDERED-PICK-KEYS"


def test_a_pick_before_over_in_a_grouped_select_stays_a_window() -> None:
    (sql,) = asql.transpile(
        "SELECT g, arg_max(x, k) over (partition by g) AS v FROM t GROUP BY g, x, k"
    )
    assert _run("duckdb", sql) == _rows("arg_max", "over")


def test_a_pick_in_an_order_by_step_after_group_by_reads_the_grouped_rows() -> None:
    """The step is the grouped SELECT's ORDER BY: `s` is a column of the
    rows it sorts, so the pick is a window over them, not an aggregate over
    the rows that were grouped."""
    (sql,) = asql.transpile(
        "from t group by g (sum(x) as s) order by first(g order by s), g"
    )
    order = sqlglot.parse_one(sql, read="duckdb").args["order"]
    assert order.find(exp.Window) is not None, sql
    assert order.find(exp.ArgMin, exp.ArgMax) is None, sql
    assert _run("duckdb", sql) == [("a", 6), ("b", 9)]


def test_arg_max_in_an_order_by_step_after_group_by_is_refused() -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile("from t group by g (sum(x) as s) order by arg_max(g, s)")
    assert refused.value.code == "ERR-PICK-OUTSIDE-GROUP"


@pytest.mark.parametrize(
    ("query", "written"),
    [
        ("SELECT g, arg_max(x, k) AS v FROM t GROUP BY g", "arg_max(x, k)"),
        ("from t group by g (arg_min(x, k) as v)", "arg_min(x, k)"),
        ("from t group by g (first(x order by k) as v)", "first(x order by k)"),
        ("from t group by g (last(x order by k desc) as v)", "last(x order by k desc)"),
        (
            "SELECT g, first(x order by k desc) AS v FROM t GROUP BY g",
            "first(x order by k desc)",
        ),
    ],
)
def test_a_target_with_no_such_aggregate_names_the_pick_as_written(
    query: str, written: str
) -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile(query, write="sqlite")
    assert refused.value.code == "ERR-TARGET-NO-ARG-MAX"
    assert f"`{written}`" in refused.value.message
