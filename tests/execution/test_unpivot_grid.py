"""`unpivot` over every kind of source, on every target.

`unpivot` is one query on every target: the rows joined with the list of
names, the value picked by a CASE. So the rows are the same by construction,
and each row is given the name of its column as the query wrote it. The grid
is source kind by schema by target, and each cell has one of two outcomes:
the rows worked out here from the data (run on DuckDB and on SQLite for
those two; for the others the target's SQL re-read by sqlglot and run on
DuckDB), or a coded refusal whose fix compiles. A refusal is only for a
target that cannot write `*` less some columns, where the columns are not
known. There is no third outcome.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLError

# Targets that can write `* EXCLUDE`, and targets that list the columns.
EXCLUDES = ["duckdb", "snowflake", "bigquery"]
LISTS = ["sqlite", "postgres", "mysql", "clickhouse", "trino"]

# How the tables spell the unpivoted columns, and how a query writes them.
SPELLINGS: dict[str, tuple[list[str], list[str]]] = {
    "lowercase": (["jan", "feb"], ["jan", "feb"]),
    "mixed case": (["Jan", "FEB"], ["jan", "feb"]),
    "written in capitals": (["jan", "feb"], ["JAN", "Feb"]),
    "quoted": (["Jan Sales", "feb-2"], ["`Jan Sales`", "`feb-2`"]),
}
# Whether a schema is given, and the spelling of the tables.
SCHEMAS = [
    ("no schema", "lowercase"),
    ("no schema", "mixed case"),
    *(("schema", name) for name in SPELLINGS),
]

M = [
    (1, "north", 10, 20),
    (2, "south", None, 5),
    (3, "north", None, None),
    (4, "east", 0, 7),
]
NAMES = [(1, "n1"), (2, "n2"), (4, "n4")]
OTHER = [(1, "o1"), (4, "o4")]

Row = tuple[t.Any, ...]
UNPIVOT = "unpivot {c} into month, value"
# Source kinds: the query ({c} is the unpivoted columns as it writes them),
# the rows of `m` it reads and what it returns of each beside the name and
# the value.
SOURCES: dict[str, tuple[str, t.Callable[[Row], bool], t.Callable[[Row], Row]]] = {
    "table": (f"from m {UNPIVOT}", lambda m: True, lambda m: m[:2]),
    "table, columns picked after": (
        f"from m {UNPIVOT} select id, month, value",
        lambda m: True,
        lambda m: m[:1],
    ),
    "aliased table": (
        f"from m as x {UNPIVOT} select x.id, month, value",
        lambda m: True,
        lambda m: m[:1],
    ),
    "subquery with an alias": (
        f"from (from m where id < 3) as s {UNPIVOT}",
        lambda m: m[0] < 3,
        lambda m: m[:2],
    ),
    "subquery with no alias": (
        f"from (from m where id < 3) {UNPIVOT} select month, value",
        lambda m: m[0] < 3,
        lambda m: (),
    ),
    "stashed stage": (
        f"from m where id < 3 stash as kept {UNPIVOT}",
        lambda m: m[0] < 3,
        lambda m: m[:2],
    ),
    "step that names the columns": (
        f"from m select id, {{c}} {UNPIVOT}",
        lambda m: True,
        lambda m: m[:1],
    ),
    "join, no shared name": (
        f"from m & other on other.oid = m.id {UNPIVOT}",
        lambda m: m[0] in dict(OTHER),
        lambda m: (*m[:2], m[0], dict(OTHER)[m[0]]),
    ),
    "join, a shared name": (
        f"from m & names on names.id = m.id {UNPIVOT}",
        lambda m: m[0] in dict(NAMES),
        lambda m: (*m[:2], m[0], dict(NAMES)[m[0]]),
    ),
    "join, then the columns named": (
        f"from m & names on names.id = m.id select m.id, label, {{c}} {UNPIVOT}",
        lambda m: m[0] in dict(NAMES),
        lambda m: (m[0], dict(NAMES)[m[0]]),
    ),
}
# The kinds whose columns a step names, and the one whose columns cannot be
# listed by name: a `*` over that join is two columns `id`.
NAMED = {"step that names the columns", "join, then the columns named"}
TWO_OF_A_NAME = "join, a shared name"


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
        f"CREATE TABLE m (id INTEGER, region VARCHAR(9), {first} INTEGER, "
        f"{second} INTEGER)"
    )
    execute("CREATE TABLE names (id INTEGER, label VARCHAR(9))")
    execute("CREATE TABLE other (oid INTEGER, note VARCHAR(9))")
    for table, rows in (("m", M), ("names", NAMES), ("other", OTHER)):
        for row in rows:
            values = ", ".join(
                "NULL" if value is None else repr(value) for value in row
            )
            execute(f"INSERT INTO {table} VALUES ({values})")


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


def _expected(kind: str, written: list[str]) -> list[Row]:
    """What the query returns: for each row it reads, one row for each
    unpivoted column whose value is not NULL, named as the query wrote the
    column (a quoted name without its quotes)."""
    _, reads, returns = SOURCES[kind]
    labels = [name.strip("`") for name in written]
    return [
        (*returns(row), label, value)
        for row in M
        if reads(row)
        for label, value in zip(labels, row[2:], strict=True)
        if value is not None
    ]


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
    for target in [*EXCLUDES, *LISTS]
]


@pytest.mark.parametrize(("kind", "schema", "spelling", "target"), CELLS)
def test_a_cell_is_the_expected_rows_or_a_coded_refusal(
    databases: dict[str, tuple[duckdb.DuckDBPyConnection, sqlite3.Connection]],
    kind: str,
    schema: str,
    spelling: str,
    target: str,
) -> None:
    duck, lite = databases[spelling]
    written = SPELLINGS[spelling][1]
    columns = ", ".join(written)
    query = SOURCES[kind][0].format(c=columns)
    given = _schema(spelling) if schema == "schema" else None
    # A target that lists the columns has to know them, each by one name.
    refusal = None
    if target in LISTS and kind not in NAMED:
        if given is None:
            refusal = "ERR-TARGET-STAR-NEEDS-SCHEMA"
        elif kind == TWO_OF_A_NAME:
            refusal = "ERR-TARGET-STAR-DUPLICATE-COLUMN"

    sql, refused = _compiled(query, target, given)
    if refused is not None:
        assert refused.code == refusal, str(refused)
        assert refused.diagnostic is not None
        assert "elect" in refused.diagnostic.fix
        # The fix, as a query: the columns named in a step before, as read.
        fixed = f"from m select id, {columns} {UNPIVOT.format(c=columns)}"
        assert asql.transpile(fixed, write=target)
        return

    assert refusal is None, sql
    assert "UNPIVOT" not in sql.upper().replace("_UNPIVOT", "")
    assert (" EXCLUDE " in sql or " EXCEPT " in sql) == (target in EXCLUDES)
    if target == "sqlite":
        result = lite.execute(sql).fetchall()
    else:
        sqlglot.parse_one(sql, read=target)
        result = duck.execute(
            sqlglot.transpile(sql, read=target, write="duckdb")[0]
        ).fetchall()
    expected = _expected(kind, written)
    assert expected
    assert _same(result) == _same(expected)
