"""`a[0]`: an integer subscript counts from zero on every target.

sqlglot moves a subscript between array bases only when it knows the operand
is an array (30.41; before, any integer literal moved). ASQL's own subscripts
say that they are positions, so a column of a type nobody declared is indexed
like `[10, 20, 30][0]` is.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql

ROWS = "(SELECT [10, 20, 30] AS a) AS t"


def _index(sql: str, target: str, from_zero: bool = False) -> int:
    """The subscript as `target` writes it, or as a position from zero."""
    (bracket,) = sqlglot.parse_one(sql, read=target).find_all(exp.Bracket)
    (index,) = bracket.expressions
    written = index.to_py()
    assert isinstance(written, int)
    return written - bracket.index_offset if from_zero else written


@pytest.mark.parametrize(
    ("target", "first"),
    [("duckdb", 1), ("postgres", 1), ("trino", 1), ("snowflake", 0), ("spark", 0)],
)
def test_the_first_element_of_a_column_on_each_target(target: str, first: int) -> None:
    sql = asql.transpile("from t select a[0] as x", write=target)[0]
    assert _index(sql, target) == first


def test_bigquery_says_the_position_is_from_zero() -> None:
    sql = asql.transpile("from t select a[0] as x", write="bigquery")[0]
    assert "a[OFFSET(0)]" in sql


@pytest.mark.parametrize(
    ("query", "wanted"),
    [
        ("from t select a[0] as x", 10),
        ("from t select a[2] as x", 30),
        ("from t select [10, 20, 30][1] as x", 20),
        ("from t select a[0] as x |> select x", 10),
    ],
)
def test_the_rows_on_duckdb(query: str, wanted: int) -> None:
    sql = asql.transpile(query, write="duckdb")[0].replace(" t)", f" {ROWS})")
    sql = sql.replace("FROM t", f"FROM {ROWS}")
    assert duckdb.sql(sql).fetchall() == [(wanted,)]


def test_every_level_of_a_nested_subscript() -> None:
    sql = asql.transpile("from t select a[0][1] as x", write="postgres")[0]
    assert "a[1][2]" in sql


def test_a_key_is_not_a_position() -> None:
    for target in ("duckdb", "postgres", "bigquery"):
        assert "a['k']" in asql.transpile("from t select a['k'] as x", write=target)[0]


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
def test_it_reads_back_as_written(write: str) -> None:
    query = "from t select a[0] as x"
    (text,) = asql.transpile(query, write=write)
    assert asql.transpile(text, read=write, write="postgres") == asql.transpile(
        query, write="postgres"
    )
    if write == "asql":
        assert "a[0]" in text


@pytest.mark.parametrize(
    ("read", "written", "printed"),
    [
        ("postgres", "SELECT a[1] FROM t", "a[0]"),
        ("duckdb", "SELECT a[1] FROM t", "a[0]"),
        ("bigquery", "SELECT a[0] FROM t", "a[0]"),
        ("bigquery", "SELECT a[OFFSET(0)] FROM t", "a[0]"),
        ("bigquery", "SELECT a[ORDINAL(1)] FROM t", "a[0]"),
    ],
)
def test_sql_prints_as_the_same_element(read: str, written: str, printed: str) -> None:
    (text,) = asql.transpile(written, read=read, write="asql")
    assert printed in text
    back = asql.transpile(text, write=read)[0]
    assert _index(back, read, from_zero=True) == _index(written, read, from_zero=True)
