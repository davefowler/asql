"""The underscore shorthands (`_`, `_name`): which table each one reads, by where it is written."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

from asql.errors import ASQLCompilationError
from tests.conftest import compile_one, db_rows as rows, same_sql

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
            "from orders where amount > 1 select status, amount "
            "group by status (sum_amount)"
        )
        assert same_sql(
            sql,
            "WITH __tmp1 AS (SELECT status, amount FROM orders WHERE amount > 1) "
            "SELECT status, SUM(amount) AS sum_amount FROM __tmp1 GROUP BY status",
        )

    def test_cte_source(self) -> None:
        sql = self.shorthand(
            "with big as (from orders where amount > 5) "
            "from big group by status (sum_amount)"
        )
        assert same_sql(
            sql,
            "WITH big AS (SELECT * FROM orders WHERE amount > 5) "
            "SELECT status, SUM(amount) AS sum_amount FROM big GROUP BY status",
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


class TestAggregateShorthandNeedsAGroup:
    """`sum_amount` is `sum(amount)` in a grouped stage, where a column that
    is no key cannot stand; in a `select` with no group it is the column of
    that name, with a schema or without. `total_amount` and `min_price` are
    ordinary column names, and a query that reads them was silently turned
    into `SUM(amount)` and `MIN(price)` when no schema was passed."""

    PLAIN = "from users select total_amount, min_price, last_login, first_name"

    def test_plain_select_without_a_schema_reads_columns(self) -> None:
        assert same_sql(
            compile_one(self.PLAIN),
            "SELECT total_amount, min_price, last_login, first_name FROM users",
        )

    def test_plain_select_where_the_schema_lists_the_column(self) -> None:
        schema = {
            "tables": {
                "users": {
                    "columns": [
                        "total_amount",
                        "amount",
                        "min_price",
                        "price",
                        "last_login",
                        "first_name",
                    ]
                }
            }
        }
        assert same_sql(
            compile_one(self.PLAIN, schema=schema),
            "SELECT total_amount, min_price, last_login, first_name FROM users",
        )

    def test_plain_select_where_the_schema_lacks_the_column(self) -> None:
        """The schema says there is no `sum_amount` and that `amount`
        is a column: the name can only be meant as the sum, and outside a
        group that is said, not guessed."""
        with pytest.raises(ASQLCompilationError) as raised:
            compile_one("from orders select sum_amount", schema=SHORTHAND_SCHEMA)
        error = raised.value.diagnostic
        assert error is not None
        assert error.code == "ERR-SHORTHAND-OUTSIDE-GROUP"
        assert "`sum_amount`" in error.message
        assert error.fix is not None
        assert "`sum(amount) as sum_amount`" in error.fix

    @pytest.mark.parametrize(
        ("prefix", "function"),
        [
            ("sum", "SUM"),
            ("total", "SUM"),
            ("avg", "AVG"),
            ("average", "AVG"),
            ("count", "COUNT"),
            ("min", "MIN"),
            ("minimum", "MIN"),
            ("max", "MAX"),
            ("maximum", "MAX"),
        ],
    )
    def test_the_fix_is_the_aggregate_under_the_name_written(
        self, prefix: str, function: str
    ) -> None:
        name = f"{prefix}_amount"
        with pytest.raises(ASQLCompilationError) as raised:
            compile_one(f"from orders select {name}", schema=SHORTHAND_SCHEMA)
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.fix is not None
        fix = diagnostic.fix.split("`")[1]
        assert same_sql(
            compile_one(f"from orders select {fix}", schema=SHORTHAND_SCHEMA),
            f"SELECT {function}(amount) AS {name} FROM orders",
        )

    def test_the_fix_of_an_aliased_shorthand_keeps_its_alias(self) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            compile_one("from orders select total_amount as t", schema=SHORTHAND_SCHEMA)
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None and diagnostic.fix is not None
        assert "`total(amount)` in place" in diagnostic.fix

    @pytest.mark.parametrize("schema", [None, SHORTHAND_SCHEMA])
    @pytest.mark.parametrize(
        "query",
        [
            "from payments group by status, total_amount (count(*) as n)",
            "from payments group by status, total_amount select status, total_amount, count(*) as n",
            "select status, total_amount, count(*) as n from payments group by status, total_amount",
            "select status, total_amount, count(*) as n from payments group by 1, 2",
            "select status, total_amount, count(*) as n from payments group by all",
            # Qualified, behind a table alias, in parentheses, under an alias.
            "select status, total_amount, count(*) as n from payments "
            "group by status, payments.total_amount",
            "select p.status, total_amount, count(*) as n from payments p "
            "group by p.status, p.total_amount",
            "select status, total_amount, count(*) as n from payments "
            "group by status, (total_amount)",
            "from payments group by status, total_amount as ta (count(*) as n)",
            "select status, total_amount as ta, count(*) as n from payments "
            "group by status, ta",
        ],
    )
    def test_a_group_key_is_a_column(
        self, db: t.Any, query: str, schema: dict[str, t.Any] | None
    ) -> None:
        """`payments` has `amount` and `total_amount`; the key is the column."""
        db.execute("CREATE TABLE payments (status TEXT, amount INT, total_amount INT)")
        db.execute(
            "INSERT INTO payments VALUES ('a', 1, 100), ('a', 2, 100), ('b', 3, 300)"
        )
        assert rows(db, query, schema=schema) == [("a", 100, 2), ("b", 300, 1)]

    def test_a_key_in_a_rollup_is_a_column(self) -> None:
        assert same_sql(
            compile_one(
                "select status, total_amount, count(*) as n from payments "
                "group by rollup(status, total_amount)"
            ),
            "SELECT status, total_amount, COUNT(*) AS n FROM payments "
            "GROUP BY ROLLUP (status, total_amount)",
        )

    def test_group_by_all_with_a_schema_that_lacks_the_column(self) -> None:
        """Without a schema the name may be one of the keys; the schema says
        `orders` has no `sum_amount`, so it is the sum."""
        query = "select status, sum_amount from orders group by all"
        assert same_sql(
            compile_one(query), "SELECT status, sum_amount FROM orders GROUP BY ALL"
        )
        assert same_sql(
            compile_one(query, schema=SHORTHAND_SCHEMA),
            "SELECT status, SUM(amount) AS sum_amount FROM orders GROUP BY ALL",
        )

    def test_a_quoted_name_is_a_name(self) -> None:
        assert same_sql(
            compile_one("select status, `sum_amount` from orders group by status"),
            'SELECT status, "sum_amount" FROM orders GROUP BY status',
        )

    @pytest.mark.parametrize(
        "query",
        [
            "from users cross join lateral (from orders where orders.user_id = "
            "users.id select sum_amount) as o select *",
            "from users select id, (from (from orders where orders.user_id = "
            "users.id select sum_amount) select sum_amount limit 1) as t",
        ],
    )
    def test_a_source_of_a_correlated_query_may_read_outside_too(
        self, query: str
    ) -> None:
        schema = {
            "tables": {
                "users": {"columns": ["id", "sum_amount"]},
                "orders": {"columns": ["id", "user_id", "amount"]},
            }
        }
        assert "SUM(" not in compile_one(query, schema=schema)

    def test_a_subquery_may_read_the_column_from_the_query_around_it(self) -> None:
        """`total_items` could be a column of the outer query's table; what
        the subquery reads itself does not decide it."""
        schema = {
            "tables": {
                "users": {"columns": ["id", "sum_amount"]},
                "orders": {"columns": ["id", "user_id", "amount"]},
            }
        }
        sql = compile_one(
            "from users select id, (from orders where orders.user_id = users.id "
            "select sum_amount limit 1) as t",
            schema=schema,
        )
        assert "SUM(" not in sql

    @pytest.mark.parametrize("schema", [None, SHORTHAND_SCHEMA])
    @pytest.mark.parametrize(
        "query",
        [
            "from orders group by status (sum_amount)",
            # SQL-shaped: a select of a grouped stage.
            "from orders group by status select status, sum_amount",
        ],
    )
    def test_in_a_grouped_stage_it_is_the_call(
        self, query: str, schema: dict[str, t.Any] | None
    ) -> None:
        assert same_sql(
            compile_one(query, schema=schema),
            "SELECT status, SUM(amount) AS sum_amount FROM orders GROUP BY status",
        )

    def test_in_a_block_where_the_schema_lists_the_column(self) -> None:
        """`total_items` is a column of `orders`: the column wins, as before."""
        sql = compile_one(
            "from orders group by status (total_items)", schema=SHORTHAND_SCHEMA
        )
        assert same_sql(sql, "SELECT status, total_items FROM orders GROUP BY status")

    @pytest.mark.parametrize("schema", [None, SHORTHAND_SCHEMA])
    def test_the_spaced_and_called_spellings_need_no_group(
        self, schema: dict[str, t.Any] | None
    ) -> None:
        for query in (
            "from orders select sum amount",
            "from orders select sum of amount",
            "from orders select sum(amount)",
        ):
            assert same_sql(
                compile_one(query, schema=schema),
                "SELECT SUM(amount) AS sum_amount FROM orders",
            )

    def test_extend_reads_a_column(self) -> None:
        sql = compile_one("from users extend total_amount * 2 as doubled")
        assert "SUM(" not in sql

    def test_executes_as_the_column(self, db: t.Any) -> None:
        db.execute("CREATE TABLE invoices (id INT, amount INT, total_amount INT)")
        db.execute("INSERT INTO invoices VALUES (1, 10, 100), (2, 20, 200)")
        assert rows(db, "from invoices select id, total_amount") == [
            (1, 100),
            (2, 200),
        ]
