"""One model of what a SELECT reads and returns (`asql/relations.py`).

Each case here was a place where two passes answered "what are this
relation's columns" or "are these two names the same" differently. They are
tested by running the SQL (compiled for PostgreSQL, which has no
`* EXCLUDE`, run on DuckDB, which reads the same text) over seeded rows.
"""

from __future__ import annotations

import datetime as dt
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.relations import fresh_name, same_name

SCHEMA: dict[str, t.Any] = {
    "tables": {"orders": {"columns": ["amount", "user_id", "created_at"]}}
}
SCHEMAS = pytest.mark.parametrize("schema", [None, SCHEMA], ids=["bare", "schema"])


def run(sql: str, *setup: str) -> tuple[list[str], list[tuple[t.Any, ...]]]:
    con = duckdb.connect()
    for statement in (
        "CREATE TABLE orders (amount INTEGER, user_id INTEGER, created_at DATE)",
        "INSERT INTO orders VALUES (5, 1, '2024-01-01'), (7, 1, '2024-01-03'), "
        "(2, 2, '2024-01-02')",
        *setup,
    ):
        con.execute(statement)
    cursor = con.execute(sql)
    return [each[0] for each in cursor.description], sorted(cursor.fetchall())


def compiled(query: str, schema: t.Any = None, write: str = "postgres") -> str:
    return asql.transpile(query, write=write, schema=schema)[0]


STASH = "from orders select amount as amt, user_id stash as {name} from big "


@SCHEMAS
def test_a_stage_is_read_by_its_name_in_any_case(schema: t.Any) -> None:
    """`stash as Big` then `from big`: one name on every target."""
    lower = run(compiled(STASH.format(name="big") + "except amt", schema))
    upper = run(compiled(STASH.format(name="Big") + "except amt", schema))
    assert lower == upper == (["user_id"], [(1,), (1,), (2,)])


@SCHEMAS
def test_rename_names_a_column_in_any_case(schema: t.Any) -> None:
    """`rename AMT as total` renames `amt`, with a schema or without."""
    names, rows = run(
        compiled(STASH.format(name="big") + "rename AMT as total", schema)
    )
    assert sorted(names) == ["total", "user_id"]
    assert sorted(dict(zip(names, row, strict=True))["total"] for row in rows) == [
        2,
        5,
        7,
    ]


RAW = (
    "CREATE SCHEMA raw",
    "CREATE TABLE raw.orders AS SELECT * FROM orders",
)


def test_a_table_under_a_schema_name_is_the_table_the_schema_has() -> None:
    """`raw.orders` with a schema that has `orders`: every pass that lists
    a table's columns finds it."""
    names, rows = run(compiled("from raw.orders except amount", SCHEMA), *RAW)
    assert names == ["user_id", "created_at"] and len(rows) == 3
    names, rows = run(
        compiled("from raw.orders per user_id first by -created_at", SCHEMA), *RAW
    )
    assert names == ["amount", "user_id", "created_at"]
    assert rows == [(2, 2, dt.date(2024, 1, 2)), (7, 1, dt.date(2024, 1, 3))]


SPINE = "from bounds group by spine(month(created_at)) (count(*) as n)"


def test_a_spine_over_a_table_named_like_its_helper() -> None:
    """A name the compiler makes up is no name of the query's."""
    _, rows = run(
        compiled(SPINE, write="duckdb"),
        "CREATE TABLE bounds AS SELECT * FROM orders UNION ALL "
        "SELECT 1, 1, DATE '2024-03-05'",
    )
    assert [row[-1] for row in rows] == [3, 0, 1]


@pytest.mark.parametrize("target", ["duckdb", "postgres", "redshift"])
def test_no_stage_the_compiler_names_is_a_table_it_reads(target: str) -> None:
    tree = sqlglot.parse_one(compiled(SPINE, write=target), read=target)
    stages = {cte.alias for cte in tree.find_all(exp.CTE)}
    assert "bounds" not in stages and len(stages) == 2


def test_a_spine_by_hours_fills_its_gaps() -> None:
    setup = (
        "CREATE TABLE ticks AS SELECT TIMESTAMP '2024-01-01 00:00:00' + "
        "INTERVAL (i) HOUR AS ts FROM (VALUES (0), (0), (3)) AS v(i)"
    )
    query = "from ticks group by spine(hour(ts)) (count(*) as n)"
    _, rows = run(compiled(query, write="duckdb"), setup)
    assert [row[-1] for row in rows] == [2, 0, 0, 1]


@pytest.mark.parametrize("unit", ["minute", "second"])
@pytest.mark.parametrize("target", ["duckdb", "postgres", "bigquery", "snowflake"])
def test_a_spine_by_a_unit_it_does_not_fill_is_refused(unit: str, target: str) -> None:
    """A spine of minutes returned the minutes that had rows, as the query
    without `spine` does: it is refused, and says which units are filled."""
    query = f"from ticks group by spine({unit}(ts)) (count(*) as n)"
    with pytest.raises(ASQLCompilationError) as refused:
        compiled(query, write=target)
    assert refused.value.code == "ERR-SPINE-UNIT"
    assert "hours" in str(refused.value)


def test_the_helper_of_a_spine_has_no_name_of_the_statement_in_any_case() -> None:
    """`spine(...) as D` over a table `d_spine`: the spine's stage is not
    `D_spine`, which DuckDB reads as the table."""
    query = "from d_spine group by spine(month(created_at)) as D (count(*) as n)"
    sql = compiled(query, write="duckdb")
    _, rows = run(
        sql,
        "CREATE TABLE d_spine AS SELECT * FROM orders UNION ALL "
        "SELECT 1, 1, DATE '2024-03-05'",
    )
    assert [row[-1] for row in rows] == [3, 0, 1]


def test_a_helper_is_not_named_as_a_table_or_a_column_of_the_schema() -> None:
    schema = {
        "tables": {
            "orders": {"columns": ["amount", "user_id", "created_at", "__asql_row"]},
            "bounds": {"columns": ["id"]},
            "m_spine": {"columns": ["id"]},
        }
    }
    query = "from orders group by spine(month(created_at)) as m (count(*) as n)"
    tree = sqlglot.parse_one(compiled(query, schema, write="duckdb"), read="duckdb")
    made = {cte.alias for cte in tree.find_all(exp.CTE)} | {
        alias.alias for alias in tree.find_all(exp.Alias)
    }
    assert not made & {"bounds", "m_spine", "__asql_row"}
    assert {"bounds_2", "m_spine_2", "__asql_row_2"} <= made


def test_fresh_name_knows_every_name_of_the_statement() -> None:
    tree = sqlglot.parse_one(
        'WITH "Bounds" AS (SELECT 1 AS x) SELECT t.x AS Helper FROM "Bounds" AS T'
    )
    assert fresh_name(tree, "bounds") == "bounds_2"  # a stage
    assert fresh_name(tree, "t") == "t_2"  # an alias of a table
    assert fresh_name(tree, "HELPER") == "HELPER_2"  # an alias of a column
    assert fresh_name(tree, "x") == "x_2"  # a column
    assert fresh_name(tree, "other") == "other"


# --- When two names are one ------------------------------------------------
# The pairs: unquoted in two cases, quoted in two cases, one name unquoted
# and quoted, and an unquoted name against each case quoted. Per target and
# kind, which of them are one name: what the database does, written out here
# and not computed from sqlglot's tables.
PAIRS = {
    "a/A": (("amt", False), ("AMT", False)),
    '"a"/"A"': (("amt", True), ("AMT", True)),
    'a/"a"': (("amt", False), ("amt", True)),
    'a/"A"': (("amt", False), ("AMT", True)),
}
_NO_CASE = {"a/A", '"a"/"A"', 'a/"a"', 'a/"A"'}
_LOWER = {"a/A", 'a/"a"'}
_UPPER = {"a/A", 'a/"A"'}
_AS_WRITTEN = {'a/"a"'}
RULES: dict[str, dict[str, set[str]]] = {
    "postgres": {"table": _LOWER, "column": _LOWER},
    "snowflake": {"table": _UPPER, "column": _UPPER},
    "oracle": {"table": _UPPER, "column": _UPPER},
    "duckdb": {"table": _NO_CASE, "column": _NO_CASE},
    "sqlite": {"table": _NO_CASE, "column": _NO_CASE},
    "tsql": {"table": _NO_CASE, "column": _NO_CASE},
    "trino": {"table": _NO_CASE, "column": _NO_CASE},
    "spark": {"table": _NO_CASE, "column": _NO_CASE},
    "databricks": {"table": _NO_CASE, "column": _NO_CASE},
    "redshift": {"table": _NO_CASE, "column": _NO_CASE},
    "bigquery": {"table": _NO_CASE, "column": _NO_CASE},
    # MySQL keeps the case of a table's name (on a case-sensitive file
    # system) and reads a column or an alias without it.
    "mysql": {"table": _AS_WRITTEN, "column": _NO_CASE},
    "clickhouse": {"table": _AS_WRITTEN, "column": _AS_WRITTEN},
}


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("kind", ["table", "column"])
@pytest.mark.parametrize("target", RULES)
def test_two_names_are_one_as_the_target_reads_them(
    target: str, kind: t.Any, pair: str
) -> None:
    one, other = (
        exp.to_identifier(name, quoted=quoted) for name, quoted in PAIRS[pair]
    )
    assert same_name(one, other, target, kind) is (pair in RULES[target][kind])
    # A column, a table or an alias stands for its name.
    held = exp.alias_(exp.column("x"), other.copy())
    assert same_name(one, held, target, kind) is (pair in RULES[target][kind])


@pytest.mark.parametrize("pair", PAIRS)
def test_two_names_before_a_target_is_chosen(pair: str) -> None:
    one, other = (
        exp.to_identifier(name, quoted=quoted) for name, quoted in PAIRS[pair]
    )
    assert same_name(one, other) is (pair == "a/A")


ALIASED = "from t order by amt select -amt as AMT"


@pytest.mark.parametrize("target", ["mysql", "duckdb", "postgres", "bigquery"])
def test_an_order_before_an_alias_of_another_case_reads_the_column(
    target: str,
) -> None:
    """`AMT` is `amt` to an ORDER BY on these targets: the key written
    before the projection names the table's column, not the alias."""
    tree = sqlglot.parse_one(compiled(ALIASED, write=target), read=target)
    (key,) = tree.args["order"].expressions
    assert key.this.sql() == "t.amt"


def test_an_order_before_an_alias_of_another_case_sorts_by_the_column() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1), (3), (2)) AS v(amt)")
    assert con.execute(compiled(ALIASED, write="duckdb")).fetchall() == [
        (-1,),
        (-2,),
        (-3,),
    ]


def test_a_star_modifier_names_a_column_as_the_target_reads_it() -> None:
    """Oracle reads `amount` as `AMOUNT`, which is how its schema has the
    column: `except amount` leaves it out (it was returned)."""
    tree = sqlglot.parse_one(
        compiled("from orders except amount", SCHEMA, write="oracle"), read="oracle"
    )
    assert [each.alias_or_name for each in tree.expressions] == [
        "USER_ID",
        "CREATED_AT",
    ]


def test_a_dotted_table_is_not_one_of_two_the_schema_has_by_that_name() -> None:
    schema = {
        "tables": {
            **SCHEMA["tables"],
            "old.orders": {"columns": ["amount"]},
        }
    }
    with pytest.raises(ASQLDialectError) as refused:
        compiled("from raw.orders per user_id first by -created_at", schema)
    assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
    names, _ = run(
        compiled("from old.orders per amount first by -amount", schema),
        "CREATE SCHEMA old",
        "CREATE TABLE old.orders AS SELECT amount FROM orders",
    )
    assert names == ["amount"]
