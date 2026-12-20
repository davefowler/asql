"""An `order by` written before a `select` orders by the rows read.

It is qualified with the relation only where an output of the select could
capture its name; every other query compiles to what it always did. The rows
are checked in tests/execution/test_window_order_inheritance.py; this file
holds what a database that ignores case cannot show (the quoting of the
qualifier), the queries that must not change, and what a schema decides.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.core.pipeline import PIPELINE_META
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError, ASQLError
from asql.schema import Column, Schema, Table

from .test_baseline import TARGETS
from .test_visual_roundtrip import (
    _SCHEMA as CORPUS_SCHEMA,
    CASES,
    _needs_schema,
    _settings,
)

WARNING = "WARN-ORDER-READS-INPUT-COLUMN"


def _schema(**tables: tuple[str, ...]) -> Schema:
    schema = Schema()
    for name, columns in tables.items():
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
    return schema


SHOP = _schema(
    orders=("id", "customer_id", "amount", "created_at", "region"),
    customers=("id", "name", "region"),
)


def _tree(sql: str, dialect: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read=dialect)


# The qualifier is the relation's own identifier -------------------------------
QUOTED = [
    # a table whose name needs its quotes
    (
        "from `Orders` order by created_at select id, amount as created_at",
        'SELECT id, amount AS created_at FROM "Orders" '
        'ORDER BY "Orders".created_at NULLS FIRST',
    ),
    # with a window
    (
        "from `Orders` order by created_at select id, amount as created_at, "
        "prior(id) as p",
        "SELECT id, amount AS created_at, "
        'LAG(id, 1) OVER (ORDER BY "Orders".created_at NULLS FIRST) AS p '
        'FROM "Orders" ORDER BY "Orders".created_at NULLS FIRST',
    ),
    # an alias that needs its quotes
    (
        "from orders as `O` order by created_at select id, amount as created_at",
        'SELECT id, amount AS created_at FROM orders AS "O" '
        'ORDER BY "O".created_at NULLS FIRST',
    ),
    # an unquoted alias, before the table's name
    (
        "from `Orders` as o order by created_at select id, amount as created_at",
        'SELECT id, amount AS created_at FROM "Orders" AS o '
        "ORDER BY o.created_at NULLS FIRST",
    ),
    # a table read through its schema: the table's name alone
    (
        "from shop.orders order by created_at select id, amount as created_at",
        "SELECT id, amount AS created_at FROM shop.orders "
        "ORDER BY orders.created_at NULLS FIRST",
    ),
    (
        "from `Shop`.`Orders` order by created_at select id, amount as created_at",
        'SELECT id, amount AS created_at FROM "Shop"."Orders" '
        'ORDER BY "Orders".created_at NULLS FIRST',
    ),
    # a key that needs its own quotes keeps them
    (
        "from `Orders` order by `Created At` select id, amount as `Created At`",
        'SELECT id, amount AS "Created At" FROM "Orders" '
        'ORDER BY "Orders"."Created At" NULLS FIRST',
    ),
    # inherited from an earlier stage of a quoted table
    (
        "from `Orders` select id, amount, created_at order by created_at "
        "select id, amount as created_at, prior(id) as p",
        'WITH __tmp1 AS (SELECT id, amount, created_at FROM "Orders") '
        "SELECT id, amount AS created_at, "
        "LAG(id, 1) OVER (ORDER BY __tmp1.created_at NULLS FIRST) AS p "
        "FROM __tmp1 ORDER BY __tmp1.created_at NULLS FIRST",
    ),
]


@pytest.mark.parametrize("target", ["postgres", "snowflake"])
@pytest.mark.parametrize(("query", "expected"), QUOTED)
def test_the_qualifier_keeps_the_quotes_of_the_relation(
    query: str, expected: str, target: str
) -> None:
    """`ORDER BY Orders.created_at` for `"Orders"` names another relation
    where unquoted names fold. DuckDB ignores case and cannot show it."""
    compiled = asql.transpile(query, write=target)[0]
    assert _tree(compiled, target) == _tree(expected, target), compiled


@pytest.mark.parametrize(
    "reshape",
    ["pivot sum(w) by kind values ('x', 'y')", "unpivot p, q into name, value"],
)
def test_the_qualifier_of_a_pivoted_table_is_the_pivot_s(reshape: str) -> None:
    """The rows of `t PIVOT(...)` are no longer `t`'s: DuckDB knows no `t`
    there (`Referenced table "t" not found`). The pivot is given a name and
    the key reads it."""
    import duckdb

    con = duckdb.connect()
    con.sql(
        "create table t as select * from (values (1, 'x', 5, 1, 2), "
        "(2, 'y', 6, 3, 4), (3, 'x', 7, 5, 6)) v(id, kind, w, p, q)"
    )
    query = f"from t {reshape} order by id replace id with 100 - id"
    sql = asql.transpile(query, write="duckdb")[0]
    ids = [row[0] for row in con.sql(f"select id from ({sql})").fetchall()]
    assert ids == sorted(ids, reverse=True), sql


# No output can capture the key: nothing changes -------------------------------
UNCHANGED = [
    (
        "from orders order by created_at select id, amount * 2 as doubled",
        "SELECT id, amount * 2 AS doubled FROM orders ORDER BY created_at NULLS FIRST",
    ),
    (
        "from `Orders` order by created_at select id, amount * 2 as doubled",
        'SELECT id, amount * 2 AS doubled FROM "Orders" '
        "ORDER BY created_at NULLS FIRST",
    ),
    (
        "from orders order by created_at select id, created_at as created_at",
        "SELECT id, created_at AS created_at FROM orders "
        "ORDER BY created_at NULLS FIRST",
    ),
    (
        "from orders order by created_at select id, created_at as day",
        "SELECT id, created_at AS day FROM orders ORDER BY created_at NULLS FIRST",
    ),
    (
        "from orders order by -amount limit 3 select id, amount, region as area",
        "SELECT id, amount, region AS area FROM orders ORDER BY amount DESC LIMIT 3",
    ),
    (
        "from sales order by sale_date "
        "select sale_date, revenue, running_sum(revenue) as cumulative",
        "SELECT sale_date, revenue, COALESCE(SUM(revenue) OVER (ORDER BY sale_date "
        "NULLS FIRST ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0) "
        "AS cumulative FROM sales ORDER BY sale_date NULLS FIRST",
    ),
    (
        "from orders order by created_at except region",
        "SELECT * EXCLUDE (region) FROM orders ORDER BY created_at NULLS FIRST",
    ),
    (
        "from orders order by created_at rename region as area",
        "SELECT * EXCLUDE (region), region AS area FROM orders "
        "ORDER BY created_at NULLS FIRST",
    ),
    (
        "from orders & customers on orders.customer_id = customers.id "
        "order by created_at select orders.id, amount * 2 as doubled",
        "SELECT orders.id, amount * 2 AS doubled FROM orders INNER JOIN customers "
        "ON orders.customer_id = customers.id ORDER BY created_at NULLS FIRST",
    ),
    # inherited from an earlier stage
    (
        "from orders group by region (sum(amount) as revenue) order by region "
        "extend running_sum(revenue) as total",
        "WITH __tmp1 AS (SELECT region, SUM(amount) AS revenue FROM orders "
        "GROUP BY region), __tmp2 AS (SELECT *, "
        "COALESCE(SUM(revenue) OVER (ORDER BY __tmp1.region NULLS FIRST ROWS "
        "BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0) AS total FROM __tmp1 "
        "ORDER BY __tmp1.region NULLS FIRST) SELECT * FROM __tmp2 "
        # a stage has no order: the query that reads one is given it again,
        # read from the stage by name
        "ORDER BY __tmp2.region NULLS FIRST",
    ),
]


@pytest.mark.parametrize(("query", "expected"), UNCHANGED)
def test_a_key_no_output_can_capture_is_left_as_written(
    query: str, expected: str
) -> None:
    result = asql.compile(query, write="duckdb")
    assert result.sql == [expected]
    assert result.diagnostics == []


def _order_before_projection(query: str) -> bool:
    """Whether a pipeline of `query` has an `order by` with a `select` after."""
    try:
        trees = sqlglot.parse(query, read=ASQL())
    except (sqlglot.errors.SqlglotError, ASQLError, ValueError):
        return False
    for tree in trees:
        for node in tree.walk() if tree is not None else ():
            record = node.meta.get(PIPELINE_META)
            words = [step.keyword for step in record.steps] if record else []
            if "ORDER BY" in words and "SELECT" in words[words.index("ORDER BY") :]:
                return True
    return False


_RECORDED = json.loads(
    (Path(__file__).parent / "baseline" / "outputs.json").read_text()
)
# The playground examples and docs queries with an `order by` before a select.
CORPUS = [
    (name, query)
    for name, query in CASES
    if name.startswith(("docs:", "playground:")) and _order_before_projection(query)
]


def test_the_corpus_has_queries_with_an_order_by_before_a_select() -> None:
    assert len(CORPUS) >= 2


@pytest.mark.parametrize(("name", "query"), CORPUS, ids=[c[0] for c in CORPUS])
def test_corpus_queries_compile_to_the_recorded_text(name: str, query: str) -> None:
    """Character for character what tests/baseline/outputs.json holds, which
    for these entries is what it held before the ordering change
    (tests/test_baseline.py compares meaning, not text)."""
    settings = _settings(CORPUS_SCHEMA if _needs_schema(query) else None)
    for target in TARGETS:
        assert (
            asql.transpile(query, write=target, **settings) == (_RECORDED[name][target])
        ), target


# With a risk of capture, the schema decides -----------------------------------
SHADOWED = "from orders order by created_at select id, amount as created_at"


def test_a_key_the_schema_has_is_qualified_without_a_warning() -> None:
    result = asql.compile(SHADOWED, write="postgres", schema=SHOP)
    assert _tree(result.sql[0], "postgres") == _tree(
        "SELECT id, amount AS created_at FROM orders "
        "ORDER BY orders.created_at NULLS FIRST",
        "postgres",
    )
    assert result.diagnostics == []


def test_without_a_schema_the_key_is_qualified_and_a_warning_says_so() -> None:
    result = asql.compile(SHADOWED, write="postgres")
    assert "ORDER BY orders.created_at" in result.sql[0]
    (warning,) = result.diagnostics
    assert warning.code == WARNING
    assert "input column `created_at`" in warning.message
    assert "after the `select`" in (warning.fix or "")
    # A table the schema does not have is no better known.
    result = asql.compile(
        SHADOWED.replace("orders", "refunds"), write="postgres", schema=SHOP
    )
    assert [d.code for d in result.diagnostics] == [WARNING]


def test_the_warning_can_be_ignored() -> None:
    result = asql.compile(SHADOWED, write="postgres", ignore_diagnostics=WARNING)
    assert "ORDER BY orders.created_at" in result.sql[0]
    assert result.diagnostics == []


@pytest.mark.parametrize(
    "query",
    [
        "from orders order by -total select region, amount * 2 as total",
        "from orders order by -total limit 5 select region, amount * 2 as total",
        "from orders order by total select region, amount as TOTAL",
        "from orders order by total "
        "select region, amount * 2 as total, prior(region) as p",
    ],
)
def test_a_key_that_only_the_select_defines_is_refused(query: str) -> None:
    """`ORDER BY orders.total` would be the database's unknown column."""
    with pytest.raises(
        ASQLCompilationError, match="ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT"
    ) as raised:
        asql.transpile(query, write="duckdb", schema=SHOP)
    assert "after the `select`" in str(raised.value)
    # Written after the select it is the output.
    moved = "from orders select region, amount * 2 as total order by -total"
    assert "ORDER BY total DESC" in asql.transpile(moved, schema=SHOP)[0]


# More than one relation -------------------------------------------------------
JOINED = "from orders & customers on orders.customer_id = customers.id "


def test_with_a_join_the_schema_says_which_table_has_the_key() -> None:
    result = asql.compile(
        JOINED + "order by created_at select orders.id, name as created_at",
        write="postgres",
        schema=SHOP,
    )
    assert "ORDER BY orders.created_at NULLS FIRST" in result.sql[0]
    assert result.diagnostics == []
    result = asql.compile(
        JOINED
        + "order by name select orders.id, amount as name, prior(orders.id) as p",
        write="postgres",
        schema=SHOP,
    )
    assert "OVER (ORDER BY customers.name NULLS FIRST)" in result.sql[0]
    assert result.sql[0].endswith("ORDER BY customers.name NULLS FIRST")


@pytest.mark.parametrize(
    ("steps", "schema"),
    [
        # no schema: either table may have it
        ("order by created_at select orders.id, amount as created_at", None),
        # both tables have it
        ("order by region select orders.id, amount as region", SHOP),
        ("order by id select amount as id", SHOP),
    ],
)
def test_with_a_join_a_key_of_no_one_table_asks_for_the_table(
    steps: str, schema: Schema | None
) -> None:
    with pytest.raises(
        ASQLCompilationError, match="ERR-ORDER-KEY-NEEDS-TABLE"
    ) as raised:
        asql.transpile(JOINED + steps, write="duckdb", schema=schema)
    assert "`orders`, `customers`" in str(raised.value)


def test_with_a_join_a_qualified_key_is_taken_as_written() -> None:
    result = asql.compile(
        JOINED + "order by orders.created_at select orders.id, amount as created_at",
        write="postgres",
    )
    assert result.sql[0].endswith("ORDER BY orders.created_at NULLS FIRST")
    assert result.diagnostics == []


def test_with_a_join_a_key_only_the_select_defines_is_refused() -> None:
    with pytest.raises(
        ASQLCompilationError, match="ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT"
    ):
        asql.transpile(
            JOINED + "order by total select orders.id, amount * 2 as total",
            schema=SHOP,
        )
