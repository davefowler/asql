"""What ASQL writes for the targets the suite cannot run, held to each
vendor's documentation, and what it refuses where it has no entry.

`tests/execution/` runs the same constructs on DuckDB, SQLite and
PostgreSQL and compares rows; nothing here is executed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import units
from asql.dialect.generator import EXTRACTION_SPELLINGS
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.schema import Schema
from asql.semantic import load_graph
from asql.stdlib.targets import written as target_sql

from .diagnostic_cases import fanout_and_dates
from .execution.engines import normalized, run_sql
from .test_target_tables import TABLES


def _expression(written: str, write: str) -> str:
    sql = asql.transpile(f"from t select {written} as v", write=write)[0]
    sqlglot.parse_one(sql, read=write)
    return sql.removeprefix("SELECT ").removesuffix(" AS v FROM t")


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        # ISO 8601 weeks, whatever the session's or server's week settings.
        ("snowflake", "DATE_PART(WEEKISO, d)"),
        ("bigquery", "EXTRACT(ISOWEEK FROM d)"),
        ("mysql", "WEEKOFYEAR(d)"),
        ("tsql", "DATEPART(ISO_WEEK, d)"),
        ("oracle", "TO_NUMBER(TO_CHAR(d, 'IW'))"),
        ("trino", "EXTRACT(WEEK FROM d)"),
        ("redshift", "EXTRACT(WEEK FROM d)"),
    ],
)
def test_week_of_year_is_the_iso_week(write: str, expected: str) -> None:
    assert _expression("week of year d", write) == expected
    assert _expression("week_of_year(d)", write) == expected


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        # 0 on Sunday, whatever day the session's week starts on.
        ("snowflake", "(DAYOFWEEKISO(d) % 7)"),
        ("tsql", "((DATEPART(WEEKDAY, d) + @@DATEFIRST - 1) % 7)"),
        # It was DAY_OF_WEEK(d) - 1, a function Oracle does not have.
        ("oracle", "MOD((TRUNC(d) - TRUNC(d, 'IW') + 1), 7)"),
        ("trino", "(DAY_OF_WEEK(d) % 7)"),
        ("mysql", "(DAYOFWEEK(d) - 1)"),
        ("bigquery", "(EXTRACT(DAYOFWEEK FROM d) - 1)"),
    ],
)
def test_day_of_week_is_zero_on_sunday(write: str, expected: str) -> None:
    assert _expression("day of week d", write) == expected


def test_snowflake_matches_finds_the_pattern_anywhere() -> None:
    # REGEXP_LIKE and RLIKE match the whole text on Snowflake.
    sql = asql.transpile("from t where name matches 'a.c'", write="snowflake")[0]
    assert sql == "SELECT * FROM t WHERE REGEXP_INSTR(name, 'a.c') > 0"
    negated = asql.transpile("from t where not name matches 'a.c'", write="snowflake")[
        0
    ]
    assert "NOT REGEXP_INSTR(name, 'a.c') > 0" in negated


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        ("snowflake", "GREATEST_IGNORE_NULLS(a, b)"),
        ("mysql", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("bigquery", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("oracle", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        # sqlglot 30.41 has a NULL-ignoring spelling for Trino and wrapped
        # the fallback in it.
        ("trino", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("athena", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("postgres", "GREATEST(a, b)"),
    ],
)
def test_the_largest_value_ignores_null(write: str, expected: str) -> None:
    assert _expression("max(a, b)", write) == expected


def test_what_asql_spells_means_the_same_inside_a_definition() -> None:
    """A `def` body keeps no record of how its parts were spelled; the
    nodes themselves say what they mean."""
    sql = asql.transpile(
        "def f(a, b, d) = (max(a, b) + week of year d);\n"
        "from t where a matches 'x' select f(a, b, d) as v",
        write="snowflake",
    )[0]
    assert "GREATEST_IGNORE_NULLS(a, b)" in sql
    assert "DATE_PART(WEEKISO, d)" in sql
    assert "REGEXP_INSTR(a, 'x') > 0" in sql


@pytest.mark.parametrize(
    ("written", "snowflake"),
    [
        # What the query wrote as SQL is the database's own.
        ("regexp_like(a, 'x')", "REGEXP_LIKE(a, 'x')"),
        ("extract(week from d)", "DATE_PART(WEEK, d)"),
        ("contains(a, b)", "CONTAINS(a, b)"),
        ("x::INT", "CAST(x AS INT)"),
        # What ASQL spells means one thing.
        ("a matches 'x'", "REGEXP_INSTR(a, 'x') > 0"),
        ("week of year d", "DATE_PART(WEEKISO, d)"),
        ("week_of_year(d)", "DATE_PART(WEEKISO, d)"),
        ("max(a, b)", "GREATEST_IGNORE_NULLS(a, b)"),
    ],
)
def test_sql_in_a_query_is_the_databases_and_asql_is_asqls(
    written: str, snowflake: str
) -> None:
    assert _expression(written, "snowflake") == snowflake
    # Printed as ASQL and read again, each is still what it was.
    tree = sqlglot.parse_one(f"from t select {written} as v", read="asql")
    again = tree.sql(dialect="asql").replace("\n", " ")
    assert asql.transpile(again, write="snowflake") == asql.transpile(
        f"from t select {written} as v", write="snowflake"
    )


@pytest.mark.parametrize("read", ["oracle", "snowflake", "spark"])
def test_sql_months_between_is_not_written_as_asqls(read: str) -> None:
    # SQL's has a fraction and ASQL's is whole months.
    with pytest.raises(ASQLCompilationError, match="MONTHS_BETWEEN"):
        asql.transpile("SELECT MONTHS_BETWEEN(a, b) FROM t", read=read, write="asql")


# -- nothing read from SQL is dropped on the way --------------------------------

# The nodes this module's subjects print as ASQL, and what sqlglot's parsers
# set on them that is a fact about the source dialect, not an argument.
PRINTED = [
    exp.Greatest,
    exp.Least,
    exp.RegexpLike,
    exp.Contains,
    exp.StartsWith,
    exp.EndsWith,
    exp.Extract,
    exp.MonthsBetween,
    exp.Left,
    exp.Right,
    *EXTRACTION_SPELLINGS,
]
PARSER_FLAGS = {
    "ignore_nulls",
    "full_match",
    "json_scope",
    "zero_based",
    "date_part",
    "zero_based_dow",
    "uses_session_timezone",
    "negative_length_returns_empty",
}


@pytest.mark.parametrize("node", PRINTED, ids=lambda node: node.__name__)
def test_every_argument_read_from_sql_is_printed_or_refused(
    node: type[exp.Expr],
) -> None:
    """A node with every argument it can hold: each is in the ASQL text, or
    the node is refused. `WEEK(d, mode)` lost its mode."""
    names = [name for name in node.arg_types if name not in PARSER_FLAGS]
    filled = node(
        **{
            name: [exp.column(f"c_{name}")]
            if name == "expressions"
            else exp.column(f"c_{name}")
            for name in names
        }
    )
    try:
        printed = filled.sql(dialect="asql")
    except ASQLCompilationError as refused:
        code = refused.code
    else:
        assert [name for name in names if f"c_{name}" not in printed] == []
        return
    assert code == "ERR-NO-ASQL-SPELLING"


@pytest.mark.parametrize(
    ("sql", "printed"),
    [
        # Mode 3 is the ISO week; no mode is MySQL's own week.
        ("WEEK(d, 3)", "week_of_year(d::DATE)"),
        ("WEEK(d)", "EXTRACT(WEEK FROM d::DATE)"),
        ("WEEKOFYEAR(d)", "week_of_year(d::DATE)"),
    ],
)
def test_mysql_week_keeps_its_mode(sql: str, printed: str) -> None:
    written = asql.transpile(f"SELECT {sql} FROM t", read="mysql", write="asql")[0]
    assert written == f"from t\nselect {printed}"


@pytest.mark.parametrize("mode", ["0", "1", "5", "m"])
def test_a_mysql_week_mode_asql_cannot_spell_is_refused(mode: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"SELECT WEEK(d, {mode}) FROM t", read="mysql", write="asql")
    assert refused.value.code == "ERR-NO-ASQL-SPELLING"


# -- a value that is not the same twice ----------------------------------------


# One call of each ASQL spelling a target table writes, with `{v}` where a
# value stands; keyed by the table, so a table added without one fails.
OPERAND_SLOTS: dict[str, list[str]] = {
    "`contains`, `starts with` and `ends with`": [
        "{v} contains b",
        "a contains {v}",
        "{v} starts with b",
        "a starts with {v}",
        "{v} ends with b",
        "a ends with {v}",
        "a iends with {v}",
    ],
    "A date part or a truncation": [
        "week of year {v}",
        "day of week {v}",
        "day of year {v}",
        "quarter of year {v}",
        "month of year {v}",
        "month({v})",
        "week({v})",
        "week_sunday({v})",
        "quarter({v})",
    ],
    "A date difference in whole units": [
        f"datediff({first}, {second}, {unit})"
        for unit in ("second", "hour", "day", "week", "month", "quarter", "year")
        for first, second in (("{v}", "s"), ("e", "{v}"))
    ]
    + ["days_since({v})", "months_until({v})"],
    "`matches`": ["{v} matches 'x'", "a matches {v}"],
    "`max` and `min` of several values": [
        "max({v}, a)",
        "min(a, {v})",
        "max(a, {v}, b)",
        "max(max({v}, a), b)",
    ],
    "The first and the last characters": ["{v}[-2:]", "{v}[:2]"],
}
UNREPEATABLE = ["random()", "(from u select max(x))"]


def _reads_and_writes(target: str, value: str) -> bool:
    """Whether sqlglot can write `value` for the dialect and read it back:
    DAX and PRQL are not SQL to read, and its Exasol generator fails on a
    subquery in a select list."""
    try:
        sql = asql.transpile(f"from t select {value} as v", write=target)[0]
        sqlglot.parse_one(sql, read=target)
    except ASQLDialectError:
        raise
    except Exception:  # noqa: BLE001  (whatever sqlglot raises for it)
        return False
    return True


EVERY_TARGET = sorted(
    name
    for name in sqlglot.Dialect.classes
    if name not in ("", "asql", "visual_asql", "visualasql")
)
COUNTABLE = [
    (value, target)
    for value in UNREPEATABLE
    for target in EVERY_TARGET
    if _reads_and_writes(target, value)
]


def test_nearly_every_dialect_can_be_counted_in() -> None:
    left_out = {(v, t) for v in UNREPEATABLE for t in EVERY_TARGET} - set(COUNTABLE)
    assert {target for _, target in left_out} <= {"dax", "prql", "exasol"}


def test_every_table_has_its_spellings_here() -> None:
    assert set(OPERAND_SLOTS) == set(TABLES)


@pytest.mark.parametrize(("value", "target"), COUNTABLE)
@pytest.mark.parametrize(
    "spelling", [s for slots in OPERAND_SLOTS.values() for s in slots]
)
def test_no_target_evaluates_a_value_twice(
    spelling: str, value: str, target: str
) -> None:
    """Every spelling a table writes, on every dialect sqlglot has, with a
    value that is not the same twice. What must happen is told by the same
    spelling with a column there: where the target's SQL names that column
    once, the query compiles and the value stands once; where it names it
    more often, the query is refused as evaluating twice; where the column
    is refused too, so is the value, with the same code. A refusal of
    anything that would stand once fails here."""
    outcomes = []
    for operand in ("zz", value):
        query = f"from t select {spelling.format(v=operand)} as v"
        try:
            sql = asql.transpile(query, write=target)[0]
        except ASQLDialectError as refused:
            outcomes.append((refused.code, 0))
            continue
        column = sqlglot.parse_one(sql, read=target).selects[0]
        if operand == "zz":
            times = sum(1 for c in column.find_all(exp.Column) if c.name == "zz")
        else:
            times = len(target_sql.unrepeatable(column))
        outcomes.append((None, times))
    (refused_alone, columns), outcome = outcomes
    if refused_alone is not None:
        assert outcome == (refused_alone, 0)
    elif columns > 1:
        assert outcome == ("ERR-TARGET-EVALUATES-TWICE", 0)
    else:
        assert outcome == (None, 1)


@pytest.mark.parametrize("target", ["trino", "presto", "athena"])
def test_what_sqlglot_repeats_in_an_operand_is_not_the_forms(target: str) -> None:
    """Trino has no RIGHT: sqlglot writes it with its argument twice. That
    is the SQL the query wrote, and `contains` over it is one LIKE."""
    sql = asql.transpile(
        "from t select right(random()::text, 2) contains 'x' as v", write=target
    )[0]
    assert sql.count(" LIKE ") == 1
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile("from t select random()::text ends with b as v", write="duckdb")
    assert refused.value.code == "ERR-TARGET-EVALUATES-TWICE"


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
@pytest.mark.parametrize(
    "spelling", ["a ends with {v}::TEXT", "months_until({v})", "max({v}, a)"]
)
def test_asql_written_out_is_no_targets_to_refuse(spelling: str, write: str) -> None:
    """ASQL out is the query as written: no target's SQL is written, so
    nothing is evaluated, twice or once."""
    query = f"from t select {spelling.format(v='random()')} as v"
    assert asql.transpile(query, write=write)[0]


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
def test_asql_written_out_is_still_checked_as_a_query(write: str) -> None:
    """Every other pass runs and raises as it does for a target: a value a
    target would refuse beside a join that fans out is the fan-out's error."""
    case = fanout_and_dates.CASES["ERR-FANOUT-UNPROTECTED"]
    sql = str(case["sql"])
    assert "where order_items.quantity > 1 " in sql
    for query in (
        sql,
        sql.replace(
            "where order_items.quantity > 1 ",
            "where order_items.quantity > 1 "
            "and orders.customer_id ends with random()::TEXT ",
        ),
    ):
        with pytest.raises(ASQLCompilationError) as refused:
            asql.transpile(query, write=write, schema=case["schema"])
        assert refused.value.code == "ERR-FANOUT-UNPROTECTED"


@pytest.mark.parametrize(
    ("query", "target"),
    [
        # The value's text is found again in text that is not the value.
        ("from t select name contains concat(random(), myrandom()) as v", "duckdb"),
        ("from t select cast(random() as text) contains 'RANDOM()' as v", "postgres"),
        ("from t select max(random(), my_random()) as v", "postgres"),
    ],
)
def test_a_value_is_not_counted_in_text_that_is_not_it(query: str, target: str) -> None:
    sql = asql.transpile(query, write=target)[0]
    column = sqlglot.parse_one(sql, read=target).selects[0]
    assert len(target_sql.unrepeatable(column)) == 1


@pytest.mark.parametrize(
    ("spelling", "target"),
    [
        ("max({v}, a)", "sqlite"),
        ("max({v}, a)", "mysql"),
        ("a ends with {v}", "duckdb"),
        ("datediff({v}, s, month)", "postgres"),
    ],
)
@pytest.mark.parametrize("value", UNREPEATABLE)
def test_the_refusal_names_the_value_in_asql_and_its_fix_compiles(
    spelling: str, target: str, value: str
) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(f"from t select {spelling.format(v=value)} as v", write=target)
    assert refused.value.code == "ERR-TARGET-EVALUATES-TWICE"
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    named = diagnostic.fields["value"]
    assert "\n" not in named
    assert named.startswith(value.split(" ")[0])
    # What the fix says to write: the value as a column of a step before.
    assert f"`select *, {named} as once`" in diagnostic.fix
    fixed = f"from t select *, {named} as once select {spelling.format(v='once')} as v"
    asql.transpile(fixed, write=target)


def test_differences_too_deep_to_spell_out_are_refused_with_a_code() -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(
            "from t select datediff(datediff(datediff(a, b, month), c, month), "
            "d, month) as v",
            write="sqlite",
        )
    assert refused.value.code == "ERR-TARGET-NESTED-DIFFERENCES"


# -- metrics -------------------------------------------------------------------


def test_a_metric_is_written_for_the_target_as_the_query_is(tmp_path: Path) -> None:
    """A metric is SQL in the graph's dialect, and is the database's own
    like any SQL in a query: sqlglot writes it for the target, and no table
    of ASQL's reads it."""
    graph = (Path(__file__).parent / "semantic" / "marketplace.graph.yaml").read_text()
    metrics = (
        "      volume: SUM(amount)\n"
        "      top: MAX(GREATEST(amount, 0))\n"
        "      starred: COUNT(*) FILTER (WHERE starts_with(status, '5%'))\n"
        "      last_week: MAX(weekofyear(created_at))\n"
    )
    assert "      volume: SUM(amount)\n" in graph
    path = tmp_path / "graph.yaml"
    path.write_text(graph.replace("      volume: SUM(amount)\n", metrics))
    sql = asql.transpile(
        "from transactions group by status (top, starred, last_week)",
        write="snowflake",
        schema=Schema.from_graph(load_graph(path)),
    )[0]
    for metric in (
        "MAX(GREATEST(amount, 0))",
        "starts_with(status, '5%')",
        "MAX(weekofyear(created_at))",
    ):
        as_sqlglot_writes = sqlglot.transpile(
            f"SELECT {metric} FROM transactions", write="snowflake"
        )[0].removeprefix("SELECT ")
        qualified = as_sqlglot_writes.removesuffix(" FROM transactions")
        for column in ("amount", "status", "created_at"):
            qualified = qualified.replace(column, f"transactions.{column}")
        assert qualified in sql


# -- quarters ------------------------------------------------------------------


@pytest.mark.parametrize("amount", ["1.5", "0.5", "2.25", "0.1"])
@pytest.mark.parametrize("form", ["d > {n} quarters ago", "d < {n} quarters from now"])
def test_quarters_that_are_not_whole_months_are_refused(amount: str, form: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"from t where {form.format(n=amount)}", write="duckdb")
    assert refused.value.code == "ERR-QUARTERS-NOT-WHOLE-MONTHS"


def test_quarters_that_are_whole_months_are_those_months() -> None:
    sql = asql.transpile("from t where d > 2 quarters ago", write="duckdb")[0]
    assert "INTERVAL '6' MONTH" in sql


# -- relative dates ------------------------------------------------------------

TARGETS = (
    "duckdb",
    "postgres",
    "redshift",
    "snowflake",
    "bigquery",
    "mysql",
    "sqlite",
    "tsql",
    "oracle",
    "trino",
    "clickhouse",
    "spark",
    "databricks",
)


@pytest.mark.parametrize("write", TARGETS)
@pytest.mark.parametrize("unit", [unit.plural for unit in units.UNITS])
@pytest.mark.parametrize("count", [1, 3, 10, 20, 30, 100, 1000, 12000])
def test_an_interval_amount_is_never_in_exponent_form(
    write: str, unit: str, count: int
) -> None:
    # It was INTERVAL '3E+1 MONTH' for `10 quarters ago`.
    for written in (f"{count} {unit} ago", f"{count} {unit} from now"):
        try:
            sql = asql.transpile(f"from t where d > {written} select d", write=write)[0]
        except ASQLDialectError:
            continue  # SQLite needs the column's type for an interval
        amount = count * 3 if unit == "quarters" else count
        assert not re.search(r"\dE[+-]?\d", sql), sql
        assert re.search(rf"(?<![\d.]){amount}(?![\d.E])", sql), sql


# -- SQL to ASQL keeps the source's meaning ------------------------------------

SOURCE = {
    "t": (
        {
            "id": "INT",
            "a": "INT",
            "b": "INT",
            "x": "DOUBLE",
            "code": "VARCHAR",
            "d": "DATE",
        },
        [
            (1, 1, None, 2.7, "12", "2024-01-01"),
            (2, None, 5, -2.7, "1x", "2023-01-01"),
            (3, 4, 9, 2.6, "31", "2024-12-30"),
            (4, None, None, None, None, None),
            (5, 7, 7, 0.4, "07", "2021-01-03"),
        ],
    )
}


# What a database gives for its own SQL is what the ASQL written from it
# gives on that database: nothing is read as ASQL's meaning that is not.
SAME_DATABASE = [
    ("sqlite", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(x * 2 AS INTEGER) + CAST(a AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(substr(code, 1, 2) AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(strftime('%Y', d) AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, GREATEST(a, b) AS v FROM t"),
    ("duckdb", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, TRY_CAST(code AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, EXTRACT(WEEK FROM d) AS v FROM t"),
    ("duckdb", "SELECT id, WEEK(d) AS v FROM t"),
    ("duckdb", "SELECT id, regexp_matches(code, '1') AS v FROM t"),
    ("duckdb", "SELECT id, starts_with(code, '1') IS NULL AS v FROM t"),
]


@pytest.mark.parametrize(("read", "sql"), SAME_DATABASE)
def test_sql_written_as_asql_returns_the_rows_it_returned(read: str, sql: str) -> None:
    written = asql.transpile(sql, read=read, write="asql")[0]
    compiled = asql.transpile(written, write=read)[0]
    assert normalized(run_sql(read, SOURCE, compiled)[1]) == normalized(
        run_sql(read, SOURCE, sql)[1]
    ), (written, compiled)


@pytest.mark.parametrize(
    ("read", "sql", "written"),
    [
        # The one the database spells apart as ignoring NULL is ASQL's.
        (
            "snowflake",
            "SELECT GREATEST_IGNORE_NULLS(a, b) AS v FROM t",
            "GREATEST(a, b)",
        ),
        ("snowflake", "SELECT LEAST_IGNORE_NULLS(a, b) AS v FROM t", "LEAST(a, b)"),
        # With one argument it is a value of each row, not an aggregate.
        ("snowflake", "SELECT GREATEST_IGNORE_NULLS(a) AS v FROM t", "GREATEST(a)"),
        # A cast is the database's.
        *(
            (read, "SELECT CAST(x AS INT) AS v FROM t", "x::INT")
            for read in ("sqlite", "tsql", "databricks", "postgres")
        ),
        ("tsql", "SELECT TRY_CAST(code AS INT) AS v FROM t", "TRY_CAST(code AS INT)"),
        # A regular expression function is the database's: Snowflake's
        # matches the whole text, and is not ASQL's `matches`.
        (
            "snowflake",
            "SELECT REGEXP_LIKE(a, 'x|y') AS v FROM t",
            "REGEXP_LIKE(a, 'x|y')",
        ),
        ("snowflake", "SELECT a RLIKE 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        ("mysql", "SELECT a REGEXP 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        ("postgres", "SELECT a ~ 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        # A week number is the database's: MySQL's and BigQuery's count from
        # Sunday, SQL Server's from January 1, and none is `week of year`.
        ("mysql", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("bigquery", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("tsql", "SELECT DATEPART(WEEK, d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("snowflake", "SELECT DATE_PART(WEEK, d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("postgres", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        # The functions that are the ISO week by name are ASQL's.
    ],
)
def test_sql_is_written_as_asql_that_means_the_same(
    read: str, sql: str, written: str
) -> None:
    text = asql.transpile(sql, read=read, write="asql")[0]
    assert text == f"from t\nselect {written} AS v"
    # And it compiles back to what it was read from.
    back = asql.transpile(text, write=read)[0]
    assert sqlglot.parse_one(back, read=read) == sqlglot.parse_one(sql, read=read)


def test_a_week_function_read_from_sql_is_that_databases_week() -> None:
    # MySQL's WEEK(d) counts from Sunday, as its EXTRACT(WEEK) does.
    text = asql.transpile("SELECT WEEK(d) AS v FROM t", read="mysql", write="asql")[0]
    assert "week of year" not in text
    back = asql.transpile(text, write="mysql")[0]
    assert back == "SELECT EXTRACT(WEEK FROM CAST(d AS DATE)) AS v FROM t"
    # The ISO week by name is ASQL's.
    text = asql.transpile(
        "SELECT WEEKOFYEAR(d) AS v FROM t", read="duckdb", write="asql"
    )
    assert text == ["from t\nselect week of year d AS v"]
    text = asql.transpile(
        "SELECT WEEKOFYEAR(d + 1) AS v FROM t", read="duckdb", write="asql"
    )
    assert text == ["from t\nselect week_of_year(d + 1) AS v"]
    assert asql.transpile(text[0], write="mysql") == [
        "SELECT WEEKOFYEAR(d + 1) AS v FROM t"
    ]


@pytest.mark.parametrize(
    ("read", "sql"),
    [
        # ASQL's `week(monday)` is a truncation: no way to say this part.
        ("bigquery", "SELECT EXTRACT(WEEK(MONDAY) FROM d) AS v FROM t"),
        # ASQL's months_between is whole months, and the name is taken.
        ("oracle", "SELECT MONTHS_BETWEEN(a, b) AS v FROM t"),
    ],
)
def test_sql_asql_cannot_say_is_refused(read: str, sql: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(sql, read=read, write="asql")
    assert refused.value.code == "ERR-NO-ASQL-SPELLING"


def test_round_takes_its_decimals_on_sql_server() -> None:
    # ROUND(x) is an error there.
    sql = asql.transpile(
        "from t select round(x)::INT as v, round(x) as w", write="tsql"
    )
    assert sql == ["SELECT CAST(ROUND(x, 0) AS INTEGER) AS v, ROUND(x, 0) AS w FROM t"]
