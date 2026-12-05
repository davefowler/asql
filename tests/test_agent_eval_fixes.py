"""Defects found while running the agent evals (evals/rounds/)."""

from __future__ import annotations

import re
import typing as t

import pytest
import sqlglot

from .fixtures import transpile


def _tree(sql: str) -> sqlglot.exp.Expr:
    return sqlglot.parse_one(sql, read="duckdb")


# A column named like a function, then a word step -----------------------------
@pytest.mark.parametrize(
    "step",
    [
        "extend revenue * 2 as doubled",
        "extend (revenue + 1) * 2 as doubled",
        "extend (revenue + 1) as more",
        "per (month) first by -revenue",
        "extend `revenue` as same",
        "extend sum(revenue) over () as total",
        "explode tags as tag",
        "rename revenue as total",
        "replace revenue with revenue * 2",
        "per month first by -revenue",
        "per month number by -revenue as n",
        "rank by -revenue",
        "number by -revenue",
        "dense rank by -revenue",
        "deduplicate by month order by -revenue",
        "sample 10",
        "sample 10%",
        "spine by month (sum(revenue) as r)",
    ],
)
@pytest.mark.parametrize("gap", [" ", "\n"])
def test_step_word_is_not_a_natural_function_argument(step: str, gap: str) -> None:
    """`order by month` then a step, on the same line or the next: `month` is
    the column, not `month(extend)`."""
    with_alias = transpile(
        "from orders group by month(created_at) as m (sum(amount) as revenue) "
        f"order by m{gap}{step.replace('month', 'm')}"
    )
    named_month = transpile(
        "from orders group by month(created_at) as month (sum(amount) as revenue) "
        f"order by month{gap}{step}"
    )
    assert _tree(named_month) == _tree(re.sub(r"\bm\b", "month", with_alias))


def test_recurse_after_a_column_named_like_a_function() -> None:
    query = "from employees where id = {} recurse(manager_id)"
    assert _tree(transpile(query.format("month"))) == _tree(
        re.sub(r"\bm\b", "month", transpile(query.format("m")))
    )


def _word_steps() -> list[str]:
    from asql.dialect.parser import ASQLParser

    return sorted(word.lower() for word in ASQLParser.WORD_STEPS)


# Every paren-free way to call a function on one column.
PAREN_FREE = ["max {}", "sum of {}", "month {}", "year of {}", "# {}", "## {}"]
# Where the call sits, and what follows the column.
AROUND = [
    "from t select {}",
    "from t select {}, a",
    "from t select a, {}",
    "from t select {} order by a",
    "from t select {} + 1 as v",
    "from t select {} - 1 as v",
    "from t select ({}) as v",
    "from t select {} as v",
    "from t select {} as v, a",
    "from t group by a ({} as v)",
    "from t group by a ({}, sum(b) as c)",
    "from t where {} is not null",
    "from t where {} is not null extend a as b",
    "from t order by {}",
    "from t order by {} desc limit 3",
    "from t order by {}\nextend a as b",
]


def _at_the_top(around: str) -> bool:
    """An alias follows the call, and no parenthesis is open around it."""
    return "{} as v" in around and "({} as v" not in around


def _reads_two_ways(form: str, around: str, word: str) -> bool:
    """`max stash as v` at the top of a list: the function with an alias, or
    the column `max` and then `stash as v`."""
    return word == "stash" and form in ("max {}", "month {}") and _at_the_top(around)


@pytest.mark.parametrize("word", _word_steps())
@pytest.mark.parametrize("form", PAREN_FREE)
def test_a_step_word_is_a_column_after_a_paren_free_function(
    form: str, word: str
) -> None:
    """A column may be named like a step: `max sample`, `sum of extend`,
    `month per`, `# rank` read it wherever a step does not start."""
    from asql.errors import ASQLSyntaxError

    for around in AROUND:
        query = around.format(form.format(word))
        if (form, word) == ("# {}", "stash") and _at_the_top(around):
            # A bare `#` counts the rows, here as before any other step.
            if around.endswith("as v"):
                assert _tree(transpile(query)) == _tree(
                    transpile(around.replace("{} as v", "# | stash as v"))
                )
            continue
        if _reads_two_ways(form, around, word):
            with pytest.raises(ASQLSyntaxError, match="ERR-STEP-WORD-OR-COLUMN"):
                transpile(query)
            continue
        plain = transpile(around.format(form.format("zzz")))
        assert _tree(transpile(query)) == _tree(plain.replace("zzz", word)), query


@pytest.mark.parametrize("word", _word_steps())
@pytest.mark.parametrize("form", ["month {}", "year of {}"])
@pytest.mark.parametrize(
    "around",
    [
        "from t group by {} (sum(b) as c)",
        "from t group by {} (sum(b) as c) limit 3",
        "from t group by a, {} (sum(b) as c, # as n) where c > 1",
    ],
)
def test_a_step_word_is_a_group_key_column_before_the_aggregate_block(
    around: str, form: str, word: str
) -> None:
    """`group by month extend (...)`: the parenthesis is the aggregate block,
    not the start of `extend (a + b) as c`."""
    plain = transpile(around.format(form.format("zzz")))
    assert _tree(transpile(around.format(form.format(word)))) == _tree(
        plain.replace("zzz", word)
    )


def test_a_word_that_reads_two_ways_says_how_to_write_each() -> None:
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError) as raised:
        transpile("from t select month stash as v")
    assert "month(stash)" in str(raised.value)
    assert "| stash" in str(raised.value)
    # Each of the two spellings it names compiles.
    assert _tree(transpile("from t select month(stash) as v")) == _tree(
        "SELECT DATE_TRUNC('MONTH', stash) AS v FROM t"
    )
    assert _tree(transpile("from t select month | stash as v")) == _tree(
        "WITH v AS (SELECT month FROM t) SELECT * FROM v"
    )
    # `of` takes an argument, so there is one reading.
    assert _tree(transpile("from t select sum of stash as v")) == _tree(
        "SELECT SUM(stash) AS v FROM t"
    )


def test_natural_function_still_takes_a_column_argument() -> None:
    assert transpile("from orders select sum amount as total") == (
        "SELECT SUM(amount) AS total FROM orders"
    )


# A window after `group by ... order by` ---------------------------------------
GROUPED = "from orders group by month(created_at) as m (sum(amount) as revenue) "
STAGE = (
    "WITH __tmp1 AS (SELECT DATE_TRUNC('MONTH', created_at) AS m, "
    "SUM(amount) AS revenue FROM orders GROUP BY m ORDER BY m NULLS FIRST) "
)
RUNNING = (
    "COALESCE(SUM(revenue) OVER (ORDER BY m NULLS FIRST "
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
    ) == _tree(STAGE + f"SELECT m, {RUNNING} FROM __tmp1 ORDER BY m NULLS FIRST")
    assert _windows(
        GROUPED + "order by m extend revenue - prior(revenue) as change"
    ) == [_window("LAG(revenue, 1) OVER (ORDER BY m NULLS FIRST)")]
    running = [_window(f"SUM(revenue) OVER (ORDER BY m NULLS FIRST {FRAME})")]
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
            f"SUM(revenue) OVER (PARTITION BY region ORDER BY m NULLS FIRST {FRAME})"
        )
    ]


def test_window_order_follows_a_renamed_or_expression_key() -> None:
    # The ordering key is an expression of the stage below: it is read by the
    # name that stage gives it.
    assert _windows(
        GROUPED + "order by -revenue limit 3 extend running_sum(revenue) as total"
    ) == [_window(f"SUM(revenue) OVER (ORDER BY revenue DESC {FRAME})")]
    assert _windows(
        "from orders select id, amount, created_at order by created_at "
        "select id, running_sum(amount) as total"
    ) == [_window(f"SUM(amount) OVER (ORDER BY created_at NULLS FIRST {FRAME})")]


def test_window_order_is_not_guessed_when_its_column_is_gone() -> None:
    from asql.errors import ASQLCompilationError

    with pytest.raises(
        ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"
    ) as raised:
        transpile(
            "from orders order by created_at select id, amount "
            "select id, running_sum(amount) as total"
        )
    assert "created_at" in str(raised.value)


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


# A group key named like a column of another joined table ----------------------
def test_group_key_alias_that_names_an_input_column_groups_by_the_expression() -> None:
    """`GROUP BY customer_id` would bind to orders.customer_id, not to the
    alias of customers.id, and the engine refuses the select list."""
    import duckdb

    query = (
        "from orders & customers on orders.customer_id = customers.id "
        "group by customers.id as customer_id (# as orders)"
    )
    assert transpile(query) == (
        "SELECT customers.id AS customer_id, COUNT(*) AS orders FROM orders "
        "INNER JOIN customers ON orders.customer_id = customers.id "
        "GROUP BY customers.id"
    )
    connection = duckdb.connect()
    connection.execute("create table customers as select 1 as id")
    connection.execute("create table orders as select 7 as id, 1 as customer_id")
    assert connection.execute(transpile(query, dialect="duckdb")).fetchall() == [(1, 1)]
    # Named in a filter only.
    assert transpile(
        "from orders where region is not null group by upper(area) as region (# as n)"
    ).endswith("GROUP BY UPPER(area)")
    # An alias no input column is known to have is still grouped by name.
    assert transpile("from orders group by month(created_at) as m (# as n)").endswith(
        "GROUP BY m"
    )


# Several ordering keys in `per`, `rank by`, `deduplicate` ---------------------
def test_ranking_steps_take_several_ordering_keys() -> None:
    """A tie-break is the usual second key: `first by -order_date, -id`."""
    over = "OVER (PARTITION BY customer_id ORDER BY order_date DESC, id DESC)"
    assert transpile("from orders per customer_id first by -order_date, -id") == (
        f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1"
    )
    assert transpile(
        "from orders deduplicate by customer_id order by -order_date, -id"
    ) == (f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1")
    assert transpile("from orders per customer_id last by order_date, id") == (
        f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1"
    )
    assert transpile("from orders per customer_id rank by -order_date, -id as r") == (
        f"SELECT *, RANK() {over} AS r FROM orders"
    )
    assert transpile("from orders number by -order_date, id as n") == (
        "SELECT *, ROW_NUMBER() OVER (ORDER BY order_date DESC, id ASC) AS n FROM orders"
    )
    # A step follows on the same line.
    assert transpile(
        "from orders per customer_id first by -order_date, -id select id"
    ).endswith("SELECT id FROM __tmp1")


def test_ranking_steps_take_desc_and_asc() -> None:
    assert transpile("from orders per customer_id first by order_date desc, id") == (
        "SELECT * FROM orders QUALIFY ROW_NUMBER() OVER "
        "(PARTITION BY customer_id ORDER BY order_date DESC, id ASC) = 1"
    )
    assert transpile("from orders rank by amount asc as r") == (
        "SELECT *, RANK() OVER (ORDER BY amount ASC) AS r FROM orders"
    )


@pytest.mark.parametrize(
    "step",
    [
        "per customer_id first by -order_date desc",
        "per customer_id last by -order_date asc",
        "per customer_id rank by id, -order_date desc as r",
        "rank by -amount desc as r",
        "number by -amount asc",
        "dense rank by -amount desc",
        "deduplicate by customer_id order by -order_date desc",
    ],
)
def test_ranking_step_refuses_a_direction_given_twice(step: str) -> None:
    """`-col desc`: descending twice, or `-(col desc)`, ascending. It was
    read as ascending without a word."""
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError, match="ERR-ORDER-DIRECTION-TWICE") as raised:
        transpile(f"from orders {step}")
    assert "-order_date" in str(raised.value) or "-amount" in str(raised.value)


# The docs showed `value::integer?`, which does not parse ----------------------
def test_docs_do_not_show_the_safe_cast_suffix_as_working() -> None:
    import re
    from pathlib import Path

    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError):
        transpile("from t select value::integer? as n")
    assert transpile("from t select try_cast(value as integer) ?? 0 as n") == (
        "SELECT COALESCE(TRY_CAST(value AS INT), 0) AS n FROM t"
    )
    docs = Path(__file__).parent.parent / "docs"
    shown = [
        f"{page.relative_to(docs)}: {line.strip()}"
        for page in sorted(docs.rglob("*.md"))
        if page.name != "spec_future.md"
        for line in page.read_text(encoding="utf-8").splitlines()
        if re.search(r"::\w+\?(?!\s*\S+\s*:)", line) and "not implemented" not in line
    ]
    assert not shown, shown


# `#` before a function call ---------------------------------------------------
def test_count_shorthand_takes_a_function_call() -> None:
    assert transpile(
        "from readings group by sensor (# try_cast(raw_value as double) as numeric)",
        dialect="duckdb",
    ) == (
        "SELECT sensor, COUNT(TRY_CAST(raw_value AS DOUBLE)) AS numeric "
        "FROM readings GROUP BY sensor"
    )
    assert transpile("from t select # nullif(a, 0) as n, ## lower(b) as m") == (
        "SELECT COUNT(NULLIF(a, 0)) AS n, COUNT(DISTINCT LOWER(b)) AS m FROM t"
    )
    # `# name` alone is unchanged.
    assert transpile("from t select # a as n") == "SELECT COUNT(a) AS n FROM t"


# `except` between two queries -------------------------------------------------
@pytest.mark.parametrize(
    ("second", "sql"),
    [
        ("from customers select email", "EXCEPT SELECT email FROM customers"),
        ("select email from customers", "EXCEPT SELECT email FROM customers"),
        ("(from customers select email)", "EXCEPT (SELECT email FROM customers)"),
        ("all from customers select email", "EXCEPT ALL SELECT email FROM customers"),
    ],
)
def test_except_before_a_query_is_the_set_operation(second: str, sql: str) -> None:
    """Like `union` and `intersect`, with no parentheses needed."""
    assert transpile(f"from newsletter select email\nexcept\n{second}") == (
        f"SELECT email FROM newsletter {sql}"
    )


def test_except_before_columns_still_drops_them() -> None:
    dropped = transpile("from users except password_hash, notes", dialect="duckdb")
    assert dropped == "SELECT * EXCLUDE (notes, password_hash) FROM users"
    assert transpile(
        "from users where active except notes limit 3", dialect="duckdb"
    ).startswith("SELECT * EXCLUDE (notes) FROM users")


def test_except_before_doubled_parentheses_asks_for_column_names() -> None:
    """`except ((a))` was taken for the set operation and asked for a query."""
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError, match="column names after `except`"):
        transpile("from t except ((a))")
    with pytest.raises(ASQLSyntaxError, match="column names after `except`"):
        transpile("from t except ((a), b)")
    # A query in two pairs of parentheses is still the set operation.
    assert _tree(transpile("from t except ((from u))")) == _tree(
        "SELECT * FROM t EXCEPT ((SELECT * FROM u))"
    )


def test_except_with_parenthesized_columns_drops_them() -> None:
    """It compiled to `SELECT * FROM users`: the clause was dropped."""
    from asql.errors import ASQLSyntaxError

    assert transpile("from users except (password_hash, notes)", dialect="duckdb") == (
        "SELECT * EXCLUDE (notes, password_hash) FROM users"
    )
    with pytest.raises(ASQLSyntaxError, match="ERR-MISSING-NAME"):
        transpile("from users except upper(name)")


# `pivot` after other steps ----------------------------------------------------
def _shop() -> object:
    import duckdb

    connection = duckdb.connect()
    connection.execute(
        "create table customers as select * from (values (1, 'north'), (2, 'south'), "
        "(3, 'north')) as t(id, region)"
    )
    connection.execute(
        "create table orders as select * from (values (10, 1, 'paid', 5.0), "
        "(11, 1, 'pending', 2.0), (12, 2, 'paid', 7.0), (13, 3, 'paid', 1.0), "
        "(14, 3, 'refunded', 9.0)) as t(id, customer_id, status, shipping_cost)"
    )
    return connection


def _rows(query: str) -> list[tuple[object, ...]]:
    connection = t.cast(t.Any, _shop())
    return sorted(connection.execute(transpile(query, dialect="duckdb")).fetchall())


PIVOT = "pivot # by status values ('paid', 'pending') "


def test_pivot_after_a_join_with_on() -> None:
    """`pivot` was only read straight after `from table`."""
    by_region = [("north", 2, 1), ("south", 1, 0)]
    joined = "from orders & customers on orders.customer_id = customers.id "
    assert _rows(joined + PIVOT + "group by region") == by_region
    assert transpile(
        joined + "select customers.region, orders.status " + PIVOT + "group by region"
    ) == (
        "WITH __tmp1 AS (SELECT customers.region, orders.status FROM orders "
        "INNER JOIN customers ON orders.customer_id = customers.id) "
        "SELECT * FROM (SELECT region, status FROM __tmp1) "
        "PIVOT(COUNT(*) AS num FOR status IN ('paid', 'pending'))"
    )
    # The joined rows are a stage by then: a table-qualified name says so.
    with pytest.raises(Exception, match="ERR-CLOSED-STAGE-REFERENCE"):
        transpile(joined + PIVOT + "group by customers.region")


def test_pivot_after_where_and_select() -> None:
    assert _rows(
        "from orders where shipping_cost > 1.5 " + PIVOT + "group by customer_id"
    ) == [(1, 1, 1), (2, 1, 0), (3, 0, 0)]
    assert _rows(
        "from orders select customer_id, status, shipping_cost "
        "pivot sum(shipping_cost) by status values ('paid', 'pending') "
        "group by customer_id"
    ) == [(1, 5.0, 2.0), (2, 7.0, None), (3, 1.0, None)]


def test_pivot_of_a_parenthesized_source_groups_by_its_keys() -> None:
    """It compiled to `... PIVOT(...) GROUP BY region`, which no engine takes."""
    assert _rows(
        "from (from orders & customers on orders.customer_id = customers.id "
        "select customers.region, orders.status) " + PIVOT + "group by region"
    ) == [("north", 2, 1), ("south", 1, 0)]


def test_steps_after_a_grouped_pivot_read_its_columns() -> None:
    assert _rows(
        "from orders " + PIVOT + "group by customer_id where paid_num > 0 "
        "select customer_id, paid_num + pending_num as open_or_paid"
    ) == [(1, 2), (2, 1), (3, 1)]


def _wide_rows(query: str) -> list[tuple[object, ...]]:
    import duckdb

    connection = duckdb.connect()
    connection.execute(
        "create table sales as select * from (values (1, 'north', 10, 20), "
        "(2, 'south', 30, 40), (3, 'north', 50, 60)) as t(store_id, region, jan, feb)"
    )
    connection.execute(
        "create table stores as select * from (values (1, 'Alpha'), (2, 'Beta'), "
        "(3, 'Gamma')) as t(id, name)"
    )
    return sorted(connection.execute(transpile(query, dialect="duckdb")).fetchall())


def test_unpivot_after_where_reads_the_filtered_rows() -> None:
    assert _wide_rows(
        "from sales where region = 'north' unpivot jan, feb into month, amount"
    ) == [
        (1, "north", "feb", 20),
        (1, "north", "jan", 10),
        (3, "north", "feb", 60),
        (3, "north", "jan", 50),
    ]
    # A step after it reads the unpivoted rows.
    assert _wide_rows(
        "from sales where region = 'north' unpivot jan, feb into month, amount "
        "where amount > 15 select store_id, month"
    ) == [(1, "feb"), (3, "feb"), (3, "jan")]


def test_unpivot_after_a_join_reads_the_joined_rows() -> None:
    assert _wide_rows(
        "from sales & stores on sales.store_id = stores.id "
        "select name, jan, feb unpivot jan, feb into month, amount"
    ) == [
        ("Alpha", "feb", 20),
        ("Alpha", "jan", 10),
        ("Beta", "feb", 40),
        ("Beta", "jan", 30),
        ("Gamma", "feb", 60),
        ("Gamma", "jan", 50),
    ]
    # Straight after the join, every column of both tables comes along.
    assert _wide_rows(
        "from sales & stores on sales.store_id = stores.id "
        "unpivot jan, feb into month, amount "
        "group by name (sum(amount) as total)"
    ) == [("Alpha", 30), ("Beta", 70), ("Gamma", 110)]


def test_pivot_after_limit_pivots_the_limited_rows() -> None:
    # The two dearest orders: 14 (customer 3, refunded) and 12 (2, paid).
    assert _rows(
        "from orders order by -shipping_cost limit 2 " + PIVOT + "group by customer_id"
    ) == [(2, 1, 0), (3, 0, 0)]
    assert _rows(
        "from orders order by -shipping_cost limit 3 "
        "pivot sum(shipping_cost) by status values ('paid', 'pending')"
        " group by customer_id"
    ) == [(1, 5.0, None), (2, 7.0, None), (3, None, None)]


def test_pivot_straight_after_from_is_unchanged() -> None:
    assert transpile("from orders " + PIVOT + "group by customer_id") == (
        "SELECT * FROM (SELECT customer_id, status FROM orders) "
        "PIVOT(COUNT(*) AS num FOR status IN ('paid', 'pending'))"
    )
    assert transpile("from sales unpivot jan, feb into month, amount") == (
        "SELECT * FROM sales UNPIVOT(amount FOR month IN (jan, feb))"
    )


# The inherited ordering is the source's column, whatever this select names ----
def _window_rows(query: str) -> list[tuple[object, ...]]:
    import duckdb

    connection = duckdb.connect()
    connection.execute(
        "create table orders as select * from (values (1, 30, date '2024-01-01', 'b'), "
        "(2, 10, date '2024-01-02', 'a'), (3, 20, date '2024-01-03', 'a')) "
        "as t(id, amount, created_at, region)"
    )
    return connection.execute(transpile(query, dialect="duckdb")).fetchall()


ORDERED = "from orders select id, amount, created_at, region order by created_at "
BY_DATE = [(1, None), (2, 1), (3, 2)]


def test_inherited_window_order_is_not_an_alias_of_the_same_name() -> None:
    """`amount as created_at` in the select that holds the window: the
    window was ordered by amount and returned other rows."""
    from asql.errors import ASQLCompilationError

    # The rows the review of PR #48 got were [(2, 10, None), (3, 20, 2), (1, 30, 3)].
    assert _window_rows(
        ORDERED + "select id, amount as created_at, prior(id) as p"
    ) == [(1, 30, None), (2, 10, 1), (3, 20, 2)]
    assert [
        row[0::4]
        for row in _window_rows(
            ORDERED + "extend running_sum(amount) as total, id as created_at"
        )
    ] == [(1, 30), (2, 40), (3, 60)]
    # Shadowed in a step between the ordering and the window: the column the
    # rows were ordered by is gone from what the window reads.
    with pytest.raises(ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"):
        transpile(ORDERED + "select id, amount as created_at select id, prior(id) as p")
    with pytest.raises(ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"):
        transpile(ORDERED + "extend amount as created_at extend prior(id) as p")


@pytest.mark.parametrize(
    "steps",
    [
        # the key is not in the select that holds the window
        "select id, prior(id) as p",
        # kept under another name there
        "select id, prior(id) as p, created_at as day",
        # kept under its own name, written as an alias
        "select id, prior(id) as p, created_at as created_at",
        # renamed in a step between: the window reads it by the new name
        "rename created_at as day select id, prior(id) as p",
        "select id, created_at as day select id, prior(id) as p",
        # through two stages
        "where amount > 0 extend amount * 2 as double select id, prior(id) as p",
    ],
)
def test_inherited_window_order_runs_in_the_source_order(steps: str) -> None:
    assert [row[:2] for row in _window_rows(ORDERED + steps)] == BY_DATE


def test_inherited_window_order_with_two_keys() -> None:

    rows = _window_rows(
        "from orders select id, amount, region order by region, -amount "
        "select id, region as area, running_sum(amount) as total"
    )
    assert rows == [(3, "a", 20), (2, "a", 30), (1, "b", 60)]
    # One of the two is shadowed by the select that holds the window.
    assert _window_rows(
        "from orders select id, amount, region order by region, -amount "
        "select id, id as amount, running_sum(amount) as total"
    ) == [(3, 3, 20), (2, 2, 30), (1, 1, 60)]


def test_inherited_window_order_key_taken_out_of_the_star() -> None:
    from asql.errors import ASQLCompilationError

    with pytest.raises(ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"):
        transpile(
            "from orders order by created_at except created_at extend prior(id) as p"
        )
    with pytest.raises(ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"):
        transpile(
            "from orders order by created_at select * "
            "except created_at extend prior(id) as p"
        )
