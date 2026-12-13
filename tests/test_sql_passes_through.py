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
from asql.errors import ASQLDialectError, ASQLError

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


def _comes_back(name: str, dialect: str) -> str | None:
    """How the function comes back from ASQL where that is not the tree
    sqlglot gives: the SQL, or the code or kind of the error. None where it
    is that tree, or sqlglot cannot write the function for the dialect."""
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
        back = asql.transpile(written, write=dialect)[0]
        if sqlglot.parse_one(back, read=dialect) == want:
            return None
    except ASQLError as refused:
        return refused.code or type(refused).__name__
    except SqlglotError as failed:
        return type(failed).__name__
    return back


def comes_back_otherwise() -> dict[tuple[str, str], str]:
    return {
        (name, dialect): outcome
        for name in FUNCTIONS
        for dialect in TARGETS
        if (outcome := _comes_back(name, dialect)) is not None
    }


# What this change makes of a round trip, where the base branch made
# something else of it: (function, dialect) → (the outcome now, why).
CHANGED_HERE: dict[tuple[str, str], tuple[str, str]] = {
    ("ConvertTimezone", "sqlite"): (
        "ERR-TARGET-NO-TIME-ZONES",
        "sqlglot writes AT TIME ZONE for SQLite, which does not parse it",
    ),
    ("Day", "sqlite"): (
        "SELECT CAST(STRFTIME('%d', a) AS INTEGER) AS x FROM t",
        "`day(d)` is ASQL's; SQLite has no EXTRACT, which was written before",
    ),
    ("DayOfMonth", "sqlite"): (
        "SELECT CAST(STRFTIME('%d', a) AS INTEGER) AS x FROM t",
        "`day of month d` is ASQL's; SQLite has no EXTRACT",
    ),
    ("DayOfYear", "sqlite"): (
        "SELECT CAST(STRFTIME('%j', a) AS INTEGER) AS x FROM t",
        "`day of year d` is ASQL's; SQLite has no EXTRACT",
    ),
    ("Max", "duckdb"): (
        "ERR-NO-ASQL-SPELLING",
        "DuckDB's MAX(x, n), the n largest; in ASQL two arguments are two values",
    ),
    ("Min", "duckdb"): (
        "ERR-NO-ASQL-SPELLING",
        "DuckDB's MIN(x, n), the n smallest; in ASQL two arguments are two values",
    ),
    ("Month", "sqlite"): (
        "SELECT CAST(STRFTIME('%m', a) AS INTEGER) AS x FROM t",
        "`month of year d` is ASQL's; SQLite has no EXTRACT",
    ),
    ("MonthsBetween", "bigquery"): (
        "ERR-NO-ASQL-SPELLING",
        "fractional months; ASQL's `months_between` is whole months",
    ),
    ("MonthsBetween", "mysql"): (
        "ERR-NO-ASQL-SPELLING",
        "fractional months; ASQL's `months_between` is whole months",
    ),
    ("MonthsBetween", "postgres"): (
        "ERR-NO-ASQL-SPELLING",
        "fractional months; ASQL's `months_between` is whole months",
    ),
    ("MonthsBetween", "snowflake"): (
        "ERR-NO-ASQL-SPELLING",
        "fractional months; ASQL's `months_between` is whole months",
    ),
    ("MonthsBetween", "sqlite"): (
        "ERR-NO-ASQL-SPELLING",
        "fractional months; ASQL's `months_between` is whole months",
    ),
    ("Quarter", "sqlite"): (
        "SELECT ((CAST(STRFTIME('%m', a) AS INTEGER) + 2) / 3) AS x FROM t",
        "`quarter of year d` is ASQL's; SQLite has no EXTRACT",
    ),
    ("WeekOfYear", "mysql"): (
        "SELECT WEEKOFYEAR(CAST(a AS DATE)) AS x FROM t",
        "the ISO week by name, so `week of year d`, written as the target's ISO week",
    ),
    ("WeekOfYear", "snowflake"): (
        "SELECT DATE_PART(WEEKISO, a) AS x FROM t",
        "the ISO week by name, so `week of year d`, written as the target's ISO week",
    ),
    ("WeekOfYear", "sqlite"): (
        "SELECT ((CAST(STRFTIME('%j', DATE(a, '-3 days', 'weekday 4')) AS INTEGER) - 1) / 7 + 1) AS x FROM t",
        "the ISO week by name, so `week of year d`, written as the target's ISO week",
    ),
}


def test_sql_read_into_asql_comes_back_the_same() -> None:
    """Every function sqlglot can write for a dialect, read into ASQL and
    compiled for that dialect again, is the tree sqlglot gives. Where it is
    not, the outcome is the one recorded from the base branch
    (`ON_THE_BASE_BRANCH`: its SQL → ASQL printer's own differences), or
    the one `CHANGED_HERE` names with its reason. A pair that comes back
    another way than recorded fails, and so does one that now comes back
    right: its entry is to be removed."""
    from .passthrough_on_base import ON_THE_BASE_BRANCH

    expected = dict(ON_THE_BASE_BRANCH)
    for pair, (outcome, _why) in CHANGED_HERE.items():
        expected[pair] = outcome
    assert comes_back_otherwise() == expected
