"""SQL's `/` printed as ASQL divides as it did.

PostgreSQL, SQL Server, Trino and SQLite truncate a division of two
integers; ASQL's `/` never does. Generated: every pair of operand shapes,
and every chain of three, read from each dialect and printed as ASQL. The
print is refused (`ERR-NO-ASQL-SPELLING`) or means what the SQL meant: it
compiles back for the same dialect, and the original and the ASQL give the
same numbers on a database that divides as the dialect does (SQLite for the
ones that truncate, DuckDB for the others).
"""

from __future__ import annotations

import itertools
import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLError

TRUNCATING = ("postgres", "tsql", "trino", "sqlite")
FRACTIONAL = ("duckdb", "mysql", "bigquery")

# Operand shapes, as DuckDB writes them; each is rewritten for the dialect.
WHOLE = ["2", "CAST(a AS BIGINT)", "(CAST(b AS BIGINT) + 1)"]
UNSTATED = ["a", "b", "(a + b)"]
FRACTION = [
    "2.0",
    "-2.0",
    "CAST(a AS DOUBLE)",
    "a * 1.0",
    "100.0 * a",
    "(b * 1.0)",
    "(a + 0.5)",
]
DECIMAL_LITERAL = [shape for shape in FRACTION if "DOUBLE" not in shape]
SHAPES = [*WHOLE, *UNSTATED, *FRACTION]
CHAINED = ["a", "2", "2.0", "CAST(a AS BIGINT)", "CAST(b AS DOUBLE)"]

SEED = (
    "create table t (a integer, b integer)",
    "insert into t values (7, 2), (-7, 2), (1, 3), (6, 3), (5, 4), (9, 7)",
)


def _in(dialect: str, shape: str) -> str:
    return sqlglot.transpile(shape, read="duckdb", write=dialect)[0]


def _divisions() -> t.Iterator[tuple[str, ...]]:
    yield from itertools.product(SHAPES, repeat=2)
    yield from itertools.product(CHAINED, repeat=3)


def _cases() -> list[t.Any]:
    return [
        pytest.param(dialect, operands, id=f"{dialect}: {' / '.join(operands)}")
        for dialect in (*TRUNCATING, *FRACTIONAL)
        for operands in _divisions()
    ]


def _numbers(engine: str, sql: str) -> list[float]:
    connection: t.Any = (
        sqlite3.connect(":memory:") if engine == "sqlite" else duckdb.connect()
    )
    for statement in SEED:
        connection.execute(statement)
    return [float(row[0]) for row in connection.execute(sql).fetchall()]


def _keeps_the_slash(dialect: str, operands: tuple[str, ...]) -> bool | None:
    """Whether the division must print (True), must be refused (False), or
    either (None: a chain is decided link by link)."""
    if dialect in FRACTIONAL:
        return True
    if len(operands) != 2:
        return None
    left, right = operands
    fractions = (
        [shape for shape in FRACTION if shape not in DECIMAL_LITERAL]
        if dialect == "trino"
        else FRACTION
    )
    if left in fractions or right in fractions:
        return True
    return left in WHOLE and right in WHOLE


@pytest.mark.parametrize(("dialect", "operands"), _cases())
def test_a_division_read_from_sql_is_refused_or_divides_as_it_did(
    dialect: str, operands: tuple[str, ...]
) -> None:
    # `a * 1.0 / b` as it is commonly written; a product further right is
    # an operand only in parentheses.
    first, *rest = (_in(dialect, shape) for shape in operands)
    division = " / ".join(
        [first, *(f"({each})" if " * " in each else each for each in rest)]
    )
    sql = f"SELECT {division} AS r FROM t ORDER BY a, b"
    expected = _keeps_the_slash(dialect, operands)
    refusal: ASQLError | None = None
    written = ""
    try:
        (written,) = asql.transpile(sql, read=dialect, write="asql")
    except ASQLError as refused:
        refusal = refused
    if refusal is not None:
        assert refusal.code == "ERR-NO-ASQL-SPELLING", str(refusal)
        assert expected is not True, f"refused: {sql}"
        return
    assert expected is not False, f"printed as {written!r}: {sql}"
    # It compiles back for the dialect it came from, as SQL that dialect reads.
    (back,) = asql.transpile(written, write=dialect)
    assert sqlglot.parse_one(back, read=dialect) is not None
    # And it means the same on a database that divides as the dialect does.
    engine = "sqlite" if dialect in TRUNCATING else "duckdb"
    (original,) = sqlglot.transpile(sql, read=dialect, write=engine)
    (compiled,) = asql.transpile(written, write=engine)
    assert _numbers(engine, compiled) == pytest.approx(_numbers(engine, original)), (
        written
    )


def test_a_chain_is_decided_link_by_link() -> None:
    """`a / 2 / 2.0` is `(a / 2) / 2.0`: the inner division truncates, and
    is not the outer one's fraction."""
    with pytest.raises(ASQLError, match="ERR-NO-ASQL-SPELLING"):
        asql.transpile("SELECT a / 2 / 2.0 AS r FROM t", read="postgres", write="asql")
    (written,) = asql.transpile(
        "SELECT a / 2.0 / 2 AS r FROM t ORDER BY a, b", read="postgres", write="asql"
    )
    (compiled,) = asql.transpile(written, write="sqlite")
    assert _numbers("sqlite", compiled) == [-1.75, 0.25, 1.25, 1.5, 1.75, 2.25]


def test_trino_divides_decimals_to_their_scale() -> None:
    """`1 / 3.0` is 0.3 on Trino: a decimal literal there does not make the
    division ASQL's, a DOUBLE does."""
    with pytest.raises(ASQLError, match="ERR-NO-ASQL-SPELLING"):
        asql.transpile("SELECT a / 3.0 AS r FROM t", read="trino", write="asql")
    assert asql.transpile(
        "SELECT a / CAST(3 AS DOUBLE) AS r FROM t", read="trino", write="asql"
    )
