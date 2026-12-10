"""A step that keeps rows by their row number returns the table's columns,
and only those, on every target.

DuckDB filters on the row number in a QUALIFY (or takes `DISTINCT ON` as it
is). A target without QUALIFY (PostgreSQL, MySQL, SQLite) computes it in a
column of a subquery, `_w`, and filters outside; one without `DISTINCT ON`
(MySQL, SQLite) does the same with `_row_number`. A `*` outside returns that
column too: one column more than on DuckDB. With a schema the columns are
listed; without one, and without a `select` that names them, the query is
refused (`ERR-TARGET-STAR-NEEDS-SCHEMA`).

Each query is run on DuckDB, on SQLite and, when `ASQL_TEST_POSTGRES_URL`
names a server, on PostgreSQL: the column names and the rows are the same.
"""

from __future__ import annotations

import sqlite3
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError
from asql.testing.executors import EXECUTORS, get_available_executors

COLUMNS = {
    "id": "INTEGER",
    "customer_id": "INTEGER",
    "day": "INTEGER",
    "amount": "INTEGER",
}
ROWS = [
    (1, 10, 1, 5),
    (2, 10, 2, 7),
    (3, 10, 3, 2),
    (4, 20, 1, 9),
    (5, 20, 2, 1),
    (6, 30, 1, 4),
]
CUSTOMERS = {"id": "INTEGER", "name": "TEXT"}
CUSTOMER_ROWS = [(10, "ada"), (20, "bo"), (30, "cy")]
SCHEMA: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": list(COLUMNS)},
        "customers": {"columns": list(CUSTOMERS)},
    }
}

# The step → the query. `sample` takes at least as many rows as a customer
# has, so which rows it keeps is not left to chance.
STEPS = {
    "per first by": "from orders per customer_id first by -day",
    "per last by": "from orders per customer_id last by day",
    "deduplicate by": "from orders deduplicate by customer_id order by -amount",
    "sample per": "from orders sample 5 per customer_id",
    "distinct on": "from orders order by -day distinct on (customer_id)",
    "per first by, then where": (
        "from orders per customer_id first by -day where amount > 1"
    ),
    "per first by, then limit": (
        "from orders per customer_id first by -day order by id limit 2"
    ),
    "per first by in a subquery": (
        "from (from orders per customer_id first by -day) as latest where amount > 1"
    ),
}
NO_QUALIFY = ("postgres", "mysql", "sqlite")
NO_DISTINCT_ON = ("mysql", "sqlite")


class SQLite:
    dialect = "sqlite"

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")

    def create_table(
        self, name: str, columns: dict[str, str], rows: list[tuple[t.Any, ...]]
    ) -> None:
        self.conn.execute(
            f"CREATE TABLE {name} ({', '.join(f'{c} {d}' for c, d in columns.items())})"
        )
        marks = ", ".join("?" * len(columns))
        self.conn.executemany(f"INSERT INTO {name} VALUES ({marks})", rows)

    def execute_and_fetch_columns(
        self, sql: str
    ) -> tuple[list[str], list[tuple[t.Any, ...]]]:
        cursor = self.conn.execute(sql)
        return [each[0] for each in cursor.description], cursor.fetchall()

    def teardown(self) -> None:
        self.conn.close()


def _executor(dialect: str) -> t.Any:
    if dialect == "sqlite":
        return SQLite()
    if dialect not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS[dialect]()
    executor.setup()
    return executor


@pytest.fixture(params=["duckdb", "sqlite", "postgres"])
def database(request: pytest.FixtureRequest) -> t.Iterator[t.Any]:
    executor = _executor(request.param)
    executor.create_table("orders", COLUMNS, ROWS)
    executor.create_table("customers", CUSTOMERS, CUSTOMER_ROWS)
    yield executor
    executor.teardown()


@pytest.fixture(scope="module")
def duckdb_result() -> t.Callable[[str], tuple[list[str], list[tuple[t.Any, ...]]]]:
    executor = _executor("duckdb")
    executor.create_table("orders", COLUMNS, ROWS)
    executor.create_table("customers", CUSTOMERS, CUSTOMER_ROWS)

    def run(query: str) -> tuple[list[str], list[tuple[t.Any, ...]]]:
        columns, rows = executor.execute_and_fetch_columns(
            asql.transpile(query, write="duckdb", schema=SCHEMA)[0]
        )
        return columns, sorted(rows)

    return run


@pytest.mark.parametrize("step", STEPS)
def test_same_columns_and_rows_as_duckdb(
    database: t.Any,
    duckdb_result: t.Callable[[str], tuple[list[str], list[tuple[t.Any, ...]]]],
    step: str,
) -> None:
    query = STEPS[step]
    sql = asql.transpile(query, write=database.dialect, schema=SCHEMA)[0]
    columns, rows = database.execute_and_fetch_columns(sql)
    assert (columns, sorted(rows)) == duckdb_result(query), sql
    assert columns == list(COLUMNS), sql


@pytest.mark.parametrize("step", STEPS)
def test_a_select_after_the_step_needs_no_schema(database: t.Any, step: str) -> None:
    query = STEPS[step] + " select id, amount"
    sql = asql.transpile(query, write=database.dialect)[0]
    columns, _ = database.execute_and_fetch_columns(sql)
    assert columns == ["id", "amount"], sql


def test_a_join_whose_tables_share_no_name_lists_both(database: t.Any) -> None:
    query = (
        "from orders & (from customers select name) as c on true "
        "per customer_id first by -day"
    )
    schema = SCHEMA
    sql = asql.transpile(query, write=database.dialect, schema=schema)[0]
    columns, rows = database.execute_and_fetch_columns(sql)
    assert columns == [*COLUMNS, "name"], sql
    assert len(rows) == 3


# --- compiled only ----------------------------------------------------------------


def _returns_a_star(sql: str, dialect: str) -> bool:
    """Whether a SELECT that filters on the row number (it reads the
    subquery sqlglot names `_t`) returns `*`, and the number with it."""
    tree = sqlglot.parse_one(sql, read=dialect)
    around = [
        select
        for select in tree.find_all(exp.Select)
        if (source := select.args.get("from_")) is not None
        and source.this.alias == "_t"
    ]
    assert around, sql
    return any(each.is_star for select in around for each in select.expressions)


def _leaks(step: str, dialect: str) -> bool:
    numbered = NO_DISTINCT_ON if step == "distinct on" else NO_QUALIFY
    return dialect in numbered


@pytest.mark.parametrize("dialect", NO_QUALIFY)
@pytest.mark.parametrize("step", STEPS)
def test_with_a_schema_the_columns_are_listed(step: str, dialect: str) -> None:
    sql = asql.transpile(STEPS[step], write=dialect, schema=SCHEMA)[0]
    if _leaks(step, dialect):
        assert not _returns_a_star(sql, dialect), sql


@pytest.mark.parametrize("dialect", NO_QUALIFY)
@pytest.mark.parametrize("step", STEPS)
def test_without_a_schema_a_star_is_refused(step: str, dialect: str) -> None:
    if not _leaks(step, dialect):
        asql.transpile(STEPS[step], write=dialect)
        return
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(STEPS[step], write=dialect)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
    assert "row-number column" in diagnostic.message
    assert "except" not in diagnostic.message
    assert "schema=" in (diagnostic.fix or "")


@pytest.mark.parametrize("dialect", NO_QUALIFY)
def test_a_schema_that_does_not_know_the_table_is_refused(dialect: str) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(
            "from payments per customer_id first by -day", write=dialect, schema=SCHEMA
        )
    assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"


@pytest.mark.parametrize("dialect", NO_QUALIFY)
def test_the_columns_of_a_subquery_that_names_them_need_no_schema(
    dialect: str,
) -> None:
    sql = asql.transpile(
        "from (from orders select id, customer_id, day) as o "
        "per customer_id first by -day",
        write=dialect,
    )[0]
    assert not _returns_a_star(sql, dialect), sql


@pytest.mark.parametrize("dialect", NO_QUALIFY)
def test_two_columns_of_one_name_are_refused(dialect: str) -> None:
    """`orders.id` and `customers.id`: the query around the row number can
    only name its columns, and `id` names two."""
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(
            "from orders & customers on orders.customer_id = customers.id "
            "per customer_id first by -day",
            write=dialect,
            schema=SCHEMA,
        )
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-STAR-DUPLICATE-COLUMN"
    assert "`id`" in diagnostic.message


@pytest.mark.parametrize("dialect", ["duckdb", "bigquery", "snowflake"])
@pytest.mark.parametrize("step", [s for s in STEPS if s != "distinct on"])
def test_a_target_with_qualify_is_left_alone(step: str, dialect: str) -> None:
    with_schema = asql.transpile(STEPS[step], write=dialect, schema=SCHEMA)[0]
    assert with_schema == asql.transpile(STEPS[step], write=dialect)[0]
    assert "QUALIFY" in with_schema
