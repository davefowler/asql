"""A window written after a grouping takes the order of the grouped rows it reads."""

from __future__ import annotations

import pytest
import sqlglot

from .fixtures import transpile


def _tree(sql: str) -> sqlglot.exp.Expr:
    return sqlglot.parse_one(sql, read="duckdb")


# A window after `group by ... order by` ---------------------------------------
GROUPED = "from orders group by month(created_at) as m (sum(amount) as revenue) "


STAGE = (
    "WITH __tmp1 AS (SELECT DATE_TRUNC('MONTH', created_at) AS m, "
    "SUM(amount) AS revenue FROM orders GROUP BY m) "
)


# The window reads the ordering of the stage, by its name there.
RUNNING = (
    "COALESCE(SUM(revenue) OVER (ORDER BY __tmp1.m NULLS FIRST "
    "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0) AS total"
)


def _windows(query: str) -> list[sqlglot.exp.Expr]:
    """The window functions of the compiled query, as trees."""
    compiled = _tree(transpile(query, dialect="duckdb"))
    return list(compiled.find_all(sqlglot.exp.Window))


def _window(sql: str) -> sqlglot.exp.Expr:
    found = _tree(f"SELECT {sql}").find(sqlglot.exp.Window)
    assert found is not None
    return found


FRAME = "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"


def test_window_takes_the_order_of_the_grouped_rows_it_reads() -> None:
    """`group by ... order by k` and then a running total in the next step:
    the ordering is on the stage below the one holding the function."""
    assert _tree(
        transpile(
            GROUPED + "order by m select m, running_sum(revenue) as total",
            dialect="duckdb",
        )
    ) == _tree(STAGE + f"SELECT m, {RUNNING} FROM __tmp1 ORDER BY __tmp1.m NULLS FIRST")
    assert _windows(
        GROUPED + "order by m extend revenue - prior(revenue) as change"
    ) == [_window("LAG(revenue, 1) OVER (ORDER BY __tmp1.m NULLS FIRST)")]
    running = [_window(f"SUM(revenue) OVER (ORDER BY __tmp1.m NULLS FIRST {FRAME})")]
    assert (
        _windows(GROUPED + "order by m extend running_sum(revenue) as total") == running
    )
    # By position, and under an explicit partition.
    assert (
        _windows(GROUPED + "order by 1 extend running_sum(revenue) as total") == running
    )
    assert _windows(
        "from orders group by region, month(created_at) as m (sum(amount) as revenue) "
        "order by m extend running_sum(revenue) over (partition by region) as total"
    ) == [
        _window(
            "SUM(revenue) OVER (PARTITION BY region ORDER BY __tmp1.m NULLS FIRST "
            f"{FRAME})"
        )
    ]


def test_window_order_follows_a_renamed_or_expression_key() -> None:
    # The ordering key is an expression of the stage below: it is read by the
    # name that stage gives it.
    assert _windows(
        GROUPED + "order by -revenue limit 3 extend running_sum(revenue) as total"
    ) == [_window(f"SUM(revenue) OVER (ORDER BY __tmp1.revenue DESC {FRAME})")]
    assert _windows(
        "from orders select id, amount, created_at order by created_at "
        "select id, running_sum(amount) as total"
    ) == [_window(f"SUM(amount) OVER (ORDER BY __tmp1.created_at NULLS FIRST {FRAME})")]


def test_window_order_is_not_guessed_when_its_column_is_gone() -> None:
    from asql.errors import ASQLCompilationError

    # A query in parentheses is a table: its ordering is its own.
    with pytest.raises(ASQLCompilationError, match="ERR-WINDOW-NEEDS-ORDER"):
        transpile(
            "from (from orders order by created_at select id, amount) "
            "select id, running_sum(amount) as total"
        )
    # In one pipeline the rows of the stage have to hold the key.
    with pytest.raises(ASQLCompilationError, match="ERR-ORDER-NOT-KEPT") as raised:
        transpile(
            "from orders order by created_at select id, amount "
            "select id, running_sum(amount) as total"
        )
    assert "created_at" in str(raised.value)
    sql = transpile(
        "from orders order by created_at select id, amount, created_at "
        "select id, running_sum(amount) as total",
        dialect="duckdb",
    )
    assert "OVER (ORDER BY __tmp1.created_at NULLS FIRST" in sql
    assert sql.endswith("FROM __tmp1 ORDER BY __tmp1.created_at NULLS FIRST")


def test_grouped_running_total_runs_in_order() -> None:
    import duckdb

    connection = duckdb.connect()
    connection.execute(
        "create table orders as select * from (values "
        "(date '2024-03-05', 5), (date '2024-01-05', 1), (date '2024-02-05', 2), "
        "(date '2024-01-20', 10)) as t(created_at, amount)"
    )
    sql = transpile(
        GROUPED + "order by m extend running_sum(revenue) as total", dialect="duckdb"
    )
    assert [row[1:] for row in connection.execute(sql).fetchall()] == [
        (11, 11),
        (2, 13),
        (5, 18),
    ]
