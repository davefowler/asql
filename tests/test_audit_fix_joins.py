"""Regression tests for the join, spine, shorthand and comprehension findings
of the 2026-11-30 audit (P7, P15, P16, P19, P22, P23)."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError, ASQLResolutionError

SCHEMA: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": ["id", "user_id", "product_id", "amount", "created_at"]},
        "users": {"columns": ["id", "name", "country_id", "signup_date"]},
        "products": {"columns": ["id", "title"]},
        "countries": {"columns": ["id", "name"]},
    },
    "relationships": [
        {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
        {"from_table": "orders", "from_column": "product_id", "to_table": "products"},
        {"from_table": "users", "from_column": "country_id", "to_table": "countries"},
    ],
}

COLUMNS_ONLY: dict[str, t.Any] = {"tables": SCHEMA["tables"]}


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def same_sql(actual: str, expected: str, dialect: str = "duckdb") -> bool:
    return sqlglot.parse_one(actual, dialect=dialect) == sqlglot.parse_one(
        expected, dialect=dialect
    )


def join_conditions(sql: str) -> list[str]:
    tree = sqlglot.parse_one(sql, dialect="duckdb")
    return [join.args["on"].sql() for join in tree.find_all(exp.Join)]


class TestJoinChainLeftTable:
    """P15: a join attaches to the table in the chain that has the key."""

    def test_fk_shorthand_uses_the_table_that_has_the_column(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & products on product_id",
            schema=COLUMNS_ONLY,
        )
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "orders.product_id = products.id",
        ]

    def test_fk_shorthand_prefers_the_previous_table_when_it_has_the_key(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & countries on country_id",
            schema=COLUMNS_ONLY,
        )
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "users.country_id = countries.id",
        ]

    def test_fk_shorthand_follows_relationships_to_an_earlier_table(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & products on product_id", schema=SCHEMA
        )
        assert join_conditions(sql)[1] == "orders.product_id = products.id"

    def test_missing_on_follows_relationships_to_an_earlier_table(self) -> None:
        sql = compile_one("from orders & users & products", schema=SCHEMA)
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "orders.product_id = products.id",
        ]

    def test_convention_does_not_pick_a_column_the_schema_lacks(self) -> None:
        """`infer_join_keys` guessed `users.product_id` although the schema
        lists the columns of `users`."""
        sql = compile_one(
            "from orders & users on user_id & products",
            schema=COLUMNS_ONLY,
            infer_join_keys=True,
        )
        assert join_conditions(sql)[1] == "orders.product_id = products.id"

    def test_no_table_in_the_chain_has_the_key(self) -> None:
        with pytest.raises(ASQLResolutionError, match="on warehouse_id"):
            compile_one(
                "from orders & users on user_id & products on warehouse_id",
                schema=COLUMNS_ONLY,
            )

    def test_two_earlier_tables_qualify(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "region_id", "user_id"]},
                "users": {"columns": ["id", "region_id"]},
                "notes": {"columns": ["id", "user_id"]},
                "regions": {"columns": ["id"]},
            },
            "relationships": [
                {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
                {"from_table": "notes", "from_column": "user_id", "to_table": "users"},
                {
                    "from_table": "orders",
                    "from_column": "region_id",
                    "to_table": "regions",
                },
                {
                    "from_table": "users",
                    "from_column": "region_id",
                    "to_table": "regions",
                },
            ],
        }
        with pytest.raises(ASQLResolutionError, match="which table 'regions'"):
            compile_one("from orders & users & notes & regions", schema=schema)


class TestJoinInferenceWithAliases:
    """P16: the schema is consulted by table name, the condition uses aliases."""

    def test_missing_on(self) -> None:
        sql = compile_one("from orders as o & users as u", schema=SCHEMA)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_fk_shorthand(self) -> None:
        sql = compile_one("from orders as o & users as u on user_id", schema=SCHEMA)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_fk_shorthand_from_columns(self) -> None:
        sql = compile_one(
            "from users as u & orders as o on user_id", schema=COLUMNS_ONLY
        )
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_one_side_aliased_in_a_chain(self) -> None:
        sql = compile_one("from orders as o & users & products as p", schema=SCHEMA)
        assert join_conditions(sql) == [
            "o.user_id = users.id",
            "o.product_id = p.id",
        ]

    def test_convention_uses_the_table_name(self) -> None:
        """It guessed `o.u_id` from the alias."""
        sql = compile_one("from orders as o & users as u", infer_join_keys=True)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_self_join_needs_a_condition(self) -> None:
        schema = {
            "tables": {"employees": {"columns": ["id", "manager_id"]}},
            "relationships": [
                {
                    "from_table": "employees",
                    "from_column": "manager_id",
                    "to_table": "employees",
                }
            ],
        }
        with pytest.raises(ASQLResolutionError, match="Cannot infer how to join"):
            compile_one("from employees as e & employees as m", schema=schema)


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


JOINED = "from orders & users on orders.user_id = users.id"


class TestSpineOverJoins:
    """P7: the spine reads its values from the joined source, not only from
    the first table, so a key or a filter on a joined table is in scope."""

    def test_categorical_key_on_a_joined_table(self, db: t.Any) -> None:
        query = f"{JOINED} spine by users.region (sum(orders.amount) as total)"
        assert rows(db, query) == [("east", 30), ("west", 12)]

    def test_aliased_tables(self, db: t.Any) -> None:
        query = (
            "from orders as o & users as u on o.user_id = u.id "
            "spine by u.region (sum(o.amount) as total)"
        )
        assert rows(db, query) == [("east", 30), ("west", 12)]

    def test_filter_on_a_joined_table(self, db: t.Any) -> None:
        query = (
            f"{JOINED} where users.region != 'west' "
            "spine by orders.status (sum(orders.amount) as total)"
        )
        assert rows(db, query) == [("paid", 30)]

    def test_date_key_on_a_joined_table(self, db: t.Any) -> None:
        import datetime

        query = f"{JOINED} spine by month(users.signup_date) (count(*) as n)"
        assert rows(db, query) == sorted(
            [
                (datetime.date(2024, 1, 1), 2),
                (datetime.date(2024, 2, 1), 0),
                (datetime.date(2024, 3, 1), 2),
            ],
            key=repr,
        )

    def test_date_range_respects_a_filter_on_a_joined_table(self, db: t.Any) -> None:
        import datetime

        query = (
            f"{JOINED} where users.region = 'west' "
            "spine by month(orders.created_at) (sum(orders.amount) as total)"
        )
        assert rows(db, query) == sorted(
            [
                (datetime.date(2024, 3, 1), 5),
                (datetime.date(2024, 4, 1), None),
                (datetime.date(2024, 5, 1), 7),
            ],
            key=repr,
        )

    @pytest.mark.parametrize("target", ["postgres", "bigquery", "snowflake"])
    @pytest.mark.parametrize(
        "key", ["users.region", "month(users.signup_date)", "month(orders.created_at)"]
    )
    def test_every_spine_subquery_reads_the_joined_source(
        self, target: str, key: str
    ) -> None:
        sql = compile_one(
            f"{JOINED} where users.region != 'west' "
            f"spine by {key} (sum(orders.amount) as total)",
            write=target,
        )
        tree = sqlglot.parse_one(sql, dialect=target)
        for select in tree.find_all(exp.Select):
            source = select.args.get("from_")
            if source is None or source.this.name != "orders":
                continue
            joined = {join.this.name for join in select.args.get("joins") or []}
            assert "users" in joined, select.sql(dialect=target)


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
        tree = sqlglot.parse_one(sql, dialect="duckdb")
        assert tree.find(exp.DateDiff) is not None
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
            # No source has the base column.
            "from orders & users on orders.user_id = users.id select sum_nothing",
            # A source the schema does not describe may have the column.
            "from orders & elsewhere on orders.id = elsewhere.id select sum_amount",
        ],
    )
    def test_stays_a_column(self, query: str) -> None:
        tree = sqlglot.parse_one(self.shorthand(query), dialect="duckdb")
        assert isinstance(tree, exp.Select)
        assert all(isinstance(e, exp.Column) for e in tree.expressions), tree.sql()


COMPREHENSION = "from data select [x * 2 for x in numbers if x > 0] as doubled"


class TestComprehensionTargets:
    """P19: `ARRAY(SELECT ... FROM UNNEST(arr) AS x)` is not portable. Each
    target gets a spelling it runs, or an error."""

    def test_bigquery_keeps_the_element_name_and_the_order(self) -> None:
        sql = compile_one(COMPREHENSION, write="bigquery")
        assert same_sql(
            sql,
            "SELECT ARRAY(SELECT x * 2 FROM UNNEST(numbers) AS x "
            "WITH OFFSET AS __asql_offset WHERE x > 0 ORDER BY __asql_offset) "
            "AS doubled FROM data",
            dialect="bigquery",
        )
        unnest = sqlglot.parse_one(sql, dialect="bigquery").find(exp.Unnest)
        assert unnest is not None
        assert [column.name for column in unnest.args["alias"].columns] == ["x"]

    def test_postgres_takes_the_array_subquery(self) -> None:
        assert same_sql(
            compile_one(COMPREHENSION, write="postgres"),
            "SELECT ARRAY(SELECT x * 2 FROM UNNEST(numbers) AS x WHERE x > 0) "
            "AS doubled FROM data",
            dialect="postgres",
        )

    @pytest.mark.parametrize(
        "target", ["snowflake", "spark", "databricks", "trino", "presto", "athena"]
    )
    def test_lambda_targets(self, target: str) -> None:
        assert compile_one(COMPREHENSION, write=target) == (
            "SELECT TRANSFORM(FILTER(numbers, x -> x > 0), x -> x * 2) "
            "AS doubled FROM data"
        )

    def test_clickhouse(self) -> None:
        assert compile_one(COMPREHENSION, write="clickhouse") == (
            "SELECT arrayMap(x -> x * 2, arrayFilter(x -> x > 0, numbers)) "
            "AS doubled FROM data"
        )

    def test_lambda_without_filter_or_without_mapping(self) -> None:
        assert compile_one(
            "from data select [lower(x) for x in tags] as a", write="snowflake"
        ) == ("SELECT TRANSFORM(tags, x -> LOWER(x)) AS a FROM data")
        assert compile_one(
            "from data select [x for x in tags if x != 'a'] as a", write="snowflake"
        ) == ("SELECT FILTER(tags, x -> x <> 'a') AS a FROM data")

    def test_nested(self) -> None:
        assert compile_one(
            "from data select [[y + 1 for y in x] for x in grid] as a", write="trino"
        ) == ("SELECT TRANSFORM(grid, x -> TRANSFORM(x, y -> y + 1)) AS a FROM data")

    @pytest.mark.parametrize("target", ["mysql", "sqlite", "redshift", "tsql"])
    def test_targets_without_a_spelling_raise(self, target: str) -> None:
        with pytest.raises(ASQLDialectError, match="list comprehension"):
            compile_one(COMPREHENSION, write=target)

    def test_duckdb_native_form_executes(self, db: t.Any) -> None:
        sql = compile_one(
            "from orders where id = 1 select [x * 2 for x in [1, -2, 3] if x > 0] as d"
        )
        assert db.execute(sql).fetchall() == [([2, 6],)]

    def test_duckdb_lambda_reading_matches_the_native_one(self, db: t.Any) -> None:
        """The lambda spelling, read back by sqlglot and run on DuckDB, gives
        what the native comprehension gives."""
        spark = compile_one(
            "from orders where id = 1 select [x * 2 for x in [1, -2, 3] if x > 0] as d",
            write="spark",
        )
        (as_duckdb,) = sqlglot.transpile(spark, read="spark", write="duckdb")
        assert db.execute(as_duckdb).fetchall() == [([2, 6],)]


TYPED: dict[str, t.Any] = {
    "tables": {"t": {"columns": {"id": "INT64", "c": "TIMESTAMP", "d": "DATE"}}}
}


class TestBigQueryRelativeDateTypes:
    """P23: a relative date is a TIMESTAMP, which BigQuery compares with
    neither a DATE nor a DATETIME; the column's type decides how it is
    written."""

    def bigquery(self, query: str, **settings: t.Any) -> str:
        return compile_one(query, write="bigquery", **settings)

    def test_type_is_read_through_a_star_cte(self) -> None:
        """The column kept its schema type only in the SELECT that reads the
        table; one stage later the DATE was compared with a TIMESTAMP."""
        sql = self.bigquery(
            "with recent as (from t where c >= 7 days ago) "
            "from recent where d >= 2 days ago",
            schema=TYPED,
        )
        assert same_sql(
            sql,
            "WITH recent AS (SELECT * FROM t WHERE c >= CURRENT_TIMESTAMP() - "
            "INTERVAL '7' DAY) SELECT * FROM recent WHERE d >= CURRENT_DATE - "
            "INTERVAL '2' DAY",
            dialect="bigquery",
        )

    def test_type_is_read_through_a_pipeline_stage(self) -> None:
        sql = self.bigquery(
            "from t where id > 1 select * where d >= 2 days ago", schema=TYPED
        )
        assert "d >= CURRENT_DATE - INTERVAL '2' DAY" in sql

    def test_calendar_interval_through_a_star_cte(self) -> None:
        """The sibling pass raised `type is unknown` for a typed column."""
        sql = self.bigquery(
            "with r as (from t where id > 1) from r select d - 1 month as a",
            schema=TYPED,
        )
        assert sql.endswith("SELECT d - INTERVAL '1' MONTH AS a FROM r")
