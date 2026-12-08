"""ASQL printed by `write="asql"` means what the input meant.

`asql.transpile(q, write="asql")` (and `sqlglot.transpile(read=ASQL,
write=ASQL)`) print the parsed query back. Whatever they print has to
compile to the SQL the input compiles to, and a query that is refused when
compiled to SQL is refused when written as ASQL too.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from asql.playground.examples import get_all_examples_flat
from asql.playground.schema import PLAYGROUND_SCHEMA

from .test_order_before_select import SHOP
from .test_visual_roundtrip import (
    _SCHEMA,
    CARRIED_ORDER,
    CASES,
    _needs_schema,
    _normalize,
    _settings,
)

# From the review of #50: an `order by` written before a `select` reads the
# input columns; printed after the select it read the select's aliases.
ORDER_BEFORE_SELECT = (
    "from orders order by created_at select amount as created_at, prior(id)",
    "from orders order by created_at select amount as created_at",
    "from orders order by -amount select id as amount, status",
    "from orders where amount > 1 order by created_at select amount as created_at",
    "from orders order by created_at limit 5 select amount as created_at",
    "from orders order by created_at select id, running_sum(amount) as so_far",
    "from orders order by amount select id, amount * 2 as amount limit 3",
)


# Examples the ASQL generator does not print back as a query that parses.
# None is about ordering; each is older than this test (issue 47).
NOT_PRINTED_BACK_YET = {
    "cohort: Revenue Cohort with Running Total": (
        "`running_sum(x) over (...)` is printed with two OVER clauses"
    ),
}


def _examples() -> list[tuple[str, str]]:
    return [
        (f"{category}: {name}", query)
        for category, name, query in get_all_examples_flat()
    ]


def _only_a_comment(text: str) -> bool:
    text = text.strip()
    return text.startswith("/*") and text.index("*/") == len(text) - 2


def _normal(sql: str) -> exp.Expr:
    """The SQL as a tree, less two things that carry no meaning: the order
    of the names a `*` leaves out, and where NULLs sort in a random order
    (`sample 100` is printed back as the `order by rand() limit` it is)."""
    tree = sqlglot.parse_one(sql, read="duckdb")
    for star in tree.find_all(exp.Star):
        for key in ("except_", "except"):
            if star.args.get(key):
                star.set(key, sorted(star.args[key], key=lambda column: column.name))
    for ordered in tree.find_all(exp.Ordered):
        if isinstance(ordered.this, exp.Rand):
            ordered.set("nulls_first", None)
    return tree


def _same(left: list[str], right: list[str]) -> bool:
    def trees(statements: list[str]) -> list[exp.Expr]:
        # A statement that was only a comment is printed as one.
        return [_normal(sql) for sql in statements if not _only_a_comment(sql)]

    return trees(left) == trees(right)


def _check(query: str, write: str = "duckdb", **settings: object) -> None:
    expected = asql.transpile(query, write=write, **settings)
    printed = asql.transpile(query, write="asql", **settings)
    again = [
        sql
        for text in printed
        if not _only_a_comment(text)
        for sql in asql.transpile(text, write=write, **settings)
    ]
    assert _same(again, expected), "\n".join(["printed:", *printed, *again, *expected])


@pytest.mark.parametrize("query", ORDER_BEFORE_SELECT)
def test_an_order_written_before_the_select_stays_there(query):
    (printed,) = asql.transpile(query, write="asql")
    assert printed.index("order by") < printed.index("select")
    _check(query)
    # The path that never ran a compile pass.
    (through_sqlglot,) = sqlglot.transpile(query, read=asql.ASQL, write=asql.ASQL)
    assert through_sqlglot == printed


def test_an_order_written_after_the_select_stays_there():
    query = "from orders select amount as created_at order by created_at"
    (printed,) = asql.transpile(query, write="asql")
    assert printed.index("select") < printed.index("order by")
    _check(query)


@pytest.mark.parametrize(
    ("name", "query"), CARRIED_ORDER, ids=[n for n, _ in CARRIED_ORDER]
)
def test_an_order_a_stage_carries_is_read_back(name, query):
    # Printed as the stage and the steps that read it, it is carried again;
    # the compiler's column and ORDER BY are not printed.
    (printed,) = asql.transpile(query, write="asql")
    assert "_o" not in printed
    assert printed.count("order by") == query.count("order by")
    _check(query)
    _check(query, write="postgres")


@pytest.mark.parametrize(
    ("name", "query"), _examples(), ids=[name for name, _ in _examples()]
)
def test_playground_examples_mean_the_same_printed_back(name, query):
    try:
        asql.transpile(query, write="duckdb", schema=PLAYGROUND_SCHEMA)
    except ASQLError:
        pytest.skip("the example does not compile to DuckDB with the schema")
    if name in NOT_PRINTED_BACK_YET:
        with pytest.raises((ASQLError, sqlglot.errors.SqlglotError, AssertionError)):
            _check(query, schema=PLAYGROUND_SCHEMA)
        pytest.xfail(NOT_PRINTED_BACK_YET[name])
    _check(query, schema=PLAYGROUND_SCHEMA)


class TestDiagnosticsWhenWritingASQL:
    """The checks of the compile stage say the query is wrong, whatever it is
    printed as. They run on a copy; the tree printed is the one parsed."""

    WRONG = "from orders order by -total select region, amount * 2 as total"

    @pytest.mark.parametrize("write", ["duckdb", "asql", "visual_asql"])
    def test_an_error_is_raised_for_every_output(self, write):
        with pytest.raises(ASQLError) as error:
            asql.transpile(self.WRONG, write=write, schema=SHOP)
        assert error.value.code == "ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT"

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_warnings_are_reported(self, write):
        query = "from orders order by created_at select amount as created_at"
        # Without a schema the key is qualified on trust, and a warning says so.
        to_sql = asql.compile(query, write="duckdb")
        written = asql.compile(query, write=write)
        assert [d.code for d in to_sql.diagnostics]
        assert [d.code for d in written.diagnostics] == [
            d.code for d in to_sql.diagnostics
        ]

    def test_the_tree_printed_is_the_one_parsed(self):
        query = "from orders spine by month(created_at) (sum(amount) as revenue)"
        (text,) = asql.transpile(query, write="asql")
        assert "GENERATE_SERIES" not in text


# --- the contract, on every query the repo has ----------------------------------
#
# Whatever a writer prints has to compile, and to the query it was given.
# The corpus is the one `tests/test_baseline.py` records: the operator cases,
# the playground examples and every docs `asql-play` block. Each goes four
# ways: ASQL printed as ASQL; and the DuckDB SQL it compiles to, read as SQL
# and printed as ASQL, and as the visual JSON read back. (ASQL through the
# visual JSON is `test_round_trip_preserves_meaning`.)

# Printed back as something else, or as text that does not compile, by why.
# Each is older than this test (issue 47). Strict: an entry that passes fails
# the test.
_WRONG: dict[str, list[tuple[str, str]]] = {
    "the SQL of `slugify` (REGEXP_REPLACE with a flags argument) is printed as a call ASQL compiles to SQL DuckDB cannot express": [
        ("call_under_contains", "sql_as_asql"),
        ("call_under_contains", "sql_as_json"),
        ("call_under_ends_with", "sql_as_asql"),
        ("call_under_ends_with", "sql_as_json"),
        ("call_under_starts_with", "sql_as_asql"),
        ("call_under_starts_with", "sql_as_json"),
        ("def_body_nested_calls", "sql_as_asql"),
        ("def_body_nested_calls", "sql_as_json"),
        ("docs:coming-from/dbt.md#6", "sql_as_asql"),
        ("docs:coming-from/dbt.md#6", "sql_as_json"),
        ("slugify", "sql_as_asql"),
        ("slugify", "sql_as_json"),
    ],
    "COALESCE under an operator is printed `a ?? b / c` without parentheses, which reads as `a ?? (b / c)`": [
        ("docs:coming-from/dbt.md#2", "sql_as_asql"),
        ("docs:coming-from/dbt.md#8", "sql_as_asql"),
        ("docs:examples.md#37", "asql_as_asql"),
        ("docs:examples.md#37", "sql_as_asql"),
    ],
    "the SQL of a spine (a nested WITH and GENERATE_SERIES) read as SQL: the nested WITH is not printed as it was": [
        ("docs:concepts/guaranteed-groups.md#1", "sql_as_asql"),
        ("docs:concepts/guaranteed-groups.md#1", "sql_as_json"),
        ("docs:concepts/guaranteed-groups.md#2", "sql_as_asql"),
        ("docs:concepts/guaranteed-groups.md#2", "sql_as_json"),
        ("docs:concepts/guaranteed-groups.md#3", "sql_as_asql"),
        ("docs:concepts/guaranteed-groups.md#3", "sql_as_json"),
        ("docs:group_by.md#4", "sql_as_asql"),
        ("docs:group_by.md#4", "sql_as_json"),
        ("docs:index.md#14", "sql_as_asql"),
        ("docs:index.md#14", "sql_as_json"),
        ("playground:spine:Date Spine", "sql_as_asql"),
        ("playground:spine:Date Spine", "sql_as_json"),
        ("playground:spine:Spine with Filters", "sql_as_json"),
        ("playground:spine:Spine with Multiple Dimensions", "sql_as_asql"),
        ("playground:spine:Spine with Multiple Dimensions", "sql_as_json"),
        ("playground:spine:Weekly Spine", "sql_as_asql"),
        ("playground:spine:Weekly Spine", "sql_as_json"),
        ("spine", "sql_as_asql"),
        ("spine", "sql_as_json"),
    ],
    "`running_sum(x) over (...)` is printed with two OVER clauses": [
        ("docs:concepts/pipe-semantics.md#7", "asql_as_asql"),
        ("playground:cohort:Revenue Cohort with Running Total", "asql_as_asql"),
    ],
    "a DATE_TRUNC group key read as SQL gets another automatic alias through the JSON": [
        ("docs:quick_start.md#12", "sql_as_json"),
        ("sql_date_trunc", "sql_as_json"),
        ("week_group", "sql_as_json"),
    ],
    "`per k first by` under a matching `order by` compiles to DISTINCT ON; printed back it is the QUALIFY ROW_NUMBER() form: the same rows, another query": [
        ("docs:quick_start.md#15", "asql_as_asql"),
        ("docs:quick_start.md#15", "sql_as_asql"),
        ("docs:reference/keywords.md#16", "asql_as_asql"),
        ("docs:reference/keywords.md#16", "sql_as_asql"),
        ("docs:syntax/window-functions.md#5", "asql_as_asql"),
        ("docs:syntax/window-functions.md#5", "sql_as_asql"),
        ("docs:window_functions.md#1", "asql_as_asql"),
        ("docs:window_functions.md#1", "sql_as_asql"),
    ],
    "`first(x order by y)` compiles to ARG_MAX; ARG_MAX read back is printed as a call that compiles to FIRST_VALUE() OVER": [
        ("docs:syntax/window-functions.md#3", "asql_as_asql"),
        ("docs:syntax/window-functions.md#3", "sql_as_asql"),
        ("docs:syntax/window-functions.md#4", "asql_as_asql"),
        ("docs:syntax/window-functions.md#4", "sql_as_asql"),
    ],
    "PIVOT read as SQL is printed in a form ASQL does not parse back": [
        ("pivot_after_join", "sql_as_asql"),
        ("pivot_after_limit", "sql_as_asql"),
        ("pivot_parenthesized_source", "sql_as_asql"),
        ("pivot_then_steps", "sql_as_asql"),
    ],
    "a positional parameter (`$1`) is not printed back as one": [
        ("positional_parameter_names", "sql_as_asql"),
        ("positional_parameter_names", "sql_as_json"),
        ("positional_parameter", "sql_as_asql"),
        ("positional_parameter", "sql_as_json"),
    ],
    "a `SET` is not printed, so `week(d)` printed back starts the week on the default day": [
        ("set_after_def", "asql_as_asql"),
        ("set_before_def", "asql_as_asql"),
        ("set_before_query", "asql_as_asql"),
        ("set_between_statements", "asql_as_asql"),
    ],
    "the week-start arithmetic read as SQL is printed as a group key with nothing after `group by`": [
        ("set_after_def", "sql_as_asql"),
        ("set_before_def", "sql_as_asql"),
        ("set_before_query", "sql_as_asql"),
        ("set_between_statements", "sql_as_asql"),
    ],
    "the week-start arithmetic read as SQL loses its alias in the JSON's group key": [
        ("set_after_def", "sql_as_json"),
        ("set_before_def", "sql_as_json"),
        ("set_before_query", "sql_as_json"),
        ("set_between_statements", "sql_as_json"),
    ],
    "JOIN ... USING is printed as ON (issue 47): the same rows where the key is not selected twice, another query": [
        ("sql_join_using", "asql_as_asql"),
        ("sql_join_using", "sql_as_asql"),
    ],
    # PR 49 x PR 53: DuckDB's DATE_DIFF counts unit boundaries; read as SQL
    # it is printed as the difference of the truncated values, which ASQL
    # compiles to its whole-unit SQL over them. The numbers are the same
    # (test_a_boundary_count_printed_back_counts_the_same runs both).
    "a DuckDB DATE_DIFF read as SQL is printed as the whole units between the truncated values: the same numbers, another query": [
        ("datediff", "sql_as_asql"),
        ("datediff", "sql_as_json"),
        ("docs:examples.md#36", "sql_as_asql"),
        ("docs:examples.md#36", "sql_as_json"),
        ("docs:examples.md#37", "sql_as_json"),
        ("docs:examples.md#38", "sql_as_asql"),
        ("docs:examples.md#38", "sql_as_json"),
        ("docs:examples.md#39", "sql_as_asql"),
        ("docs:examples.md#39", "sql_as_json"),
        ("playground:cohort:User Retention Cohort", "sql_as_asql"),
        ("playground:cohort:User Retention Cohort", "sql_as_json"),
        ("playground:cohort:Revenue Cohort with Running Total", "sql_as_asql"),
        ("playground:cohort:Revenue Cohort with Running Total", "sql_as_json"),
        ("playground:cohort:Retention with Period Filter", "sql_as_asql"),
        ("playground:cohort:Retention with Period Filter", "sql_as_json"),
        ("playground:cohort:Segmented Cohorts", "sql_as_asql"),
        ("playground:cohort:Segmented Cohorts", "sql_as_json"),
    ],
    "`string_agg(a, ',' order by b)` is printed with the separator after the ORDER BY, which reads it as a second sort key": [
        ("string_agg_forms", "asql_as_asql"),
        ("string_agg_forms", "sql_as_asql"),
        ("string_agg_order", "asql_as_asql"),
        ("string_agg_order", "sql_as_asql"),
    ],
}
PRINTED_BACK_WRONG: dict[tuple[str, str], str] = {
    case: reason for reason, cases in _WRONG.items() for case in cases
}


def _corpus_settings(query: str) -> dict[str, object]:
    return _settings(_SCHEMA if _needs_schema(query) else None)


def _to_duckdb(query: str, **settings: object) -> list[str] | None:
    """The statements `query` compiles to; None when it does not compile."""
    try:
        compiled = asql.transpile(query, write="duckdb", **settings)
    except (ASQLError, sqlglot.errors.SqlglotError, ValueError):
        return None
    return [sql for sql in compiled if not _only_a_comment(sql)]


def _day_of_month(node: exp.Expr) -> exp.Expr:
    # DAY(x) is EXTRACT(DAY FROM x), which is how ASQL writes the SQL
    # function back (`day(x)` is ASQL's truncation to the day).
    if isinstance(node, exp.Day):
        return exp.Extract(this=exp.var("DAY"), expression=node.this)
    return node


def _trees(statements: list[str]) -> list[exp.Expr]:
    return [_normalize(sql, "duckdb").transform(_day_of_month) for sql in statements]


class _Refused(Exception):
    """The writer said, with a code, that it has no ASQL for the query."""


# A writer that cannot print a query says so; it does not print another.
# These are the queries of the corpus a writer refuses, each with the code
# it gives: a query that starts to be refused, or is refused with another
# code, fails.
REFUSED: dict[tuple[str, str], str] = {
    ("limit_percent", "asql_as_asql"): "ERR-SQL-LIMIT-VARIANT",
    ("limit_percent", "sql_as_asql"): "ERR-SQL-LIMIT-VARIANT",
    ("limit_percent_sql", "asql_as_asql"): "ERR-SQL-LIMIT-VARIANT",
    ("limit_percent_sql", "sql_as_asql"): "ERR-SQL-LIMIT-VARIANT",
    ("fetch_with_ties", "asql_as_asql"): "ERR-SQL-LIMIT-VARIANT",
    ("sql_extend_grouped", "asql_as_asql"): "ERR-SQL-ALL-SHORTHAND",
    ("sql_extend_grouped", "sql_as_asql"): "ERR-SQL-ALL-SHORTHAND",
}


def _written(write: t.Callable[[], list[str]]) -> list[str]:
    try:
        return [text for text in write() if not _only_a_comment(text)]
    except ASQLCompilationError as error:
        if error.code:
            raise _Refused(error.code) from error
        raise


Printed = tuple[list[str], list[str], list[str]]


def _asql_as_asql(query: str) -> Printed | None:
    settings = _corpus_settings(query)
    expected = _to_duckdb(query, **settings)
    if expected is None:
        return None
    printed = _written(lambda: asql.transpile(query, write="asql", **settings))
    again = [
        sql
        for text in printed
        for sql in asql.transpile(text, write="duckdb", **settings)
    ]
    return printed, again, expected


def _sql_read_back(query: str, way: str) -> Printed | None:
    """The DuckDB SQL of `query`, written as ASQL (`sql_as_asql`) or as the
    visual JSON and back (`sql_as_json`), compiled again; against the SQL
    itself, through sqlglot alone."""
    statements = _to_duckdb(query, **_corpus_settings(query))
    if statements is None:
        return None

    def through_json(sql: str) -> list[str]:
        written = sqlglot.transpile(sql, read="duckdb", write="visual_asql")
        return [json_to_asql(json.loads(js)) for js in written]

    printed: list[str] = []
    for sql in statements:
        if way == "sql_as_asql":
            printed += _written(
                lambda sql=sql: sqlglot.transpile(sql, read="duckdb", write="asql")
            )
        else:
            printed += _written(lambda sql=sql: through_json(sql))
    again = [sql for text in printed for sql in asql.transpile(text, write="duckdb")]
    expected = [
        same
        for sql in statements
        for same in sqlglot.transpile(sql, read="duckdb", write="duckdb")
    ]
    return printed, again, expected


WAYS = {
    "asql_as_asql": _asql_as_asql,
    "sql_as_asql": lambda query: _sql_read_back(query, "sql_as_asql"),
    "sql_as_json": lambda query: _sql_read_back(query, "sql_as_json"),
}


def _printed_back(name: str, query: str, way: str) -> None:
    expected_code = REFUSED.get((name, way))
    try:
        found = WAYS[way](query)
    except _Refused as refused:
        if str(refused) != expected_code:
            raise  # not a refusal the list has: an error (also for an xfail)
        pytest.skip(f"the writer refuses it: {refused}")
    assert expected_code is None, f"listed as refused with {expected_code}"
    if found is None:
        pytest.skip("the query does not compile to DuckDB")
    printed, again, expected = found
    assert _trees(again) == _trees(expected), "\n".join(
        ["--- query ---", query, "--- printed ---", *printed]
        + ["--- compiles to ---", *again, "--- expected ---", *expected]
    )


@pytest.mark.parametrize("way", list(WAYS))
@pytest.mark.parametrize(("name", "query"), CASES, ids=[c[0] for c in CASES])
def test_every_query_printed_back_compiles_to_the_same(name, query, way):
    reason = PRINTED_BACK_WRONG.get((name, way))
    if reason is None:
        _printed_back(name, query, way)
        return
    with pytest.raises((ASQLError, sqlglot.errors.SqlglotError, AssertionError)):
        _printed_back(name, query, way)
    pytest.xfail(reason)


def test_the_list_of_wrong_ones_names_cases_that_exist():
    names = {name for name, _ in CASES}
    assert {name for name, _ in REFUSED} <= names
    assert not set(REFUSED) & set(PRINTED_BACK_WRONG)
    assert {name for name, _ in PRINTED_BACK_WRONG} <= names
    assert {way for _, way in PRINTED_BACK_WRONG} <= set(WAYS)


_INSTANTS = [
    "2024-01-31 23:00",
    "2024-02-01 00:30",
    "2023-12-31 12:00",
    "2024-01-01 00:00",
    "2024-02-29 08:00",
    "2025-02-28 09:00",
    "2024-04-30 23:59",
    "2020-06-15 10:10",
    "2024-06-15 10:09",
]


@pytest.mark.parametrize(
    "unit", ["YEAR", "QUARTER", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"]
)
def test_a_boundary_count_printed_back_counts_the_same(unit):
    """DuckDB's DATE_DIFF, printed as ASQL (`DATEDIFF(month(e), month(s),
    MONTH)`, PR 49) and compiled again, gives the numbers DuckDB's own did,
    in both directions and across month ends, year ends and a leap day."""
    import duckdb

    con = duckdb.connect()
    con.sql("CREATE TABLE t (s TIMESTAMP, e TIMESTAMP)")
    con.executemany(
        "INSERT INTO t VALUES (?, ?)", [(a, b) for a in _INSTANTS for b in _INSTANTS]
    )
    sql = f"SELECT DATE_DIFF('{unit}', s, e) AS n FROM t ORDER BY s, e"
    (text,) = sqlglot.transpile(sql, read="duckdb", write="asql")
    (again,) = asql.transpile(text, write="duckdb")
    assert con.sql(again).fetchall() == con.sql(sql).fetchall(), text
