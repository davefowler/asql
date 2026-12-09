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
    assert call.args["modifiers"].name == "gi"
    (sql,) = asql.transpile("from t select regexp_replace(a, 'x', 'y', 'gi') as b")
    con = duckdb.connect()
    con.sql("create table t as select 'XxX' as a")
    assert con.sql(sql).fetchall() == [("yyy",)]


def test_a_number_is_still_a_position() -> None:
    call = _call("from t select regexp_replace(a, 'x', 'y', 2) as b")
    assert call.args["position"].name == "2"
    assert call.args.get("modifiers") is None
