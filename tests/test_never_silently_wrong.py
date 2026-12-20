"""A query compiles to SQL with ASQL's meaning, or is refused with a code.

Each case here was once read as something else and emitted: a spelling the
reference describes and the compiler does not have, or one a reader would
try. A refusal names its code and the query its fix tells the user to write,
which is compiled; a case that compiles is run on DuckDB and its rows
compared.
"""

from __future__ import annotations

import sqlite3

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError

SEED = """
create table orders (id int, user_id int, amount int, status text, region text, d date);
insert into orders values
  (1, 1, 10, 'active', 'eu', '2024-01-01'), (2, 1, 20, 'closed', 'eu', '2024-01-08'),
  (3, 2, 30, 'active', 'us', '2024-01-15'), (4, 2, 40, null, 'us', '2024-01-22'),
  (5, 3, 50, 'active', null, '2024-01-29'), (6, 3, 0, 'closed', 'eu', '2024-02-05');
create table users (id int, name text, country text);
insert into users values (1, 'ann', 'fr'), (2, 'bob', 'us'), (3, 'cy', 'us');
"""

# id -> (query, the code it is refused with, the query the fix says to write)
REFUSED: dict[str, tuple[str, str, str]] = {
    "ampersand between conditions": (
        "from orders where amount > 10 & id > 1",
        "ERR-COMPARISON-CHAIN",
        "from orders where amount > 10 and id > 1",
    ),
    "a comparison of a comparison": (
        "from orders where 1 < id < 4",
        "ERR-COMPARISON-CHAIN",
        "from orders where 1 < id and id < 4",
    ),
    "a comparison compared with true": (
        "from orders where amount > 10 == true",
        "ERR-COMPARISON-CHAIN",
        "from orders where (amount > 10) == true",
    ),
    "rollup as a group key": (
        "from orders group by rollup(region, status) ( # as n )",
        "ERR-NOT-IMPLEMENTED",
        "select region, status, count(*) as n from orders "
        "group by rollup (region, status)",
    ),
    "cube as a group key": (
        "from orders group by region, cube(status) ( # as n )",
        "ERR-NOT-IMPLEMENTED",
        "select region, status, count(*) as n from orders "
        "group by region, cube (status)",
    ),
    "rollup without a block": (
        "from orders group by rollup(region)",
        "ERR-NOT-IMPLEMENTED",
        "select region from orders group by rollup (region)",
    ),
    "pivot without values": (
        "from orders pivot sum(amount) by status",
        "ERR-NOT-IMPLEMENTED",
        "from orders pivot sum(amount) by status values ('active', 'closed')",
    ),
    "guarantee in a spine": (
        "from orders spine by guarantee(status, ['active', 'closed']) ( # as n )",
        "ERR-NOT-IMPLEMENTED",
        "from orders spine by status ( # as n )",
    ),
    "a stash read after a semicolon": (
        "from orders group by region (sum(amount) as revenue) stash as by_region; "
        "from by_region select region",
        "ERR-NOT-IMPLEMENTED",
        "from orders group by region (sum(amount) as revenue) stash as by_region "
        "from by_region select region",
    ),
    "a stash read after a semicolon and more steps": (
        "from orders group by region (sum(amount) as revenue) stash as by_region "
        "order by -revenue limit 2; from by_region select region",
        "ERR-NOT-IMPLEMENTED",
        # What followed the stash has to go, or come before it.
        "from orders group by region (sum(amount) as revenue) stash as by_region "
        "from by_region select region",
    ),
    "a list in parentheses after an expression": (
        "from orders select amount + 1 (id, status)",
        "ERR-UNEXPECTED-TOKEN",
        "from orders select amount + 1, id, status",
    ),
    "a list in parentheses after a call": (
        "from orders select abs(amount) (id, status)",
        "ERR-UNEXPECTED-TOKEN",
        "from orders select abs(amount), id, status",
    ),
    "a row of keys": (
        "from orders group by (region, status) (sum(amount) as total)",
        "ERR-MISSING-EXPRESSION",
        "from orders group by region, status (sum(amount) as total)",
    ),
    "a row among the keys": (
        "from orders group by id, (region, status)",
        "ERR-MISSING-EXPRESSION",
        "from orders group by id, region, status",
    ),
    "a row as a spine key": (
        "from orders spine by (region, status) (# as n)",
        "ERR-MISSING-EXPRESSION",
        "from orders spine by region, status (# as n)",
    ),
    "arg_max with no group and no over": (
        "from orders select arg_max(id, amount) as top",
        "ERR-PICK-OUTSIDE-GROUP",
        "from orders group by region (arg_max(id, amount) as top)",
    ),
    "stash as the first word": (
        "stash as x",
        "ERR-NOT-A-QUERY",
        "from orders stash as x",
    ),
    "an expression alone": (
        "month(d)",
        "ERR-NOT-A-QUERY",
        "from orders select month(d)",
    ),
    "two stashes of one name": (
        "from orders stash as s where amount > 10 stash as s",
        "ERR-STASH-NAME-TAKEN",
        "from orders stash as s where amount > 10 stash as s2",
    ),
    "a stash named as a `with` CTE": (
        "with s as (from users) from orders stash as s select id",
        "ERR-STASH-NAME-TAKEN",
        "with s as (from users) from orders stash as s2 select id",
    ),
    "set dialect": (
        "SET dialect = 'postgres'; from orders select id",
        "ERR-NOT-IMPLEMENTED",
        "SET extend_dialect = 'postgres'; from orders select id",
    ),
    "a key and a block, or a call": (
        "from orders group by region (product(amount))",
        "ERR-GROUP-KEY-OR-CALL",
        "from orders group by region (product(amount) as total)",
    ),
}


@pytest.fixture(scope="module")
def db() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect()
    connection.execute(SEED)
    return connection


def _rows(db: duckdb.DuckDBPyConnection, query: str, **settings: object) -> list[tuple]:
    rows: list[tuple] = []
    for sql in asql.transpile(query, write="duckdb", **settings):  # type: ignore[arg-type]
        rows = db.execute(sql).fetchall()
    return rows


@pytest.mark.parametrize("case", REFUSED)
def test_refused_with_a_code_whose_fix_compiles(
    case: str, db: duckdb.DuckDBPyConnection
) -> None:
    query, code, fix = REFUSED[case]
    with pytest.raises(ASQLError) as refusal:
        asql.transpile(query, write="duckdb")
    assert refusal.value.code == code, str(refusal.value)
    _rows(db, fix)


def test_a_refusal_whose_fix_is_prose_names_no_query() -> None:
    """`stash as x` alone: no one rewrite is what was meant."""
    with pytest.raises(ASQLError) as refusal:
        asql.transpile("stash as x")
    fix = refusal.value.diagnostic.fix  # type: ignore[union-attr]
    assert fix and "`from <table>`" in fix and "stash" not in fix


def test_both_forms_the_fix_for_a_bare_arg_max_offers_run(
    db: duckdb.DuckDBPyConnection,
) -> None:
    with pytest.raises(ASQLError) as refusal:
        asql.transpile("from orders select arg_max(id, amount) as top")
    fix = refusal.value.diagnostic.fix  # type: ignore[union-attr]
    assert fix is not None
    block = "group by <key> (arg_max(id, amount) as <name>)"
    window = "arg_max(id, amount) over (partition by <key>)"
    assert f"`{block}`" in fix and f"`{window}`" in fix
    fill = {"<key>": "user_id", "<name>": "top"}
    for text, value in fill.items():
        block, window = block.replace(text, value), window.replace(text, value)
    assert sorted(_rows(db, f"from orders {block}")) == [(1, 2), (2, 4), (3, 5)]
    assert sorted(_rows(db, f"from orders select id, {window} as top")) == [
        (1, 2),
        (2, 2),
        (3, 4),
        (4, 4),
        (5, 5),
        (6, 5),
    ]


def test_the_other_reading_of_a_key_before_a_parenthesis_compiles() -> None:
    # `region (nosuch(amount))`: the fix offers both readings.
    call = asql.transpile("from orders group by region(product(amount)) as k")[0]
    key = sqlglot.parse_one(call, read="duckdb").selects[0]
    assert key.alias == "k" and isinstance(key.this, exp.Anonymous)
    assert key.this.name.upper() == "REGION"


# id -> (query, the query that is known to mean the same)
MEANS: dict[str, tuple[str, str]] = {
    "is a value is equality": (
        "from orders where status is 'active' select id",
        "from orders where status = 'active' select id",
    ),
    "is not a value is not-equal, which no null is": (
        "from orders where status is not 'active' select id",
        "select * from (values (2), (6))",
    ),
    "is a number": (
        "from orders where amount is 10 select id",
        "from orders where amount = 10 select id",
    ),
    "is null stays is null": (
        "from orders where status is null select id",
        "select 4",
    ),
    "is not null": (
        "from orders where region is not null select id",
        "select id from orders where id <> 5",
    ),
    "is in a when": (
        "from orders select id, when status is 'active' then 1 otherwise 0 as a",
        "from orders select id, when status = 'active' then 1 otherwise 0 as a",
    ),
    "limit skip, count": (
        "from orders order by id limit 1, 2 select id",
        "select * from (values (2), (3))",
    ),
    "limit skip, count after an offset": (
        "from orders order by id offset 1 limit 1, 2 select id",
        "select * from (values (3), (4))",
    ),
    "arg_max over a partition": (
        "from orders select id, arg_max(id, amount) over (partition by user_id) as top",
        "select * from (values (1, 2), (2, 2), (3, 4), (4, 4), (5, 5), (6, 5))",
    ),
    "an unknown function inside an aggregate is the database's": (
        "from orders group by region (sum(abs(amount)) as total)",
        "select region, sum(amount) as total from orders group by region",
    ),
    "a key in parentheses": (
        "from orders group by (amount % 20)",
        "select * from (values (0), (10))",
    ),
    "a key in parentheses with a block": (
        "from orders group by (amount % 20) (# as n)",
        "select * from (values (0, 3), (10, 3))",
    ),
    "a key in parentheses after another": (
        "from orders group by user_id, (amount % 20) (# as n)",
        "select * from (values (1, 10, 1), (1, 0, 1), (2, 10, 1), (2, 0, 1), "
        "(3, 10, 1), (3, 0, 1))",
    ),
    "a key in parentheses after another, and no block": (
        "from orders group by user_id, (amount % 20)",
        "select * from (values (1, 10), (1, 0), (2, 10), (2, 0), (3, 10), (3, 0))",
    ),
}


@pytest.mark.parametrize("case", MEANS)
def test_means(case: str, db: duckdb.DuckDBPyConnection) -> None:
    query, same = MEANS[case]
    assert sorted(_rows(db, query), key=repr) == sorted(_rows(db, same), key=repr)


@pytest.mark.parametrize("target", ["duckdb", "sqlite"])
def test_is_not_a_value_leaves_out_the_null_row_on_every_database(target: str) -> None:
    """`status is not 'active'` is SQL's `<>`. SQLite's own `IS NOT`, which
    the text once reached it as, is true for a null."""
    (sql,) = asql.transpile(
        "from orders where status is not 'active' select id order by id", write=target
    )
    connection = sqlite3.connect(":memory:") if target == "sqlite" else duckdb.connect()
    for statement in SEED.split(";"):
        if statement.strip():
            connection.execute(statement)
    assert [row[0] for row in connection.execute(sql).fetchall()] == [2, 6]


@pytest.mark.parametrize("target", ["duckdb", "postgres", "sqlite", "snowflake"])
def test_limit_skip_is_written_as_offset_on_every_target(target: str) -> None:
    sql = asql.transpile("from orders limit 5, 10", write=target)[0]
    tree = sqlglot.parse_one(sql, read=target)
    assert tree.args["limit"].expression.sql() == "10"
    assert tree.args["offset"].expression.sql() == "5"


# -- crashes -----------------------------------------------------------------------

SCHEMA = {
    "tables": {
        "orders": {
            "columns": {
                "id": "INT",
                "amount": "INT",
                "status": "TEXT",
                "region": "TEXT",
            }
        }
    }
}


def test_a_text_operator_after_unpivot_compiles_with_typed_columns() -> None:
    (sql,) = asql.transpile(
        "from orders unpivot status, region into k, v where v contains 'e'",
        write="duckdb",
        schema=SCHEMA,
    )
    pivot = sqlglot.parse_one(sql, read="duckdb").find(exp.Pivot)
    assert pivot is not None and pivot.args.get("unpivot")


def test_an_aliased_week_spine_runs(db: duckdb.DuckDBPyConnection) -> None:
    rows = _rows(db, "from orders spine by week(d) as w (sum(amount) ?? 0 as total)")
    assert len(rows) == 6 and sum(row[-1] for row in rows) == 150


# -- SQL read through another database's dialect -----------------------------------

# (SQL, the dialect it is read with, the code it is refused with)
SQL_REFUSED = [
    ("SELECT a[SAFE_OFFSET(0)] AS r FROM t", "bigquery", "ERR-SQL-SAFE-FUNCTION"),
    ("SELECT a[SAFE_ORDINAL(1)] AS r FROM t", "bigquery", "ERR-SQL-SAFE-FUNCTION"),
    ("SELECT j[0] AS r FROM t", "postgres", "ERR-NO-ASQL-SPELLING"),
]


@pytest.mark.parametrize(("sql", "dialect", "code"), SQL_REFUSED)
def test_sql_asql_would_mean_otherwise_is_refused(
    sql: str, dialect: str, code: str
) -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile(sql, read=dialect, write="asql")
    assert refused.value.code == code, str(refused.value)
