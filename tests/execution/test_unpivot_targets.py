"""`unpivot` returns the rows a database's own UNPIVOT returns.

It is one query on every target: the rows joined with the list of names, the
value picked by a CASE. Here it is held against DuckDB's own `UNPIVOT`, which
ASQL does not write: for columns the query spells as the table does, the
rows are the same, NULLs dropped included. On SQLite they are run; for the
other targets the SQL is re-read by sqlglot and run on DuckDB. The grid of
source kinds, schemas and targets is `test_unpivot_grid.py`.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.dialect import ASQL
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
# Targets that list the columns the step keeps, and so need to know them.
WITHOUT_UNPIVOT = ["postgres", "mysql", "sqlite", "clickhouse", "trino", "starrocks"]
EVERY = [*WITHOUT_UNPIVOT, "duckdb", "snowflake", "bigquery", "redshift", "spark"]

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
    """What DuckDB's own UNPIVOT returns: the query as parsed, written for
    DuckDB without the compile passes."""
    sql = sqlglot.parse_one(query, read=ASQL).sql("duckdb")
    assert "UNPIVOT" in sql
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


@pytest.mark.parametrize("target", EVERY)
@pytest.mark.parametrize("query", QUERIES)
def test_the_sql_of_every_target_means_the_same(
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
    reference = sqlglot.parse_one(QUERIES[0], read=ASQL).sql("duckdb")
    (sql,) = asql.transpile(QUERIES[0], write="sqlite", schema=SCHEMA)
    expected = [column[0] for column in duck.execute(reference).description]
    assert expected == ["id", "region", "month", "value"]
    assert [column[0] for column in lite.execute(sql).description] == expected


@pytest.mark.parametrize("target", ["postgres", "mysql", "sqlite", "trino"])
@pytest.mark.parametrize("query", [QUERIES[0], QUERIES[3]])
def test_a_target_that_lists_the_columns_needs_to_know_them(
    target: str, query: str
) -> None:
    """The step returns every column but the unpivoted ones. A target with
    no `* EXCLUDE` has them listed, from the schema or a step that names
    them; with neither the step is refused, by the code of every `*` less
    some columns."""
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
    assert "`unpivot` returns every column but the unpivoted ones" in diagnostic.message
    assert diagnostic.fix == "Pass `schema=`, or list the columns in `select`."
    assert asql.transpile(query, write=target, schema=SCHEMA)
    (sql,) = asql.transpile(
        "from m select id, jan, feb, mar unpivot jan, feb, mar into month, value",
        write=target,
    )
    assert " EXCEPT " not in sql and " EXCLUDE " not in sql


@pytest.mark.parametrize("target", ["duckdb", "snowflake", "bigquery"])
@pytest.mark.parametrize("query", QUERIES)
def test_a_target_with_star_exclude_needs_no_schema(target: str, query: str) -> None:
    (sql,) = asql.transpile(query, write=target)
    sqlglot.parse_one(sql, read=target)


@pytest.mark.parametrize("target", EVERY)
def test_no_target_gets_its_own_unpivot(target: str) -> None:
    """A database's UNPIVOT names the rows as its catalog spells the
    column, which is another on each. The one query names them as written."""
    (sql,) = asql.transpile(QUERIES[0], write=target, schema=SCHEMA)
    assert "UNPIVOT(" not in sql.upper() and " UNPIVOT " not in sql.upper()


# --- the name each row is given ------------------------------------------------


@pytest.mark.parametrize("target", ["duckdb", "sqlite"])
@pytest.mark.parametrize(
    ("written", "label"),
    [("Jan", "Jan"), ("JAN", "JAN"), ("jan", "jan"), ("`Jan`", "Jan")],
)
def test_the_label_is_the_name_as_the_query_wrote_it(
    duck: duckdb.DuckDBPyConnection,
    lite: sqlite3.Connection,
    target: str,
    written: str,
    label: str,
) -> None:
    """Whatever the table calls the column (`jan` here), and with or
    without a schema."""
    query = f"from m unpivot {written}, feb into month, value select id, month, value"
    for schema in (SCHEMA, None) if target == "duckdb" else (SCHEMA,):
        (sql,) = asql.transpile(query, write=target, schema=schema)
        rows = (duck if target == "duckdb" else lite).execute(sql).fetchall()
        assert {row[1] for row in rows} == {label, "feb"}
        assert (1, label, 10) in rows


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


def test_what_follows_the_unpivot_reads_its_rows() -> None:
    """`explode` after `unpivot` is a join on the table the UNPIVOT was on.
    It stays outside the query the unpivot is written as, and so returns
    its column."""
    con = duckdb.connect()
    con.execute("create table w as select 1 as id, 5 as jan, 6 as feb, [7, 8] as tags")
    (sql,) = asql.transpile(
        "from w unpivot jan, feb into month, value explode tags as tag"
    )
    result = con.execute(sql)
    assert [column[0] for column in result.description][-3:] == [
        "month",
        "value",
        "tag",
    ]
    assert len(result.fetchall()) == 4
