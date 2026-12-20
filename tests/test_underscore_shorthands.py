"""The underscore shorthands (`_`, `_name`): which table each one reads, by where it is written."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def same_sql(actual: str, expected: str, dialect: str = "duckdb") -> bool:
    return sqlglot.parse_one(actual, dialect=dialect) == sqlglot.parse_one(
        expected, dialect=dialect
    )


@pytest.fixture
def db() -> t.Iterator[t.Any]:
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    con.execute(
        """
        create table users(id int, name text, region text, signup_date date);
        create table orders(
            id int, user_id int, amount int, status text, created_at timestamp
        );
        insert into users values
            (1, 'a', 'east', '2024-01-05'), (2, 'b', 'west', '2024-03-10'),
            (3, 'c', 'north', '2024-03-11');
        insert into orders values
            (1, 1, 10, 'paid', '2024-01-10'), (2, 1, 20, 'paid', '2024-03-02'),
            (3, 2, 5, 'open', '2024-03-20'), (4, 2, 7, 'paid', '2024-05-01');
        """
    )
    yield con
    con.close()


def rows(db: t.Any, query: str, **settings: t.Any) -> list[tuple[t.Any, ...]]:
    result: list[tuple[t.Any, ...]] = db.execute(
        compile_one(query, **settings)
    ).fetchall()
    return sorted(result, key=repr)


SHORTHAND_SCHEMA: dict[str, t.Any] = {
    "tables": {
        "orders": {
            "columns": [
                "id",
                "user_id",
                "amount",
                "status",
                "created_at",
                "total_items",
            ]
        },
        "users": {"columns": ["id", "name", "region", "signup_date"]},
    }
}


class TestUnderscoreShorthandScope:
    """P22: with a schema, a shorthand is decided per SELECT against that
    SELECT's own sources; a join, a CTE or a second stage anywhere in the
    statement used to turn every shorthand into a plain column."""

    def shorthand(self, query: str) -> str:
        return compile_one(query, schema=SHORTHAND_SCHEMA)

    def test_join(self) -> None:
        sql = self.shorthand(
            "from orders & users on orders.user_id = users.id "
            "group by region (sum_amount)"
        )
        assert same_sql(
            sql,
            "SELECT region, SUM(amount) AS sum_amount FROM orders "
            "INNER JOIN users ON orders.user_id = users.id GROUP BY region",
        )

    def test_spoken_shorthand_over_a_joined_table(self) -> None:
        sql = self.shorthand(
            "from orders & users on orders.user_id = users.id "
            "select days_since_signup_date as age"
        )
        assert "DATE_SUB('DAY', signup_date, CURRENT_TIMESTAMP)" in sql
        assert "days_since_signup_date" not in sql

    def test_first_stage_of_a_pipeline(self) -> None:
        sql = self.shorthand(
            "from orders group by status (sum_amount) where sum_amount > 10"
        )
        assert same_sql(
            sql,
            "WITH __tmp1 AS (SELECT status, SUM(amount) AS sum_amount FROM orders "
            "GROUP BY status) SELECT * FROM __tmp1 WHERE sum_amount > 10",
        )

    def test_second_stage_reads_the_columns_the_first_projects(self) -> None:
        sql = self.shorthand(
            "from orders where amount > 1 select status, amount select sum_amount"
        )
        assert same_sql(
            sql,
            "WITH __tmp1 AS (SELECT status, amount FROM orders WHERE amount > 1) "
            "SELECT SUM(amount) AS sum_amount FROM __tmp1",
        )

    def test_cte_source(self) -> None:
        sql = self.shorthand(
            "with big as (from orders where amount > 5) from big select sum_amount"
        )
        assert same_sql(
            sql,
            "WITH big AS (SELECT * FROM orders WHERE amount > 5) "
            "SELECT SUM(amount) AS sum_amount FROM big",
        )

    def test_executes_over_a_join(self, db: t.Any) -> None:
        query = (
            "from orders & users on orders.user_id = users.id "
            "group by region (sum_amount)"
        )
        schema = {
            "tables": {
                "orders": {"columns": ["id", "user_id", "amount", "status"]},
                "users": {"columns": ["id", "name", "region"]},
            }
        }
        assert rows(db, query, schema=schema) == [("east", 30), ("west", 12)]

    @pytest.mark.parametrize(
        "query",
        [
            # A real column of a joined query's table.
            "from orders & users on orders.user_id = users.id select total_items",
            # The previous stage's output, whatever it is called.
            "from orders group by status (sum(amount) as sum_amount) select sum_amount",
            # A source the schema does not describe may have the column.
            "from orders & elsewhere on orders.id = elsewhere.id select sum_amount",
        ],
    )
    def test_stays_a_column(self, query: str) -> None:
        tree = sqlglot.parse_one(self.shorthand(query), dialect="duckdb")
        assert isinstance(tree, exp.Select)
        assert all(isinstance(e, exp.Column) for e in tree.expressions), tree.sql()

    def test_a_base_no_source_has_is_an_unknown_column(self) -> None:
        with pytest.raises(ASQLError, match="ERR-UNKNOWN-COLUMN"):
            self.shorthand(
                "from orders & users on orders.user_id = users.id select sum_nothing"
            )
