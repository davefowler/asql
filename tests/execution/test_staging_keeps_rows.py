"""Closing a stage does not change the rows, nor their order.

The compiler folds steps into one SELECT while it can and closes a stage
(a CTE) where it cannot. That is its own business: a pipeline returns the
same rows, in the same order, whether or not a step that keeps every row
(`where 1 = 1`) makes it close one, and `prior()` after the stage reads
the rows in that order too. Where the order cannot be kept past the stage
the query is refused (`ERR-ORDER-NOT-KEPT`), and then each query its fix
says to write returns the rows in the order of the pipeline without the
stage.

The grid is every sort key (a column, an expression, a name a `select`
renames, shadows or computes, an expression auto-alias names) with every
shape of `select`, the `order by` written before it and after it.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest

import asql
from asql.errors import ASQLError

# No two rows tie on any key below, and one `x` is NULL.
_SETUP = """
create table t as select * from (values
  (1, 'a', 30, 'delta'), (2, 'b', 10, 'Alpha'), (3, 'a', 22, 'charlie'),
  (4, 'c', NULL, 'Bravo'), (5, 'b', 16, 'echo')
) rows(id, g, x, name);
"""

KEYS = [
    "x",
    "-x",
    "id",
    "abs(x - 15)",
    "x * 2",
    "upper(name)",
    "k",
    "d",
    "-d, id",
    "g, -x",
    "t.x",
]

SELECTS = [
    "select id, x",
    "select id, g, x, name",
    "select *",
    "select id, x as k",
    "select id, -x as x",
    "select id, -x as x, t.x as k",
    "select id, abs(x - 15) as x",
    "select id, abs(x - 15) as d",
    "select id, abs(x - 15)",
    "select id, upper(name)",
    "select id, upper(name) as d",
    "select id as x, x * 2 as d",
    "select g, id",
    "extend abs(x - 15) as d",
    "rename x as k",
    "replace x with -x",
    "except name",
]

STAGE = "where 1 = 1"

# The inputs of the review that found a key matched to a column by its text.
NAMED = [
    "select id, abs(x - 15) as x order by abs(x - 15)",
    "select id as x, x * 2 as d order by x * 2",
    "order by upper(name) select id, upper(name)",
]


def _pipelines() -> list[str]:
    grid = [f"order by {key} {select}" for key in KEYS for select in SELECTS]
    grid += [f"{select} order by {key}" for key in KEYS for select in SELECTS]
    return [*NAMED, *(each for each in grid if each not in NAMED)]


PIPELINES = _pipelines()


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(_SETUP)
    return con


Rows = list[tuple[t.Any, ...]]


def _rows(con: duckdb.DuckDBPyConnection, query: str) -> tuple[list[str], Rows] | None:
    """The columns and rows of `query`; None when it is no query (ASQL or
    the database refuses it)."""
    try:
        relation = con.sql(asql.transpile(query, write="duckdb")[0])
        return list(relation.columns), relation.fetchall()
    except (ASQLError, duckdb.Error):
        return None


def _fixes(query: str) -> list[str]:
    """What the refusal of `query` says to write: every query of its fix."""
    with pytest.raises(ASQLError) as refused:
        asql.transpile(query, write="duckdb")
    assert refused.value.code == "ERR-ORDER-NOT-KEPT", str(refused.value)
    fixed = refused.value.diagnostic.fields["fixed"]
    assert isinstance(fixed, list)
    return fixed


def _in_the_order_of(
    con: duckdb.DuckDBPyConnection, query: str, columns: list[str], rows: Rows
) -> None:
    """`query` returns `rows`, in order: all of it, or (a fix, which adds a
    column to sort by) in the columns the rows had."""
    found = _rows(con, query)
    assert found is not None, f"no query: {query}"
    names, got = found
    at = [names.index(name) for name in columns]
    assert [tuple(row[i] for i in at) for row in got] == rows, query


@pytest.mark.parametrize("pipeline", PIPELINES)
def test_a_stage_keeps_the_rows_and_their_order(
    con: duckdb.DuckDBPyConnection, pipeline: str
) -> None:
    folded = _rows(con, f"from t {pipeline}")
    if folded is None:
        pytest.skip("not a query: the key is no column where it is written")
    columns, rows = folded
    if len(set(columns)) != len(columns):
        pytest.skip("two columns of one name")
    staged = f"from t {pipeline} {STAGE}"
    if _rows(con, staged) is None:
        for fixed in _fixes(staged):
            _in_the_order_of(con, fixed, columns, rows)
    else:
        _in_the_order_of(con, staged, columns, rows)


@pytest.mark.parametrize("pipeline", PIPELINES)
def test_a_window_after_the_stage_reads_that_order(
    con: duckdb.DuckDBPyConnection, pipeline: str
) -> None:
    folded = _rows(con, f"from t {pipeline}")
    if folded is None:
        pytest.skip("not a query: the key is no column where it is written")
    columns, rows = folded
    if len(set(columns)) != len(columns) or "p" in columns:
        pytest.skip("two columns of one name")
    first = columns[0]
    # `prior` is the value of the row before, in the order of the rows.
    expected = [(*row, rows[at - 1][0] if at else None) for at, row in enumerate(rows)]
    windowed = f"from t {pipeline} {STAGE} extend prior({first}) as p"
    if _rows(con, windowed) is None:
        for fixed in _fixes(windowed):
            _in_the_order_of(con, fixed, [*columns, "p"], expected)
    else:
        _in_the_order_of(con, windowed, [*columns, "p"], expected)


def test_the_grid_runs() -> None:
    # Most cells are queries: the skips are keys that are no column there.
    assert len(PIPELINES) == 2 * len(KEYS) * len(SELECTS)
