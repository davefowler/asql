"""A query compiles to SQL with ASQL's meaning, or is refused with a code.

Each case here was once read as something else and emitted: a spelling the
reference describes and the compiler does not have, or one a reader would
try. A refusal names its code and the query its fix tells the user to write,
which is compiled; a case that compiles is run on DuckDB and its rows
compared.
"""

from __future__ import annotations

import duckdb
import pytest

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
        "from orders group by region (sum(amount) as revenue) stash as by_region "
        "order by -revenue limit 2; from by_region select region",
        "ERR-NOT-IMPLEMENTED",
        "from orders group by region (sum(amount) as revenue) stash as by_region "
        "from by_region select region",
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


def test_the_other_reading_of_a_key_before_a_parenthesis_compiles() -> None:
    # `region (nosuch(amount))`: the fix offers both readings.
    call = asql.transpile("from orders group by region(product(amount)) as k")[0]
    assert "REGION(PRODUCT(amount)) AS k" in call


# id -> (query, the query that is known to mean the same)
MEANS: dict[str, tuple[str, str]] = {
    "is a value is equality": (
        "from orders where status is 'active' select id order by id",
        "from orders where status = 'active' select id order by id",
    ),
    "is not a value": (
        "from orders where status is not 'active' select id order by id",
        "from orders where status != 'active' select id order by id",
    ),
    "is a number": (
        "from orders where amount is 10 select id",
        "from orders where amount = 10 select id",
    ),
    "is null stays is null": (
        "from orders where status is null select id",
        "select id from orders where status is null",
    ),
    "is not null": (
        "from orders where region is not null select id order by id",
        "select id from orders where not region is null order by id",
    ),
    "is in a when": (
        "from orders select id, when status is 'active' then 1 otherwise 0 as a "
        "order by id",
        "from orders select id, when status = 'active' then 1 otherwise 0 as a "
        "order by id",
    ),
    "limit skip, count": (
        "from orders order by id limit 1, 2",
        "from orders order by id limit 2 offset 1",
    ),
    "limit skip, count after an offset": (
        "from orders order by id offset 1 limit 1, 2",
        "from orders order by id offset 2 limit 2",
    ),
    "arg_min outside a group is one row": (
        "from orders select arg_min(id, amount) as low, arg_max(id, amount) as top",
        "select 6 as low, 5 as top",
    ),
    "arg_max over a partition": (
        "from orders select id, arg_max(id, amount) over (partition by user_id) "
        "as top order by id",
        "select * from (values (1, 2), (2, 2), (3, 4), (4, 4), (5, 5), (6, 5))",
    ),
    "an unknown function inside an aggregate is the database's": (
        "from orders group by region (sum(abs(amount)) as total) order by region",
        "select region, sum(amount) as total from orders group by region "
        "order by region",
    ),
    "a key in parentheses": (
        "from orders group by (amount + 1) select 1 as one order by 1 limit 1",
        "select 1 as one",
    ),
}


@pytest.mark.parametrize("case", MEANS)
def test_means(case: str, db: duckdb.DuckDBPyConnection) -> None:
    query, same = MEANS[case]
    assert _rows(db, query) == _rows(db, same)


@pytest.mark.parametrize("target", ["duckdb", "postgres", "sqlite", "snowflake"])
def test_limit_skip_is_written_as_offset_on_every_target(target: str) -> None:
    sql = asql.transpile("from orders limit 5, 10", write=target)[0]
    assert sql.endswith("LIMIT 10 OFFSET 5"), sql


# -- with a schema ---------------------------------------------------------------

SCHEMA = {
    "tables": {
        "orders": {
            "columns": {
                "id": "INT",
                "user_id": "INT",
                "amount": "INT",
                "status": "TEXT",
                "region": "TEXT",
                "d": "DATE",
            }
        },
        "users": {"columns": {"id": "INT", "name": "TEXT", "country": "TEXT"}},
    }
}

# id -> (query, code, what the fix names, the query the fix says to write)
UNKNOWN: dict[str, tuple[str, str, str, str]] = {
    "a misspelt table": (
        "from ordrs select id",
        "ERR-UNKNOWN-TABLE",
        "`orders`",
        "from orders select id",
    ),
    "a singular table": (
        "from user select name",
        "ERR-UNKNOWN-TABLE",
        "`users`",
        "from users select name",
    ),
    "a misspelt joined table": (
        "from orders & usrs on orders.user_id = usrs.id select orders.id",
        "ERR-UNKNOWN-TABLE",
        "`users`",
        "from orders & users on orders.user_id = users.id select orders.id",
    ),
    "a misspelt column": (
        "from orders select amont",
        "ERR-UNKNOWN-COLUMN",
        "`amount`",
        "from orders select amount",
    ),
    "a misspelt column in a filter": (
        "from orders where staus = 'active' select id",
        "ERR-UNKNOWN-COLUMN",
        "`status`",
        "from orders where status = 'active' select id",
    ),
    "a column of another table": (
        "from orders group by country (sum(amount) as total)",
        "ERR-UNKNOWN-COLUMN",
        "join that table",
        "from orders & users group by users.country (sum(amount) as total)",
    ),
    "a qualified column the table lacks": (
        "from orders & users select orders.name",
        "ERR-UNKNOWN-COLUMN",
        "`orders`",
        "from orders & users select users.name",
    ),
    "a singular table name before a column": (
        "from users select user.name",
        "ERR-UNKNOWN-COLUMN",
        "`users.name`",
        "from users select users.name",
    ),
    "a column reached through a foreign key": (
        "from orders select orders.user.name",
        "ERR-UNKNOWN-COLUMN",
        "join that table",
        "from orders & users select users.name",
    ),
}


@pytest.mark.parametrize("case", UNKNOWN)
def test_a_name_the_schema_lacks_is_refused(case: str) -> None:
    query, code, named, fixed = UNKNOWN[case]
    with pytest.raises(ASQLError) as refused:
        asql.transpile(query, write="duckdb", schema=SCHEMA, infer_join_keys=True)
    assert refused.value.code == code, str(refused.value)
    assert named in str(refused.value)
    assert asql.transpile(fixed, write="duckdb", schema=SCHEMA, infer_join_keys=True)
    # Without a schema it is not known.
    assert asql.transpile(query, write="duckdb", infer_join_keys=True)


# What the schema does not decide is left to the database.
NOT_KNOWN_TO_BE_WRONG = [
    "from events select anything",  # a table it does not list, near none
    "from orders group by region (sum(amount) as total) where total > 5",
    "from orders select amount * 2 as double order by double",
    "from orders stash as s select id, amount as a where a > 1",
    "from (from orders select id as k) select k",
    "from orders where id in (from users select id) select amount",
    "from users select id, (from orders where orders.user_id = users.id select sum(amount)) as t",
    "from orders & users select orders.id, users.name, country",
    "from orders as o select o.id, o.amount",
    "from orders select count(distinct orders) as n",
    "from orders select list_transform([1, 2], x -> x + amount) as l",
    "from orders pivot sum(amount) by status values ('active', 'closed')",
    "from orders unpivot id, amount into k, v select k, v",
    "from orders group by month(d) (sum(amount) as total) order by month_d",
    "from orders per user_id first by -amount",
    "SELECT *, ROW_NUMBER() OVER w AS n FROM orders WINDOW w AS (PARTITION BY region)",
    "SELECT o.id, x.v FROM orders AS o, UNNEST([1, 2]) AS x(v)",
]


@pytest.mark.parametrize("query", NOT_KNOWN_TO_BE_WRONG)
def test_what_the_schema_does_not_decide_compiles(query: str) -> None:
    assert asql.transpile(query, write="duckdb", schema=SCHEMA, infer_join_keys=True)


# -- crashes -----------------------------------------------------------------------


def test_a_text_operator_after_unpivot_compiles_with_typed_columns() -> None:
    (sql,) = asql.transpile(
        "from orders unpivot status, region into k, v where v contains 'e'",
        write="duckdb",
        schema=SCHEMA,
    )
    assert "UNPIVOT" in sql


def test_an_aliased_week_spine_runs(db: duckdb.DuckDBPyConnection) -> None:
    rows = _rows(db, "from orders spine by week(d) as w (sum(amount) ?? 0 as total)")
    assert len(rows) == 6 and sum(row[-1] for row in rows) == 150


# -- SQL read through another database's dialect -----------------------------------

# (SQL, the dialect it is read with, the code it is refused with)
SQL_REFUSED = [
    ("SELECT a / b AS r FROM t", "postgres", "ERR-NO-ASQL-SPELLING"),
    ("SELECT a / b AS r FROM t", "sqlite", "ERR-NO-ASQL-SPELLING"),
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


# (SQL, the dialect on both sides): the division it was, when read back.
SQL_KEEPS_ITS_DIVISION = [
    ("SELECT CAST(a AS DOUBLE PRECISION) / b AS r FROM t", "postgres"),
    ("SELECT a / 2.0 AS r FROM t", "postgres"),
    ("SELECT CAST(a AS INT) / CAST(b AS INT) AS r FROM t", "postgres"),
    ("SELECT a / b AS r FROM t", "duckdb"),
    ("SELECT a // b AS r FROM t", "duckdb"),
    ("SELECT a / b AS r FROM t", "mysql"),
    ("SELECT a[OFFSET(0)] AS r FROM t", "bigquery"),
    ("SELECT a[1] AS r FROM t", "postgres"),
]


@pytest.mark.parametrize(("sql", "dialect"), SQL_KEEPS_ITS_DIVISION)
def test_sql_read_and_written_back_divides_as_it_did(sql: str, dialect: str) -> None:
    import sqlglot

    (written,) = asql.transpile(sql, read=dialect, write="asql")
    (back,) = asql.transpile(written, write=dialect)
    con = duckdb.connect()
    con.execute("create table t (a int, b int)")
    con.execute("insert into t values (7, 2), (-7, 2), (6, 3)")
    if "[" in sql:
        assert sqlglot.parse_one(back, read=dialect) == sqlglot.parse_one(
            sql, read=dialect
        )
        return
    as_duckdb = [
        sqlglot.transpile(s, read=dialect, write="duckdb")[0] for s in (sql, back)
    ]
    assert con.execute(as_duckdb[0]).fetchall() == con.execute(as_duckdb[1]).fetchall()
