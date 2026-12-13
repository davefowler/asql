"""`unpivot` for a target without UNPIVOT, over every kind of source.

The rewrite names every column of the rows it reads, so it is written only
where they are all known. The grid is source kind by schema by target, and
each cell has one of two outcomes: the rows DuckDB's own UNPIVOT returns
(run on SQLite for SQLite; for the others the target's SQL re-read by
sqlglot and run on DuckDB), or ERR-TARGET-UNPIVOT-NEEDS-COLUMNS, whose fix
compiles. There is no third: no SQL the target rejects, no rows that differ,
no other error.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLError

TARGETS = ["sqlite", "postgres", "mysql", "clickhouse", "trino"]

# How the tables spell the unpivoted columns, and how a query writes them.
SPELLINGS: dict[str, tuple[list[str], list[str]]] = {
    "lowercase": (["jan", "feb"], ["jan", "feb"]),
    "mixed case": (["Jan", "FEB"], ["jan", "feb"]),
    "quoted": (["Jan Sales", "feb-2"], ["`Jan Sales`", "`feb-2`"]),
}
# The schema given, by the spelling of the tables it is a schema of.
SCHEMAS = [
    ("none", "lowercase"),
    ("none", "mixed case"),
    *((name, name) for name in SPELLINGS),
]

ROWS = [(1, "north", 10, 20), (2, "south", None, 5), (3, "north", None, None)]

# Source kinds: {c} is the unpivoted columns as the query writes them.
UNPIVOT = "unpivot {c} into month, value"
SOURCES = {
    "table": f"from m {UNPIVOT}",
    "table, columns picked after": f"from m {UNPIVOT} select id, month, value",
    "aliased table": f"from m as x {UNPIVOT} select id, month, value",
    "subquery with an alias": f"from (from m where id < 3) as s {UNPIVOT}",
    "subquery with no alias": f"from (from m where id < 3) {UNPIVOT} select month, value",
    "stashed stage": f"from m where id < 3 stash as kept {UNPIVOT}",
    "step that reads the columns": f"from m select id, {{c}} {UNPIVOT}",
    "step that names the columns": f"from m select id, {{named}} {UNPIVOT}",
    "join, no shared name": f"from m & other on other.oid = m.id {UNPIVOT}",
    "join, a shared name": f"from m & names on names.id = m.id {UNPIVOT}",
    "join, then the columns named": (
        f"from m & names on names.id = m.id select m.id, label, {{named}} {UNPIVOT}"
    ),
}
# The kinds whose columns ASQL knows with no schema (each unpivoted one is
# named with `as`: one a step only reads has the table's name for it), and
# the ones it does not know with one: a `*` over a join is two columns `id`.
NAMED = {"step that names the columns", "join, then the columns named"}
NEVER = {"join, a shared name"}


def _schema(spelling: str) -> dict[str, t.Any]:
    return {
        "tables": {
            "m": {"columns": ["id", "region", *SPELLINGS[spelling][0]]},
            "names": {"columns": ["id", "label"]},
            "other": {"columns": ["oid", "note"]},
        }
    }


def _create(execute: t.Callable[[str], t.Any], spelling: str) -> None:
    first, second = (f'"{name}"' for name in SPELLINGS[spelling][0])
    execute(
        f"CREATE TABLE m (id INTEGER, region VARCHAR(9), {first} INTEGER, {second} INTEGER)"
    )
    execute("CREATE TABLE names (id INTEGER, label VARCHAR(9))")
    execute("CREATE TABLE other (oid INTEGER, note VARCHAR(9))")
    for row in ROWS:
        values = ", ".join("NULL" if value is None else repr(value) for value in row)
        execute(f"INSERT INTO m VALUES ({values})")
        execute(f"INSERT INTO names VALUES ({row[0]}, 'n{row[0]}')")
        execute(f"INSERT INTO other VALUES ({row[0]}, 'o{row[0]}')")


@pytest.fixture(scope="module")
def databases() -> dict[str, tuple[duckdb.DuckDBPyConnection, sqlite3.Connection]]:
    made = {}
    for spelling in SPELLINGS:
        duck, lite = duckdb.connect(), sqlite3.connect(":memory:")
        _create(duck.execute, spelling)
        _create(lite.execute, spelling)
        made[spelling] = (duck, lite)
    return made


def _same(rows: t.Iterable[t.Sequence[t.Any]]) -> list[tuple[str, ...]]:
    return sorted(tuple(repr(value) for value in row) for row in rows)


def _compiled(
    query: str, target: str, schema: dict[str, t.Any] | None
) -> tuple[str, ASQLError | None]:
    try:
        return asql.transpile(query, write=target, schema=schema)[0], None
    except ASQLError as refused:
        return "", refused


CELLS = [
    pytest.param(
        kind, schema, spelling, target, id=f"{kind} / {schema}, {spelling} / {target}"
    )
    for kind in SOURCES
    for schema, spelling in SCHEMAS
    for target in TARGETS
]


@pytest.mark.parametrize(("kind", "schema", "spelling", "target"), CELLS)
def test_a_cell_is_duckdb_s_rows_or_the_coded_refusal(
    databases: dict[str, tuple[duckdb.DuckDBPyConnection, sqlite3.Connection]],
    kind: str,
    schema: str,
    spelling: str,
    target: str,
) -> None:
    duck, lite = databases[spelling]
    labels, written = SPELLINGS[spelling]
    named = ", ".join(f"{column} as {column}" for column in written)
    query = SOURCES[kind].format(c=", ".join(written), named=named)
    given = None if schema == "none" else _schema(spelling)
    known = kind in NAMED or (given is not None and kind not in NEVER)

    sql, refused = _compiled(query, target, given)
    if refused is not None:
        assert refused.code == "ERR-TARGET-UNPIVOT-NEEDS-COLUMNS", str(refused)
        assert not known, str(refused)
        assert refused.diagnostic is not None
        # The fix is a query this target compiles, and is in the grid: the
        # step that names the columns.
        assert "each unpivoted one with `as`" in refused.diagnostic.fix
        fixed = SOURCES["step that names the columns"].format(
            c=", ".join(written), named=named
        )
        assert asql.transpile(fixed, write=target)
        return

    assert known, sql
    assert "UNPIVOT" not in sql and "EXCEPT" not in sql
    (native,) = asql.transpile(query, write="duckdb", schema=given)
    assert "UNPIVOT" in native
    reference = duck.execute(native)
    names = [column[0] for column in reference.description]
    expected = _same(reference.fetchall())
    assert expected, query
    if kind not in NAMED:
        said = {row[names.index("month")] for row in expected}
        assert said <= {repr(label) for label in labels}
    if target == "sqlite":
        result = lite.execute(sql)
    else:
        sqlglot.parse_one(sql, read=target)
        result = duck.execute(sqlglot.transpile(sql, read=target, write="duckdb")[0])
    assert [column[0].lower() for column in result.description] == [
        name.lower() for name in names
    ]
    assert _same(result.fetchall()) == expected
