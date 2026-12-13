"""SQL in a query is the database's own: what "passes through" means.

Generated from sqlglot's own list of functions (`exp.ALL_FUNCTIONS`): each
is written out with a column for every argument it needs, and

- compiled inside an ASQL query for DuckDB, PostgreSQL, MySQL, SQLite,
  Snowflake and BigQuery, where the SQL of the expression must be what
  sqlglot alone writes for that target;
- read from each of those dialects into ASQL and compiled back for the same
  dialect, where the tree must be the one sqlglot alone gives.

A function is exempt by rule, not by name, when the ASQL that holds it is
ASQL's own spelling: it parses to one of ASQL's node classes
(`asql/expressions.py`), or its name is a function ASQL registers (`month`,
`datediff`, `first`). Where sqlglot would write the SQL with a warning that
part of it is lost, ASQL refuses, and that is the expected outcome.
Everything else that differs is named below with its reason, and an entry
that no longer differs fails.

The expressions are in sqlglot's generic spelling, which is what ASQL's
parser reads function names by (it is not DuckDB's: `list_contains` is not
a function ASQL knows the node of).
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError

import asql
from asql import expressions as own
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError, ASQLDialectError, ASQLError

TARGETS = ["duckdb", "postgres", "mysql", "sqlite", "snowflake", "bigquery"]
REGISTERED = set(ASQL.REGISTRY.functions)


def _filled(node: type[exp.Expr]) -> exp.Expr:
    """`node` with a column for each argument it requires."""
    args: dict[str, object] = {}
    for name, required in node.arg_types.items():
        if required or name == "expressions":
            column = exp.column("a" if name == "this" else name)
            args[name] = [column] if name == "expressions" else column
    return node(**args)


def _generic(node: type[exp.Expr]) -> str | None:
    """The function as generic SQL that sqlglot reads back and writes for
    every target (three of its own generators fail on a bare DATETIME(),
    TIME() or TIMESTAMP()), or None."""
    try:
        text = _filled(node).sql()
        tree = sqlglot.parse_one(f"SELECT {text} AS x FROM t")
        for target in TARGETS:
            tree.sql(dialect=target)
    except (SqlglotError, TypeError, AttributeError, NotImplementedError):
        return None
    return text


FUNCTIONS = {
    node.__name__: text
    for node in sorted(exp.ALL_FUNCTIONS, key=lambda node: node.__name__)
    if (text := _generic(node)) is not None
}
# What the reviews of this change found rewritten that the query wrote as
# SQL: each is the database's own, on a list or with a literal part too.
WRITTEN_AS_SQL = {
    "contains on a list": "CONTAINS(ids, 2)",
    "contains": "CONTAINS(a, b)",
    "starts_with": "STARTS_WITH(a, b)",
    "ends_with": "ENDS_WITH(a, b)",
    "extract with a string part": "EXTRACT('year' FROM d)",
    "extract week": "EXTRACT(WEEK FROM d)",
    "extract dow": "EXTRACT(DOW FROM d)",
    "extract quarter": "EXTRACT(QUARTER FROM d)",
    "greatest": "GREATEST(a, b)",
    "least": "LEAST(a, b, c)",
    "regexp_like": "REGEXP_LIKE(a, 'x')",
    "left": "LEFT(s, 2)",
    "right": "RIGHT(s, n)",
    "left of right": "LEFT(RIGHT(s, 3), 1)",
    "cast to an integer": "CAST(x AS INT)",
}
CASES = FUNCTIONS | WRITTEN_AS_SQL


def _is_asqls_own(text: str) -> bool:
    """Whether ASQL reads `text` as a spelling of its own."""
    tree = sqlglot.parse_one(f"from t select {text} as x", read="asql")
    if tree.find(*own.OWN) is not None:
        return True
    return any(
        (call.name if isinstance(call, exp.Anonymous) else call.sql_name()).upper()
        in REGISTERED
        for call in sqlglot.parse_one(f"SELECT {text} AS x FROM t").find_all(exp.Func)
    )


def _as_sqlglot_writes(text: str, target: str) -> str | None:
    """The statement as sqlglot alone writes it; None where it would warn
    that the target cannot express part of it."""
    try:
        return sqlglot.transpile(
            f"SELECT {text} AS x FROM t",
            write=target,
            unsupported_level=ErrorLevel.RAISE,
        )[0]
    except SqlglotError:
        return None


# name → why ASQL does not give what sqlglot alone does. Each is how the base
# branch already read or wrote it, unless it says otherwise.
COMPILED_OTHERWISE: dict[str, str] = {
    # ASQL's grammar reads the text as something else.
    "ArrayContainedBy": "`<@` is not an operator of ASQL's grammar",
    "JSONBContainsTopKey": "`a ? b` is ASQL's ternary",
    "First": "`first(x)` needs `order by` in ASQL's grammar",
    "CurrentCatalog": "a bare CURRENT_CATALOG is read as a column name",
    "Localtime": "a bare LOCALTIME is read as a column name",
    "Localtimestamp": "a bare LOCALTIMESTAMP is read as a column name",
    "SessionUser": "a bare SESSION_USER is read as a column name",
    "Last": "`last` is ASQL's word; BigQuery gets it in lower case",
    # ASQL refuses, with a code, what sqlglot writes as SQL that fails or
    # means something else on the target.
    "Convert": "TRY_CAST where the target has none is ERR-TARGET-NO-TRY-CAST",
    "TryCast": "TRY_CAST where the target has none is ERR-TARGET-NO-TRY-CAST",
    "ConvertTimezone": (
        "SQLite has no time zones: ERR-TARGET-NO-TIME-ZONES (this change); "
        "sqlglot writes AT TIME ZONE, which SQLite does not parse"
    ),
    "Lag": "a window function with no ORDER BY is ERR-WINDOW-NEEDS-ORDER",
    "Lead": "a window function with no ORDER BY is ERR-WINDOW-NEEDS-ORDER",
}


def _expectations() -> list[tuple[str, str]]:
    return [(name, target) for name in CASES for target in TARGETS]


@pytest.mark.parametrize(("name", "target"), _expectations())
def test_sql_in_a_query_is_written_as_sqlglot_writes_it(name: str, target: str) -> None:
    text = CASES[name]
    try:
        if _is_asqls_own(text):
            return
        got: str | None = asql.transpile(f"from t select {text} as x", write=target)[0]
    except ASQLDialectError:
        got = None  # refused for the target
    except (ASQLError, SqlglotError):
        got = "ASQL does not read it"
    want = _as_sqlglot_writes(text, target)
    if name in COMPILED_OTHERWISE:
        return
    assert got == want


def test_every_exception_still_is_one() -> None:
    """An entry of `COMPILED_OTHERWISE` that compiles as sqlglot writes it
    on every target has no reason to be there."""
    stale = []
    for name in COMPILED_OTHERWISE:
        text, differs = CASES[name], False
        for target in TARGETS:
            try:
                got: str | None = asql.transpile(
                    f"from t select {text} as x", write=target
                )[0]
            except (ASQLError, SqlglotError):
                got = None
            differs = differs or got != _as_sqlglot_writes(text, target)
        if not differs:
            stale.append(name)
    assert stale == []


# -- SQL → ASQL → SQL, on the same database ------------------------------------

# Refusals this change makes, each because the ASQL text would mean
# something else than the SQL did.
REFUSED_ON_THE_WAY_IN = {
    "MonthsBetween": "fractional months; ASQL's `months_between` is whole months",
    "Max": "DuckDB's MAX(x, n), the n largest; ASQL's `max(a, b)` is of two values",
    "Min": "DuckDB's MIN(x, n), the n smallest; ASQL's `min(a, b)` is of two values",
}
# Written as ASQL, then refused for the database it came from.
REFUSED_ON_THE_WAY_BACK = {
    ("ConvertTimezone", "sqlite"): (
        "sqlglot writes AT TIME ZONE for SQLite, which has no time zones and "
        "does not parse it: ERR-TARGET-NO-TIME-ZONES"
    ),
}


def _round_trip(name: str, dialect: str) -> tuple[object, object] | None:
    """(the tree sqlglot gives, the tree back from ASQL), or None where
    sqlglot cannot write the function for the dialect and read it back."""
    try:
        text = _filled(getattr(exp, name)).sql(
            dialect=dialect, unsupported_level=ErrorLevel.RAISE
        )
        sql = f"SELECT {text} AS x FROM t"
        want = sqlglot.parse_one(
            sqlglot.transpile(
                sql, read=dialect, write=dialect, unsupported_level=ErrorLevel.RAISE
            )[0],
            read=dialect,
        )
    except (SqlglotError, TypeError, AttributeError, NotImplementedError, ValueError):
        return None
    try:
        written = asql.transpile(sql, read=dialect, write="asql")[0]
    except ASQLCompilationError as refused:
        return want, refused.code
    try:
        back = asql.transpile(written, write=dialect)[0]
        return want, sqlglot.parse_one(back, read=dialect)
    except (ASQLError, SqlglotError) as failed:
        return want, type(failed).__name__


def _comes_back_otherwise() -> set[tuple[str, str]]:
    return {
        (name, dialect)
        for name in FUNCTIONS
        for dialect in TARGETS
        if (trip := _round_trip(name, dialect)) is not None and trip[0] != trip[1]
    }


def test_sql_read_into_asql_comes_back_the_same() -> None:
    """Every function sqlglot can write for a dialect, read into ASQL and
    compiled for that dialect again, is the tree sqlglot gives; or it is
    refused on the way in; or it is one the base branch's SQL → ASQL
    printer already brought back otherwise (`ON_THE_BASE_BRANCH`)."""
    from .passthrough_on_base import ON_THE_BASE_BRANCH

    otherwise = _comes_back_otherwise()
    refused = {
        (name, dialect)
        for name, dialect in otherwise
        if name in REFUSED_ON_THE_WAY_IN
        and _round_trip(name, dialect)[1] == "ERR-NO-ASQL-SPELLING"  # type: ignore[index]
    }
    assert otherwise - refused - set(REFUSED_ON_THE_WAY_BACK) - ON_THE_BASE_BRANCH == (
        set()
    )
