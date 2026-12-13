"""`explode` per target: what the alias names in the SQL each warehouse is given."""

from __future__ import annotations

import typing as t

import duckdb
import pytest

import asql


@pytest.fixture(scope="module")
def con() -> t.Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    connection.execute(
        """
        CREATE TABLE t AS SELECT * FROM (VALUES
            (1, 10, 'x'), (1, 20, 'y'), (1, NULL, 'z'),
            (2, 5, 'x'), (2, 5, 'y'), (3, NULL, 'x'), (NULL, 7, 'y')
        ) AS v(a, b, c)
        """
    )
    connection.execute(
        "CREATE TABLE u AS SELECT * FROM (VALUES (1, 'one'), (2, 'two'), (4, 'four')) AS v(a, d)"
    )
    connection.execute(
        "CREATE TABLE s AS SELECT * FROM (VALUES ('1'), ('x'), (NULL)) AS v(txt)"
    )
    yield connection
    connection.close()


class TestBigQueryExplode:
    def test_alias_is_kept(self) -> None:
        sql = asql.transpile(
            "from posts\nexplode tags as tag\nselect id, tag", write="bigquery"
        )[0]
        assert sql == "SELECT id, tag FROM posts CROSS JOIN UNNEST(tags) AS tag"

    def test_written_unnest_alias_is_kept(self) -> None:
        sql = asql.transpile(
            "from posts\ncross join unnest(tags) as tag\nselect id, tag",
            write="bigquery",
        )[0]
        assert sql == "SELECT id, tag FROM posts CROSS JOIN UNNEST(tags) AS tag"

    def test_other_targets_name_the_column_too(self) -> None:
        sql = asql.transpile("from posts\nexplode tags as tag", write="postgres")[0]
        assert sql == "SELECT * FROM posts CROSS JOIN UNNEST(tags) AS tag(tag)"


def test_explode_alias_names_the_element_on_duckdb() -> None:
    """`UNNEST(tags) AS tag` names a table on DuckDB, and selecting `tag`
    returned a struct (`{'unnest': 'a'}`); the alias carries a column list."""
    import duckdb

    con = duckdb.connect()
    con.sql("create table posts as select 1 as id, ['a', 'b'] as tags")
    sql = asql.transpile("from posts\nexplode tags as tag\nselect id, tag")[0]
    assert sorted(con.sql(sql).fetchall()) == [(1, "a"), (1, "b")]


def test_explode_alias_names_the_element_on_snowflake() -> None:
    sql = asql.transpile(
        "from posts\nexplode tags as tag\nselect id, tag", write="snowflake"
    )[0]
    assert "AS tag(seq, key, path, index, tag, this)" in sql
