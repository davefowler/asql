"""Deterministic grading: compile the candidate, run it, compare the rows.

    grade(scenario, candidate_text) -> Grade

The candidate ASQL is compiled to DuckDB with the dataset's schema, run on the
seeded database, and its rows are compared with the rows of the scenario's
reference query. Nothing here calls a model.

Outcomes:

    correct          the rows match the reference
    wrong_result     it ran, the rows differ (`detail` says how)
    compile_error    ASQL refused it (`code` is the diagnostic code, if any)
    execution_error  it compiled, DuckDB refused the SQL
    no_answer        there was no query to grade (the agent wrote no file)
"""

from __future__ import annotations

import datetime
import decimal
import math
import typing as t
from dataclasses import asdict, dataclass

import sqlglot.errors

import asql
from asql.errors import ASQLError

if t.TYPE_CHECKING:
    import duckdb

    from evals.dataset import Dataset
    from evals.scenarios import Compare, Scenario

Outcome = t.Literal[
    "correct", "wrong_result", "compile_error", "execution_error", "no_answer"
]
OUTCOMES: tuple[Outcome, ...] = t.get_args(Outcome)

# What a query can get wrong; the same set the `asql` command reports.
COMPILE_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, ValueError)
_MAX_MESSAGE = 2000


@dataclass(frozen=True)
class Grade:
    outcome: Outcome
    # The diagnostic code of a compile error, None when the error has no code.
    code: str | None = None
    # The error text, or how the rows differ.
    detail: str = ""
    # Codes of the warnings the final query compiled with.
    warnings: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.outcome == "correct"

    def to_dict(self) -> dict[str, t.Any]:
        return asdict(self)


@dataclass(frozen=True)
class Result:
    """What a query returned."""

    columns: tuple[str, ...]
    rows: tuple[tuple[t.Any, ...], ...]


class ReferenceError_(RuntimeError):
    """A scenario's own reference query failed: a bug in the scenario."""


def compile_asql(text: str, dataset: Dataset) -> asql.CompileResult:
    """Compile the way the agent was told its query will be compiled."""
    return asql.compile(text, write="duckdb", schema=dataset.schema())


def run_sql(
    connection: duckdb.DuckDBPyConnection, statements: t.Sequence[str]
) -> Result:
    """Run the statements; the result is the last one's."""
    cursor = None
    for statement in statements:
        cursor = connection.execute(statement)
    if cursor is None or cursor.description is None:
        return Result((), ())
    columns = tuple(column[0] for column in cursor.description)
    return Result(columns, tuple(tuple(row) for row in cursor.fetchall()))


def reference_result(
    scenario: Scenario, connection: duckdb.DuckDBPyConnection
) -> Result:
    """The expected rows: the reference query run on the seeded data."""
    try:
        if scenario.reference_sql is not None:
            statements: t.Sequence[str] = [scenario.reference_sql]
        else:
            assert scenario.reference_asql is not None
            statements = compile_asql(scenario.reference_asql, scenario.dataset).sql
        return run_sql(connection, statements)
    except Exception as error:  # noqa: BLE001 - any failure here is the scenario's
        raise ReferenceError_(
            f"{scenario.id}: the reference query failed: {error}"
        ) from error


def grade(
    scenario: Scenario,
    candidate: str | None,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> Grade:
    """Grade one candidate ASQL query for a scenario."""
    if candidate is None or not candidate.strip():
        return Grade("no_answer", detail="no query was written")
    if connection is not None:
        return _grade(scenario, candidate, connection)
    connection = scenario.dataset.connect()
    try:
        return _grade(scenario, candidate, connection)
    finally:
        connection.close()


def _grade(
    scenario: Scenario, candidate: str, connection: duckdb.DuckDBPyConnection
) -> Grade:
    expected = reference_result(scenario, connection)
    try:
        compiled = compile_asql(candidate, scenario.dataset)
    except COMPILE_ERRORS as error:
        diagnostic = getattr(error, "diagnostic", None)
        return Grade(
            "compile_error",
            code=diagnostic.code if diagnostic is not None else None,
            detail=_clip(str(error)),
        )
    warnings = tuple(d.code for d in compiled.diagnostics)
    try:
        actual = run_sql(connection, compiled.sql)
    except Exception as error:  # noqa: BLE001 - whatever DuckDB raises
        return Grade("execution_error", detail=_clip(str(error)), warnings=warnings)
    difference = compare(expected, actual, scenario.compare)
    if difference:
        return Grade("wrong_result", detail=difference, warnings=warnings)
    return Grade("correct", warnings=warnings)


def compare(expected: Result, actual: Result, how: Compare) -> str:
    """How `actual` differs from `expected`; the empty string when it does not."""
    if len(actual.columns) != len(expected.columns):
        return (
            f"expected {len(expected.columns)} columns "
            f"({', '.join(expected.columns)}), got {len(actual.columns)} "
            f"({', '.join(actual.columns)})"
        )
    actual_rows = actual.rows
    if how.columns == "name":
        wanted = [name.lower() for name in expected.columns]
        got = [name.lower() for name in actual.columns]
        if sorted(wanted) != sorted(got) or len(set(got)) != len(got):
            return (
                f"expected the columns {', '.join(expected.columns)}, "
                f"got {', '.join(actual.columns)}"
            )
        order = [got.index(name) for name in wanted]
        actual_rows = tuple(tuple(row[i] for i in order) for row in actual_rows)
    if len(actual_rows) != len(expected.rows):
        return f"expected {len(expected.rows)} rows, got {len(actual_rows)}"
    left = [_normal_row(row) for row in expected.rows]
    right = [_normal_row(row) for row in actual_rows]
    if not how.ordered:
        left.sort(key=_sort_key)
        right.sort(key=_sort_key)
    for index, (want, got_row) in enumerate(zip(left, right, strict=True)):
        if not _rows_equal(want, got_row, how.float_tolerance):
            where = f"row {index + 1}" + ("" if how.ordered else " (rows sorted)")
            return f"{where}: expected {_show(want)}, got {_show(got_row)}"
    return ""


def _normal_value(value: t.Any) -> t.Any:
    """One representation per value, so 3, 3.0 and Decimal('3') compare equal."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, decimal.Decimal)):
        return float(value)
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0):
            return value.date().isoformat()
        return value.replace(tzinfo=None).isoformat(sep=" ")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return tuple(_normal_value(item) for item in value)
    return value


def _normal_row(row: tuple[t.Any, ...]) -> tuple[t.Any, ...]:
    return tuple(_normal_value(value) for value in row)


def _sort_key(row: tuple[t.Any, ...]) -> tuple[t.Any, ...]:
    # Type name first so unlike types never meet in a comparison; floats are
    # rounded so two values within the tolerance sort to the same place.
    def key(value: t.Any) -> tuple[str, t.Any]:
        if value is None:
            return ("", "")
        if isinstance(value, float):
            return ("float", 0.0 if math.isnan(value) else round(value, 6))
        return (type(value).__name__, str(value))

    return tuple(key(value) for value in row)


def _rows_equal(a: tuple[t.Any, ...], b: tuple[t.Any, ...], tolerance: float) -> bool:
    return all(_values_equal(x, y, tolerance) for x, y in zip(a, b, strict=True))


def _values_equal(a: t.Any, b: t.Any, tolerance: float) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return math.isclose(a, b, rel_tol=tolerance, abs_tol=tolerance)
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and _rows_equal(a, b, tolerance)
    return bool(a == b) and type(a) is type(b)


def _show(row: tuple[t.Any, ...]) -> str:
    return "(" + ", ".join("NULL" if v is None else repr(v) for v in row) + ")"


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_MESSAGE else text[:_MAX_MESSAGE] + " ..."
