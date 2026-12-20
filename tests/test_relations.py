"""One model of what a SELECT reads and returns (`asql/relations.py`).

Three kinds of case: places where two passes answered "what are this
relation's columns" or "are these two names the same" differently, each
fixed by the model; the rules of the model itself (when two names are one,
which table of a schema a name is, what a made-up name avoids); and what
was right before and has to stay (an hour spine, an unquoted alias in
another case). SQL is run on DuckDB over seeded rows, or its tree is read.
"""

from __future__ import annotations

import datetime as dt
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from asql.errors import ASQLCompilationError, ASQLDialectError, ASQLError
from asql.relations import fresh_name, same_name, table_in
from asql.schema import Schema
from tests.conftest import compile_, tree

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
    return compile_(query, write, schema=schema)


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
    parsed = tree(compiled(SPINE, write=target), target)
    stages = {cte.alias for cte in parsed.find_all(exp.CTE)}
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
QUOTED = "from t order by `amt` select -amt as `AMT`"


@pytest.mark.parametrize("target", ["mysql", "duckdb", "postgres", "bigquery"])
def test_an_order_before_an_alias_of_another_case_reads_the_column(
    target: str,
) -> None:
    """`AMT` is `amt` to an ORDER BY on these targets: the key written
    before the projection names the table's column, not the alias."""
    (key,) = tree(compiled(ALIASED, write=target), target).args["order"].expressions
    assert key.this.sql() == "t.amt"


@pytest.mark.parametrize(
    "target", ["trino", "presto", "athena", "spark", "databricks", "redshift", "duckdb"]
)
def test_an_order_before_a_quoted_alias_of_another_case_reads_the_column(
    target: str,
) -> None:
    """These read a quoted name without its case too: `"amt"` after `-amt
    AS "AMT"` would be the alias, and the rows would come back reversed."""
    (key,) = tree(compiled(QUOTED, write=target), target).args["order"].expressions
    assert isinstance(key.this, exp.Column) and key.this.table == "t"
    assert key.this.name == "amt"


@pytest.mark.parametrize("target", ["postgres", "snowflake", "oracle", "clickhouse"])
def test_a_quoted_alias_of_another_case_is_another_name_where_case_is_kept(
    target: str,
) -> None:
    """`"AMT"` is not `"amt"` there: the key reads the column, `"amt"`. (The
    order is written where the pipeline is lowered, before a target is
    known, so the key has its table there too, which means the same.)"""
    (key,) = tree(compiled(QUOTED, write=target), target).args["order"].expressions
    assert isinstance(key.this, exp.Column) and key.this.name == "amt"
    assert key.this.table in ("", "t")


@pytest.mark.parametrize("query", [ALIASED, QUOTED])
def test_an_order_before_an_alias_of_another_case_sorts_by_the_column(
    query: str,
) -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1), (3), (2)) AS v(amt)")
    assert con.execute(compiled(query, write="duckdb")).fetchall() == [
        (-1,),
        (-2,),
        (-3,),
    ]


# --- Which table of the schema a name is ------------------------------------
ORDERS = {"tables": {"orders": {"columns": ["id", "amount"]}}}


@pytest.mark.parametrize(
    ("target", "found"),
    [
        ("mysql", False),
        ("clickhouse", False),
        ("postgres", True),
        ("sqlite", True),
        ("duckdb", True),
        ("snowflake", True),
        (None, True),
    ],
)
def test_a_table_is_the_schema_s_as_the_target_reads_table_names(
    target: str | None, found: bool
) -> None:
    """`Orders` is the schema's `orders` where the target reads the two as
    one name; MySQL and ClickHouse keep the case of a table's name."""
    schema = Schema.from_dict(ORDERS)
    assert (table_in(schema, exp.to_table("Orders"), target) is not None) is found
    assert table_in(schema, exp.to_table("orders"), target) is not None


def test_a_schema_spells_a_table_as_the_database_has_it() -> None:
    """The schema's `Orders` is the query's `Orders` on MySQL, and not its
    `orders`; on PostgreSQL it is `"Orders"` and (created unquoted) `orders`."""
    schema = Schema.from_dict({"tables": {"Orders": {"columns": ["id"]}}})
    quoted = exp.Table(this=exp.to_identifier("Orders", quoted=True))
    assert table_in(schema, exp.to_table("Orders"), "mysql") is not None
    assert table_in(schema, exp.to_table("orders"), "mysql") is None
    assert table_in(schema, quoted, "postgres") is not None
    assert table_in(schema, exp.to_table("orders"), "postgres") is not None
    assert table_in(Schema.from_dict(ORDERS), quoted, "postgres") is None


@pytest.mark.parametrize("target", ["mysql", "sqlite"])
def test_the_columns_of_a_table_in_another_case(target: str) -> None:
    """`from Orders per ...` lists the schema's `orders` on SQLite; on MySQL
    `Orders` is another table, whose columns nothing says."""
    query = "from Orders per id first by -amount"
    if target == "mysql":
        with pytest.raises(ASQLDialectError) as refused:
            compiled(query, ORDERS, write=target)
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
        outer = tree(compiled("from Orders except id", ORDERS, write=target), target)
        assert outer.find(exp.Star) is not None  # not listed from `orders`
    else:
        outer = tree(compiled(query, ORDERS, write=target), target)
        assert [each.name for each in outer.expressions] == ["id", "amount"]


_O = {"columns": ["amount", "user_id", "created_at"]}
_U = {"columns": ["id", "name"]}
DISTINCT = (
    "from {table} & users on orders.user_id = users.id "
    "order by orders.amount desc distinct on (orders.user_id)"
)


def test_distinct_on_reads_a_dotted_table_as_the_schema_lists_it() -> None:
    """PostgreSQL sorts around a DISTINCT ON by a key it reads by name, which
    the schema has to show one table with. `raw.orders` is the table listed
    as `raw.orders`; `s.orders` is neither of `orders` and `old.orders`."""
    listed = {"tables": {"raw.orders": _O, "users": _U}}
    sql = compiled(DISTINCT.format(table="raw.orders"), listed)
    setup = (
        "CREATE SCHEMA raw; CREATE TABLE raw.orders AS SELECT * FROM (VALUES "
        "(5, 1, DATE '2024-01-01'), (7, 1, DATE '2024-01-03'), "
        "(2, 2, DATE '2024-01-02')) AS v(amount, user_id, created_at); "
        "CREATE TABLE users AS SELECT * FROM (VALUES (1, 'a'), (2, 'b')) AS v(id, name)"
    )
    con = duckdb.connect()
    con.execute(setup)
    assert [row[0] for row in con.execute(sql).fetchall()] == [7, 2]
    two = {"tables": {"orders": _O, "old.orders": _O, "users": _U}}
    with pytest.raises(ASQLDialectError) as refused:
        compiled(DISTINCT.format(table="s.orders"), two)
    assert refused.value.code == "ERR-TARGET-DISTINCT-ON-ORDER"
    assert compiled(DISTINCT.format(table="orders"), two)


# --- Each pass that asks, asks with the target it compiles for --------------
FANOUT = {
    "tables": {
        "orders": {
            "columns": [
                {"name": "order_id", "primary_key": True},
                "customer_id",
                "shipping_cost",
            ]
        },
        "order_items": {"columns": ["order_id", "item_id", "quantity"]},
    },
    "relationships": [{"from": "order_items.order_id", "to": "orders.order_id"}],
}
INFLATED = (
    "from Orders & order_items on Orders.order_id = order_items.order_id "
    "group by customer_id (sum(shipping_cost) as s, count(item_id) as n)"
)


@pytest.mark.parametrize(
    ("target", "table"),
    [
        ("mysql", "Orders"),
        ("clickhouse", "Orders"),
        ("postgres", "`Orders`"),
        ("snowflake", "`Orders`"),
    ],
)
def test_fanout_does_not_take_a_table_in_another_case_for_the_schema_s(
    target: str, table: str
) -> None:
    """`Orders` is not the schema's `orders` there, so nothing says which
    table `item_id` is in; the refusal says which table is not listed."""
    with pytest.raises(ASQLError) as refused:
        compiled(INFLATED.replace("Orders", table), FANOUT, write=target)
    assert refused.value.code == "ERR-FANOUT-COLUMN-UNDECIDED"
    assert "`Orders` is not a table the schema lists; it lists `orders`" in str(
        refused.value
    )


@pytest.mark.parametrize("target", ["postgres", "sqlite", "duckdb"])
def test_fanout_protects_a_table_in_another_case_where_it_is_the_schema_s(
    target: str,
) -> None:
    protected = tree(compiled(INFLATED, FANOUT, write=target), target)
    (join,) = protected.args["joins"]
    assert isinstance(join.this, exp.Subquery)  # order_items, aggregated first


def test_distinct_on_asks_with_the_target_it_is_given() -> None:
    """The pass is PostgreSQL's, whose table rule is the one of no target;
    given MySQL's, `Orders` is not the schema's `orders`."""
    from asql.core.context import Context
    from asql.core.settings import standard
    from asql.stdlib.targets.distinct_on import order_distinct_on

    schema = Schema.from_dict({"tables": {"orders": _O, "users": _U}})
    query = DISTINCT.format(table="Orders").replace("orders.", "Orders.")

    def parsed() -> exp.Expr:
        # As the pass meets it: DuckDB has DISTINCT ON as written.
        return tree(compile_(query, "duckdb"))

    assert order_distinct_on(parsed(), schema, "postgres") is not None
    with pytest.raises(ASQLDialectError):
        order_distinct_on(parsed(), schema, "mysql")
    (registered,) = (
        each for each in standard().passes if each.name == "distinct_on_order"
    )
    with pytest.raises(ASQLDialectError):
        registered.fn(parsed(), Context(settings={"schema": schema}, target="mysql"))


ENTITY = {
    "tables": {
        "orders": {"columns": [{"name": "id", "primary_key": True}, "user_id"]},
    }
}


@pytest.mark.parametrize("target", ["mysql", "clickhouse", "postgres", "duckdb"])
@pytest.mark.parametrize("table", ["orders", "Orders", "`Orders`"])
def test_an_entity_count_reads_tables_before_there_is_a_target(
    target: str, table: str
) -> None:
    """`# orders` is resolved while the query is parsed, which is before a
    target is chosen: the table is the schema's `orders` in any case,
    quoted or not, on every target, and its key is counted."""
    query = f"from {table} group by user_id (# orders as n)"
    counted = tree(compiled(query, ENTITY, write=target), target)
    assert counted.find(exp.Distinct) is not None


def test_an_entity_count_does_not_pick_one_of_two_tables_of_a_name() -> None:
    """`s.orders` is neither the schema's `orders` nor its `old.orders`."""
    two = {"tables": {**ENTITY["tables"], "old.orders": ENTITY["tables"]["orders"]}}
    query = "from s.orders group by user_id (# orders as n)"
    assert tree(compiled(query, two, write="duckdb")).find(exp.Distinct) is None


@pytest.mark.parametrize("table", ["orders", "Orders", "`Orders`"])
def test_a_shorthand_reads_tables_before_there_is_a_target(table: str) -> None:
    has_not = {"tables": {"orders": {"columns": ["status", "amount"]}}}
    query = f"from {table} group by status (sum_amount)"
    assert tree(compiled(query, has_not, write="duckdb")).find(exp.Sum) is not None


def test_a_table_is_the_schema_s_in_any_case_before_there_is_a_target() -> None:
    schema = Schema.from_dict(ORDERS)
    quoted = exp.Table(this=exp.to_identifier("Orders", quoted=True))
    assert table_in(schema, quoted) is not None
    assert table_in(schema, exp.to_table("ORDERS")) is not None


def test_a_quoted_table_of_a_star_modifier_is_another_name() -> None:
    """Qualifying is done as the query is parsed, with no target: a quoted
    `T` is not the table `t`."""
    joined = "from t & u on t.id = u.id select * except {table}.a"
    assert compiled(joined.format(table="T"), write="duckdb")
    with pytest.raises(ASQLError) as refused:
        compiled(joined.format(table="`T`"), write="duckdb")
    assert refused.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"


def test_a_shorthand_is_a_column_where_the_schema_has_one() -> None:
    has = {"tables": {"orders": {"columns": ["status", "amount", "sum_amount"]}}}
    has_not = {"tables": {"orders": {"columns": ["status", "amount"]}}}
    query = "from orders group by status (sum_amount)"
    assert tree(compiled(query, has)).find(exp.Sum) is None
    assert tree(compiled(query, has_not)).find(exp.Sum) is not None


@pytest.mark.parametrize("excluded", ["a, `A`", "t.a, `T`.a"])
def test_an_except_names_a_column_once_as_the_target_reads_names(
    excluded: str,
) -> None:
    """Snowflake reads `a` as `"A"`: the list would name one column twice."""
    star = tree(compiled(f"from t except {excluded}", write="snowflake"), "snowflake")
    (one,) = star.find(exp.Star).args["except_"]
    assert one.name == "A" or one.table == "T"
    kept = tree(compiled(f"from t except {excluded}", write="postgres", schema=T_AB))
    assert kept is not None


def test_a_listed_column_is_spelled_as_the_target_reads_the_schema() -> None:
    """A column the query does not name is written as the schema spells it,
    which on Oracle is in capitals for a lower-case spelling."""
    listed = tree(compiled("from t per a first by -id", T_AB, write="oracle"), "oracle")
    names = {each.this for each in listed.find_all(exp.Identifier) if each.quoted}
    assert "B" in names and "b" not in names


T_AB = {"tables": {"t": {"columns": ["id", "a", "b"]}}}


def test_the_schema_as_sqlglot_s_own() -> None:
    """`Schema.mapping`: each table's columns and types, named as the
    target reads the schema's names."""
    schema = Schema.from_dict(
        {
            "tables": {
                "orders": {
                    "columns": [
                        {"name": "id", "type": "INT"},
                        {"name": "CreatedAt", "type": "DATE"},
                    ]
                }
            }
        }
    )
    assert schema.mapping("postgres").column_names("orders") == ["id", "createdat"]
    assert schema.mapping("oracle").column_names("orders") == ["ID", "CREATEDAT"]
    kind = schema.mapping("postgres").get_column_type("orders", "id")
    assert kind.is_type("int")


@pytest.mark.parametrize(
    ("unit", "interval"), [("year", "1 YEAR"), ("quarter", "3 MONTHS")]
)
def test_a_spine_steps_by_its_unit(unit: str, interval: str) -> None:
    query = f"from orders group by spine({unit}(created_at)) (count(*) as n)"
    assert f"INTERVAL '{interval}'" in compiled(query, write="postgres")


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
