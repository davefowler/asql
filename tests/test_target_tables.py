"""Every entry of every per-target table is held by a test.

The tables are found, not listed: every `TargetTable` a module of `asql`
holds. Each target a table names is compiled for each probe and compared
with what `tests/target_shapes.py` records for it, under the table's own
name for what it writes. A table or a target added without a recorded
expectation fails; an entry removed leaves a recorded one with no entry and
fails too, and where the removed entry differed from the fallback the SQL
changes as well. The SQL is parsed by the target's own grammar.
"""

from __future__ import annotations

import sys

import pytest
import sqlglot

import asql
from asql.core.targets import TargetTable
from asql.errors import ASQLDialectError

from .target_shapes import SHAPES

# Each table once, by identity: two modules may hold the same one, and two
# tables that described themselves alike would still be two.
_FOUND: dict[int, TargetTable[object]] = {
    id(value): value
    for name, module in sorted(sys.modules.items())
    if name == "asql" or name.startswith("asql.")
    for value in vars(module).values()
    if isinstance(value, TargetTable)
}
TABLES: dict[str, TargetTable[object]] = {
    table.what: table for table in _FOUND.values()
}


def test_no_two_tables_describe_themselves_alike() -> None:
    # `what` is the key of the recorded expectations and the subject of
    # the refusal: one that two tables shared would leave one untested.
    assert len(TABLES) == len(_FOUND)


def _expression(written: str, write: str) -> str:
    sql = asql.transpile(f"from t select {written} as v", write=write)[0]
    assert sql.startswith("SELECT ")
    assert sql.endswith(" AS v FROM t")
    return sql.removeprefix("SELECT ").removesuffix(" AS v FROM t")


def test_every_table_is_recorded() -> None:
    assert set(SHAPES) == set(TABLES)


@pytest.mark.parametrize("table", sorted(TABLES))
def test_every_entry_has_a_recorded_expectation_and_no_other(table: str) -> None:
    assert set(SHAPES[table]) == set(TABLES[table])


@pytest.mark.parametrize(
    ("table", "target", "probe"),
    [
        (table, target, probe)
        for table in sorted(TABLES)
        for target in sorted(TABLES[table])
        for probe in next(iter(SHAPES[table].values()))
    ],
)
def test_the_entry_writes_what_is_recorded(table: str, target: str, probe: str) -> None:
    written = _expression(probe, target)
    assert written == SHAPES[table][target][probe]
    sqlglot.parse_one(f"SELECT {written} AS v FROM t", read=target)


# -- a target with no entry ----------------------------------------------------

# A dialect none of the tables names.
UNLISTED = "teradata"


def test_the_tables_are_found() -> None:
    assert len(TABLES) >= 6


def test_the_unlisted_dialect_is_in_no_table() -> None:
    assert not any(UNLISTED in table for table in TABLES.values())


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        # LIKE with ESCAPE is the SQL standard's, and so is its case rule.
        ("a contains 'x'", "a LIKE '%x%'"),
        ("a contains '5%'", "a LIKE '%5!%%' ESCAPE '!'"),
        ("a starts with b", "INSTR(a, b) = 1"),
        # The standard's EXTRACT has these fields, and AT TIME ZONE.
        ("month of year d", "EXTRACT(MONTH FROM d)"),
        ("day of month d", "EXTRACT(DAY FROM d)"),
        # A quarter and a day of the year are the same number wherever a
        # database has the field: sqlglot's EXTRACT for the dialect, as
        # `extract(dow from d)` is.
        ("quarter of year d", "CAST(TO_CHAR(d, 'Q') AS INT)"),
        ("extract(doy from d)", "EXTRACT(DOY FROM d)"),
        ("extract(dow from d)", "EXTRACT(DOW FROM d)"),
        # A cast is the database's own.
        ("x::INT", "CAST(x AS INT)"),
        ("greatest(a, b)", "GREATEST(a, b)"),
        # COALESCE around each argument is right whichever GREATEST it is.
        ("max(a, b)", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        # A truncation, as sqlglot writes it for the dialect.
        ("month(d)", "TRUNC(d, 'MONTH')"),
    ],
)
def test_no_entry_gets_the_standard_form(written: str, expected: str) -> None:
    assert _expression(written, UNLISTED) == expected


@pytest.mark.parametrize(
    "written",
    [
        # No standard form: each database numbers weeks and weekdays its way.
        "week of year d",
        "day of week d",
        # The standard has no date difference and no regular expressions
        # any database implements.
        "datediff(e, s, day)",
        "months_since(d)",
        "a matches 'x'",
    ],
)
def test_no_entry_and_no_standard_form_is_refused(written: str) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        _expression(written, UNLISTED)
    assert refused.value.code == "ERR-TARGET-NOT-COVERED"
    # The message names targets that have an entry; one of them compiles.
    assert "duckdb" in str(refused.value)
    _expression(written, "duckdb")
