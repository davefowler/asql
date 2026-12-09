"""`regexp_replace(text, pattern, replacement, 'flags')`.

ASQL's `regexp_replace` replaces every match. DuckDB and PostgreSQL say so
with a fourth argument, `'g'`, which is what `slugify(name)` compiles to
there. SQL → ASQL prints the call as it is, and ASQL read the fourth
argument as sqlglot's default does, a start position: `'g'` as a position is
refused by DuckDB's generator ("REGEXP_REPLACE with non-literal position"),
and before that was printed for PostgreSQL as `..., 'g', 'g')`.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError

TARGETS = ["duckdb", "postgres", "snowflake", "bigquery", "mysql"]


def _round_trip(query: str, target: str = "duckdb") -> tuple[str, str]:
    (sql,) = asql.transpile(query)
    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    return asql.transpile(query, write=target)[0], asql.transpile(
        printed, write=target
    )[0]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize(
    "query",
    [
        "from users select slugify(name) as s",
        "from users select regexp_replace(name, 'a+', 'b') as s",
    ],
)
def test_reads_back_from_duckdb_sql_as_the_same_query(query: str, target: str) -> None:
    direct, back = _round_trip(query, target)

    def tree(sql: str) -> exp.Expr:
        parsed = sqlglot.parse_one(sql, read=target)
        for trim in parsed.find_all(exp.Trim):
            # `TRIM(BOTH x FROM y)` is `TRIM(x FROM y)`.
            if str(trim.args.get("position") or "BOTH").upper() == "BOTH":
                trim.set("position", None)
        return parsed

    assert tree(back) == tree(direct)


def test_slugify_round_trip_returns_the_same_rows() -> None:
    con = duckdb.connect()
    con.sql(
        "create table users as select * from (values ('Ada  Lovelace!'), "
        "('--Grace Hopper--'), (NULL), ('a.b.c')) t(name)"
    )
    direct, back = _round_trip("from users select slugify(name) as s")
    rows = con.sql(direct).fetchall()
    assert rows == [("ada-lovelace",), ("grace-hopper",), (None,), ("a-b-c",)]
    assert con.sql(back).fetchall() == rows


def _call(query: str) -> exp.RegexpReplace:
    tree = sqlglot.parse_one(query, read=asql.ASQL)
    call = tree.find(exp.RegexpReplace)
    assert call is not None
    return call


def test_a_global_flag_is_what_the_call_already_means() -> None:
    assert _call("from t select regexp_replace(a, 'x', 'y', 'g') as b") == _call(
        "from t select regexp_replace(a, 'x', 'y') as b"
    )


def test_other_flags_are_flags_not_a_position() -> None:
    call = _call("from t select regexp_replace(a, 'x', 'y', 'gi') as b")
    assert call.args.get("position") is None
    # `g` is what the call means already; `i` is the flag.
    assert call.args["modifiers"].name == "i"
    (sql,) = asql.transpile("from t select regexp_replace(a, 'x', 'y', 'gi') as b")
    con = duckdb.connect()
    con.sql("create table t as select 'XxX' as a")
    assert con.sql(sql).fetchall() == [("yyy",)]


def test_a_number_is_still_a_position() -> None:
    call = _call("from t select regexp_replace(a, 'x', 'y', 2) as b")
    assert call.args["position"].name == "2"
    assert call.args.get("modifiers") is None


# -- flags, by target ----------------------------------------------------------
#
# The rule: `g` says what the call already means and is never a flag of its
# own. Any other flag is written where the target takes flags in that
# argument (DuckDB, PostgreSQL), with one `g`. Every other target reads a
# fourth argument as a position, or has no flags: the query is refused, and
# the fix (the flag written in the pattern) compiles everywhere.

TAKE_FLAGS = ["duckdb", "postgres"]
OTHERS = [
    "snowflake",
    "mysql",
    "bigquery",
    "sqlite",
    "redshift",
    "trino",
    "spark",
    "databricks",
    "tsql",
    "oracle",
    "clickhouse",
]
FLAGS = ["i", "gi", "ig", "m", "gim"]


def _flags(sql: str, target: str) -> str | None:
    call = sqlglot.parse_one(sql, read=target).find(exp.RegexpReplace)
    assert call is not None
    assert len(call.expressions) == 0 and call.args.get("position") is None, sql
    modifiers = call.args.get("modifiers")
    return modifiers.name if modifiers is not None else None


@pytest.mark.parametrize("target", [*TAKE_FLAGS, *OTHERS])
def test_the_global_flag_alone_compiles_everywhere_as_the_plain_call(
    target: str,
) -> None:
    assert asql.transpile(
        "from t select regexp_replace(a, 'x', 'y', 'g') as b", write=target
    ) == asql.transpile("from t select regexp_replace(a, 'x', 'y') as b", write=target)


@pytest.mark.parametrize("flags", FLAGS)
@pytest.mark.parametrize("target", TAKE_FLAGS)
def test_flags_are_written_once_where_the_target_takes_them(
    target: str, flags: str
) -> None:
    (sql,) = asql.transpile(
        f"from t select regexp_replace(a, 'x', 'y', '{flags}') as b", write=target
    )
    written = _flags(sql, target)
    assert written is not None
    assert sorted(written) == sorted(set(flags) | {"g"}), sql


@pytest.mark.parametrize("flags", FLAGS)
@pytest.mark.parametrize("target", OTHERS)
def test_flags_are_refused_where_the_argument_is_not_flags(
    target: str, flags: str
) -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile(
            f"from t select regexp_replace(a, 'x', 'y', '{flags}') as b", write=target
        )
    assert refused.value.code == "ERR-TARGET-REGEXP-FLAGS"
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.fix is not None
    assert target in diagnostic.message
    # What any regular expression reads is said first, for the flags it can
    # be said for; then the flags the query gave, inside the pattern, for
    # the engines whose documentation has that.
    kept = flags.replace("g", "")
    assert diagnostic.fix.index("[A-Za-z]") < diagnostic.fix.index(f"(?{kept})")
    assert "[\\s\\S]" in diagnostic.fix
    assert "every engine" not in diagnostic.fix


def test_the_advice_claims_only_what_the_engines_document() -> None:
    """`(?i)` is not in the documentation of Snowflake, Oracle or Redshift:
    the page says so, and the function's own description does not promise it
    for every target."""
    from asql.stdlib import REGISTRY
    from asql.stdlib.diagnostics.targets import TARGET_REGEXP_FLAGS

    doc = TARGET_REGEXP_FLAGS.doc
    for engine in ("Snowflake", "Oracle", "Redshift"):
        assert engine in doc[doc.index("(?i)") :]
    assert "all of them" not in doc
    described = REGISTRY.functions["REGEXP_REPLACE"].doc
    assert "every target" not in described
    assert "[A-Za-z]" in described


@pytest.mark.parametrize("target", [*TAKE_FLAGS, *OTHERS])
def test_the_flag_in_the_pattern_compiles_everywhere(target: str) -> None:
    (sql,) = asql.transpile(
        "from t select regexp_replace(a, '(?i)x', 'y') as b", write=target
    )
    assert "(?i)x" in sql


@pytest.mark.parametrize(
    "call",
    [
        "regexp_replace(a, 'x', 'y', 'i')",
        "regexp_replace(a, 'x', 'y', 'gi')",
        "regexp_replace(a, '(?i)x', 'y')",
    ],
)
def test_ignoring_case_replaces_every_match_on_duckdb_and_postgres(call: str) -> None:
    from asql.testing.executors import EXECUTORS, get_available_executors

    for target in TAKE_FLAGS:
        if target not in get_available_executors():
            continue
        executor = EXECUTORS[target]()
        executor.setup()
        try:
            executor.create_table("t", {"a": "TEXT"}, [("XxAx",)])
            (sql,) = asql.transpile(f"from t select {call} as b", write=target)
            assert executor.execute(sql) == [("yyAy",)], sql
        finally:
            executor.teardown()
