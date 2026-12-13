"""`unpivot` returns the same rows on a target with `UNPIVOT` and on one without.

DuckDB's own `UNPIVOT` is the reference. PostgreSQL, MySQL, SQLite,
ClickHouse and Trino have no such clause; there the step compiles to a join
with the list of names, and the SQL is run on SQLite (`sqlite3`), on
PostgreSQL when `ASQL_TEST_POSTGRES_URL` names a server, and, re-read by
sqlglot, on DuckDB.

A NULL value gives no row, on every target: that is what `UNPIVOT` does
where it exists.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLDialectError, ASQLError
from asql.testing.executors import EXECUTORS, get_available_executors

COLUMNS = ["id", "region", "jan", "feb", "mar"]
ROWS: list[tuple[t.Any, ...]] = [
    (1, "north", 10, 20, 30),
    (2, "south", None, 5, None),
    (3, "north", None, None, None),  # every value NULL: no row at all
    (4, None, 7, 7, 7),  # equal values, and a NULL that is not unpivoted
    (5, "east", 0, -1, 2),
]
SCHEMA = {"tables": {"m": {"columns": COLUMNS}, "names": {"columns": ["id", "label"]}}}
# StarRocks has PIVOT and no UNPIVOT.
WITHOUT_UNPIVOT = ["postgres", "mysql", "sqlite", "clickhouse", "trino", "starrocks"]

QUERIES = [
    "from m unpivot jan, feb, mar into month, value",
    "from m unpivot jan, feb into month, value",
    "from m unpivot jan into month, value",
    "from m unpivot jan, feb, mar into month, value select id, month, value",
    "from m unpivot jan, feb, mar into month, value where value > 6",
    "from m unpivot jan, feb, mar into month, value "
    "group by month (sum(value) as total, count(*) as n)",
    "from m where region = 'north' unpivot jan, feb, mar into month, value",
    "from m as x unpivot jan, feb, mar into month, value select id, month, value",
    "from m select id, jan, feb unpivot jan, feb into month, value",
    "from m unpivot jan, feb, mar into month, value "
    "& names on names.id = m.id select names.label, month, value",
    "from m unpivot jan, feb, mar into month, value order by id, month limit 4",
]


def _create(execute: t.Callable[[str], t.Any]) -> None:
    execute(
        "CREATE TABLE m (id INTEGER, region VARCHAR(10), jan INTEGER, feb INTEGER, "
        "mar INTEGER)"
    )
    execute("CREATE TABLE names (id INTEGER, label VARCHAR(10))")
    for row in ROWS:
        values = ", ".join("NULL" if v is None else repr(v) for v in row)
        execute(f"INSERT INTO m VALUES ({values})")
    for row in ROWS[:3]:
        execute(f"INSERT INTO names VALUES ({row[0]}, 'n{row[0]}')")


def _key(row: tuple[t.Any, ...]) -> tuple[str, ...]:
    return tuple(repr(value) for value in row)


def _same(rows: t.Iterable[t.Sequence[t.Any]]) -> list[tuple[t.Any, ...]]:
    return sorted((tuple(row) for row in rows), key=_key)


@pytest.fixture(scope="module")
def duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    _create(con.execute)
    return con


@pytest.fixture(scope="module")
def lite() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    _create(con.execute)
    return con


@pytest.fixture(scope="module")
def postgres() -> t.Iterator[t.Any]:
    if "postgres" not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS["postgres"]()
    executor.setup()
    _create(executor.execute)
    yield executor
    executor.teardown()


def _reference(duck: duckdb.DuckDBPyConnection, query: str) -> list[tuple[t.Any, ...]]:
    (sql,) = asql.transpile(query, write="duckdb")
    assert "UNPIVOT" in sql  # DuckDB's own
    return _same(duck.execute(sql).fetchall())


def test_the_reference_drops_null_values(duck: duckdb.DuckDBPyConnection) -> None:
    rows = _reference(duck, QUERIES[0])
    assert (1, "north", "jan", 10) in rows
    assert (2, "south", "feb", 5) in rows
    assert not [row for row in rows if row[0] == 3]
    assert len(rows) == 10
    assert all(row[-1] is not None for row in rows)


@pytest.mark.parametrize("query", QUERIES)
def test_sqlite_returns_duckdbs_rows(
    duck: duckdb.DuckDBPyConnection, lite: sqlite3.Connection, query: str
) -> None:
    (sql,) = asql.transpile(query, write="sqlite", schema=SCHEMA)
    assert "UNPIVOT" not in sql
    assert _same(lite.execute(sql).fetchall()) == _reference(duck, query)


@pytest.mark.parametrize("query", QUERIES)
def test_postgres_returns_duckdbs_rows(
    duck: duckdb.DuckDBPyConnection, postgres: t.Any, query: str
) -> None:
    (sql,) = asql.transpile(query, write="postgres", schema=SCHEMA)
    assert _same(postgres.execute(sql)) == _reference(duck, query)


@pytest.mark.parametrize("target", WITHOUT_UNPIVOT)
@pytest.mark.parametrize("query", QUERIES)
def test_the_sql_of_every_target_without_unpivot_means_the_same(
    duck: duckdb.DuckDBPyConnection, target: str, query: str
) -> None:
    """The target's SQL, re-read by sqlglot and run on DuckDB: what cannot be
    run here is at least the same query."""
    (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    assert "UNPIVOT" not in sql
    sqlglot.parse_one(sql, read=target)
    as_duckdb = sqlglot.transpile(sql, read=target, write="duckdb")[0]
    assert _same(duck.execute(as_duckdb).fetchall()) == _reference(duck, query)


def test_the_columns_are_the_ones_duckdb_returns(
    duck: duckdb.DuckDBPyConnection, lite: sqlite3.Connection
) -> None:
    (reference,) = asql.transpile(QUERIES[0], write="duckdb")
    (sql,) = asql.transpile(QUERIES[0], write="sqlite", schema=SCHEMA)
    expected = [column[0] for column in duck.execute(reference).description]
    assert expected == ["id", "region", "month", "value"]
    assert [column[0] for column in lite.execute(sql).description] == expected


@pytest.mark.parametrize("target", WITHOUT_UNPIVOT)
@pytest.mark.parametrize("query", [QUERIES[0], QUERIES[3]])
def test_without_the_columns_the_step_is_refused_and_says_what_to_write(
    target: str, query: str
) -> None:
    """The rewrite names every column of the rows and gives each row its
    column's name in the database. With no schema it knows neither, whether
    or not a `select` after it names the columns it returns."""
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-UNPIVOT-NEEDS-COLUMNS"
    assert "`unpivot jan, feb, mar into month, value`" in diagnostic.message
    assert "the columns of `m` are not known" in diagnostic.message
    assert "PIVOT unsupported" not in str(refused.value)
    # The fix: the schema, or the columns named in a step before.
    assert asql.transpile(query, write=target, schema=SCHEMA)
    (sql,) = asql.transpile(
        "from m select id, jan as jan, feb as feb, mar as mar "
        "unpivot jan, feb, mar into month, value",
        write=target,
    )
    assert "UNPIVOT" not in sql and "EXCEPT" not in sql


@pytest.mark.parametrize("target", ["redshift", "bigquery", "snowflake", "spark"])
def test_a_target_with_unpivot_keeps_its_own(target: str) -> None:
    (sql,) = asql.transpile(QUERIES[0], write=target)
    assert "UNPIVOT" in sql


# --- the name each row is given ------------------------------------------------


@pytest.mark.parametrize("written", ["Jan", "JAN", "jan", "`Jan`"])
def test_the_label_is_the_column_s_name_as_the_table_has_it(
    duck: duckdb.DuckDBPyConnection, lite: sqlite3.Connection, written: str
) -> None:
    """A native UNPIVOT gives the name the table has for the column, however
    the query spells it. So does the rewrite, from the schema."""
    query = f"from m unpivot {written}, feb into month, value select id, month, value"
    reference = _reference(duck, query)
    assert {row[1] for row in reference} == {"jan", "feb"}
    (sql,) = asql.transpile(query, write="sqlite", schema=SCHEMA)
    assert _same(lite.execute(sql).fetchall()) == reference


def test_the_label_follows_the_schema_s_spelling(lite: sqlite3.Connection) -> None:
    """A table whose columns are `Jan` and `FEB`: DuckDB's UNPIVOT names the
    rows so, however the query spells them."""
    spelled = {"tables": {"m": {"columns": ["id", "region", "Jan", "FEB", "mar"]}}}
    (sql,) = asql.transpile(
        "from m unpivot jan, feb into k, v select id, k, v where k = 'Jan'",
        write="sqlite",
        schema=spelled,
    )
    assert "'Jan'" in sql and "'FEB'" in sql and "'jan'" not in sql
    assert _same(lite.execute(sql).fetchall()) == [
        (1, "Jan", 10),
        (4, "Jan", 7),
        (5, "Jan", 0),
    ]


# --- a name the rows already have ----------------------------------------------

TAKEN = {"tables": {"m": {"columns": [*COLUMNS, "value", "Month"]}}}


@pytest.mark.parametrize(
    "target", [*WITHOUT_UNPIVOT, "duckdb", "snowflake", "bigquery"]
)
@pytest.mark.parametrize(
    ("into", "name"),
    [("label, value", "value"), ("month, v", "month"), ("x, x", "x"), ("id, v", "id")],
)
def test_a_name_the_rows_already_have_is_refused_on_every_target(
    target: str, into: str, name: str
) -> None:
    if target in ("clickhouse", "postgres", "snowflake") and name == "month":
        pytest.skip("`month` and a column spelled `Month` are two columns here")
    with pytest.raises(ASQLError) as refused:
        asql.transpile(
            f"from m unpivot jan, feb into {into}", write=target, schema=TAKEN
        )
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.code == "ERR-UNPIVOT-NAME-TAKEN"
    assert f"two columns named `{name}`" in diagnostic.message
    assert diagnostic.fix == f"Write another name for `{name}` after `into`."


@pytest.mark.parametrize("target", [*WITHOUT_UNPIVOT, "duckdb"])
def test_a_name_that_is_unpivoted_away_is_free(target: str) -> None:
    (sql,) = asql.transpile(
        "from m unpivot jan, value into label, value select id, label, value",
        write=target,
        schema=TAKEN,
    )
    sqlglot.parse_one(sql, read=target)


def test_a_quoted_string_is_no_column() -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile('from m unpivot "Jan Sales", feb into month, value')
    assert refused.value.code == "ERR-MISSING-NAME"
    assert refused.value.diagnostic.span.column == len("from m unpivot ") + 1
    (sql,) = asql.transpile("from m unpivot `Jan Sales`, feb into month, value")
    assert '"Jan Sales"' in sql
