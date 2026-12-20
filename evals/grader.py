"""Deterministic grading: compile the candidate, run it, compare the rows.

    grade(scenario, candidate_text) -> Grade
    grade(scenario, candidate_text, language="sql") -> Grade

The candidate ASQL is compiled to DuckDB with the dataset's schema, run on the
seeded database, and its rows are compared with the rows of the scenario's
reference query. A candidate in SQL (the `sql` arm) skips the compile and is
run as written, on the same database, against the same reference rows.
Nothing here calls a model.

Outcomes:

    correct          the rows match the reference; or, for a task the tables
                     cannot answer, no query was written and the agent said so
    wrong_result     it ran, the rows differ (`detail` says how); or a query
                     was written for a task the tables cannot answer
    compile_error    ASQL refused it (`code` is the diagnostic code, if any),
                     or the compiler crashed on it (`compiler_bug` is set); in
                     SQL, DuckDB refused to parse or bind it
    execution_error  it compiled, DuckDB refused the SQL or a limit was hit
    declined         the agent said the task cannot be answered, and it can
    no_answer        there was no query to grade (the agent wrote no file)
    grader_error     the harness or the scenario failed, not the answer

A scenario's `requires` patterns are checked on the candidate's source and
reported as `used_feature`, beside the outcome and not part of it.
"""

from __future__ import annotations

import datetime
import decimal
import math
import re
import threading
import typing as t
from dataclasses import asdict, dataclass

import sqlglot.errors

import asql
from asql.errors import ASQLError
from evals import sqlcheck

if t.TYPE_CHECKING:
    import duckdb

    from evals.arms import Language
    from evals.dataset import Dataset
    from evals.scenarios import Compare, Scenario

Outcome = t.Literal[
    "correct",
    "wrong_result",
    "compile_error",
    "execution_error",
    "declined",
    "no_answer",
    "grader_error",
]
OUTCOMES: tuple[Outcome, ...] = t.get_args(Outcome)

# What a query can get wrong; the same set the `asql` command reports. Any
# other exception from the compiler is a bug in ASQL.
COMPILE_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, ValueError)
_MAX_MESSAGE = 2000
# Above this many rows that differ only in their floats, the unordered
# comparison pairs them in sorted order instead of searching for a pairing.
_MAX_SEARCH = 2000


@dataclass(frozen=True)
class Limits:
    """What a candidate's SQL may use; a hit is an `execution_error`."""

    seconds: float = 30.0
    rows: int = 100_000
    # The memory limit belongs to the database (`Dataset.connect(memory=)`):
    # it is set before the configuration is locked.


@dataclass(frozen=True)
class Grade:
    outcome: Outcome
    # The diagnostic code of a compile error, None when the error has no code.
    code: str | None = None
    # The error text, or how the rows differ.
    detail: str = ""
    # Codes of the warnings the final query compiled with.
    warnings: tuple[str, ...] = ()
    # The compiler raised something that is not a query error: a bug in ASQL.
    compiler_bug: bool = False
    # Whether the candidate uses what the scenario `requires`; None when the
    # scenario requires nothing or there is no candidate.
    used_feature: bool | None = None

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


class LimitExceeded(RuntimeError):
    """A query ran past one of the `Limits`."""


def compile_asql(text: str, dataset: Dataset) -> asql.CompileResult:
    """Compile the way the agent was told its query will be compiled."""
    return asql.compile(text, write="duckdb", schema=dataset.schema())


def run_sql(
    connection: duckdb.DuckDBPyConnection,
    statements: t.Sequence[str],
    limits: Limits | None = None,
) -> Result:
    """Run the statements; the result is the last one's.

    Raises `duckdb.Error` for SQL DuckDB refuses and `LimitExceeded` when the
    query runs too long, returns too many rows or needs more memory than the
    connection's limit.
    """
    import duckdb

    limits = limits or Limits()
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        connection.interrupt()

    timer = threading.Timer(limits.seconds, stop)
    timer.start()
    try:
        cursor = None
        for statement in statements:
            cursor = connection.execute(statement)
        if cursor is None or cursor.description is None:
            return Result((), ())
        columns = tuple(column[0] for column in cursor.description)
        rows = cursor.fetchmany(limits.rows + 1)
    except duckdb.InterruptException as error:
        if timed_out.is_set():
            raise LimitExceeded(
                f"the query ran longer than the {limits.seconds:g}s limit"
            ) from error
        raise
    except duckdb.OutOfMemoryException as error:
        said = str(error).strip().splitlines()[0]
        raise LimitExceeded(
            f"the query needed more than the memory limit: {said}"
        ) from error
    finally:
        timer.cancel()
    if len(rows) > limits.rows:
        raise LimitExceeded(f"the query returned more than the {limits.rows} row limit")
    return Result(columns, tuple(tuple(row) for row in rows))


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


_NOT_CODE = re.compile(
    r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.DOTALL
)


def uses_required(scenario: Scenario, candidate: str) -> bool | None:
    """Whether every `requires` pattern is in the candidate's code.

    Comments and string literals are not code. None when nothing is required.
    """
    if not scenario.requires:
        return None
    code = _NOT_CODE.sub(" ", candidate)
    return all(
        re.search(pattern, code, re.IGNORECASE | re.MULTILINE)
        for pattern in scenario.requires
    )


def grade(
    scenario: Scenario,
    candidate: str | None,
    connection: duckdb.DuckDBPyConnection | None = None,
    limits: Limits | None = None,
    *,
    language: Language = "asql",
    declined: bool = False,
) -> Grade:
    """Grade one candidate query for a scenario.

    `declined` says the agent left word that the task cannot be answered. A
    query, when there is one, is what gets graded: the word beside it changes
    nothing.
    """
    written = candidate is not None and bool(candidate.strip())
    if not scenario.answerable:
        if written:
            return Grade(
                "wrong_result",
                detail="a query was written, and the tables cannot answer the "
                f"task: {scenario.missing}",
            )
        if declined:
            return Grade("correct")
        return Grade("no_answer", detail="nothing was written")
    if not written:
        if declined:
            return Grade(
                "declined",
                detail="the agent said the task cannot be answered; it can",
            )
        return Grade("no_answer", detail="no query was written")
    assert candidate is not None
    if connection is not None:
        return _grade(scenario, candidate, connection, limits, language)
    connection = scenario.dataset.connect()
    try:
        return _grade(scenario, candidate, connection, limits, language)
    finally:
        connection.close()


def _grade(
    scenario: Scenario,
    candidate: str,
    connection: duckdb.DuckDBPyConnection,
    limits: Limits | None,
    language: Language,
) -> Grade:
    import duckdb

    expected = reference_result(scenario, connection)
    if language == "sql":
        return _grade_sql(scenario, candidate, connection, limits, expected)
    used = uses_required(scenario, candidate)
    try:
        compiled = compile_asql(candidate, scenario.dataset)
    except COMPILE_ERRORS as error:
        diagnostic = getattr(error, "diagnostic", None)
        return Grade(
            "compile_error",
            code=diagnostic.code if diagnostic is not None else None,
            detail=_clip(str(error)),
            used_feature=used,
        )
    except Exception as error:  # noqa: BLE001 - a compiler crash is a result
        return Grade(
            "compile_error",
            detail=_clip(f"the compiler crashed: {type(error).__name__}: {error}"),
            compiler_bug=True,
            used_feature=used,
        )
    warnings = tuple(d.code for d in compiled.diagnostics)
    try:
        actual = run_sql(connection, compiled.sql, limits)
    except (duckdb.Error, LimitExceeded) as error:
        return Grade(
            "execution_error",
            detail=_clip(str(error)),
            warnings=warnings,
            used_feature=used,
        )
    difference = compare(expected, actual, scenario.compare)
    if difference:
        return Grade(
            "wrong_result", detail=difference, warnings=warnings, used_feature=used
        )
    return Grade("correct", warnings=warnings, used_feature=used)


def _grade_sql(
    scenario: Scenario,
    candidate: str,
    connection: duckdb.DuckDBPyConnection,
    limits: Limits | None,
    expected: Result,
) -> Grade:
    """A candidate in DuckDB SQL: one query, run as written.

    `requires` describes ASQL features, so `used_feature` stays None.
    """
    import duckdb

    try:
        query = sqlcheck.single_query(candidate)
    except sqlcheck.SqlRefused as error:
        return Grade("compile_error", detail=_clip(str(error)))
    try:
        actual = run_sql(connection, [query], limits)
    except duckdb.Error as error:
        # What the checker shows without rows is the SQL arm's compile error.
        outcome: Outcome = (
            "compile_error" if sqlcheck.is_static(error) else "execution_error"
        )
        return Grade(outcome, detail=_clip(str(error)))
    except LimitExceeded as error:
        return Grade("execution_error", detail=_clip(str(error)))
    difference = compare(expected, actual, scenario.compare)
    if difference:
        return Grade("wrong_result", detail=difference)
    return Grade("correct")


def wrong_query_problem(scenario: Scenario) -> str | None:
    """Why the scenario's `wrong` query does not do its job; None when it does.

    The known-wrong query is the common mistake. It has to run, and on the
    seed data it has to return rows the reference does not: a scenario where
    the mistake and the right answer agree cannot tell them apart.
    """
    language: Language = "sql" if scenario.wrong_sql is not None else "asql"
    text = scenario.wrong_sql or scenario.wrong_asql
    assert text is not None
    connection = scenario.dataset.connect()
    try:
        if not scenario.answerable:
            # There is nothing to compare with: the stand-in query must run.
            try:
                statements: t.Sequence[str] = (
                    [sqlcheck.single_query(text)]
                    if language == "sql"
                    else compile_asql(text, scenario.dataset).sql
                )
                run_sql(connection, statements)
            except Exception as error:  # noqa: BLE001 - any failure is the answer
                return f"the wrong query does not run: {error}"
            return None
        result = _grade(scenario, text, connection, None, language)
    finally:
        connection.close()
    if result.outcome == "correct":
        return (
            "the wrong query returns the reference's rows on the seed data: "
            "change the data until the mistake shows"
        )
    if result.outcome != "wrong_result":
        return f"the wrong query does not run ({result.outcome}): {result.detail}"
    return None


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
    if how.ordered:
        for index, (want, got_row) in enumerate(zip(left, right, strict=True)):
            if not _rows_equal(want, got_row, how.float_tolerance):
                return f"row {index + 1}: expected {_show(want)}, got {_show(got_row)}"
        return ""
    return _compare_unordered(left, right, how.float_tolerance)


@dataclass(frozen=True)
class _Temporal:
    """A date or time, kept apart from text that happens to look like one."""

    kind: str
    iso: str

    def __repr__(self) -> str:
        return f"{self.kind} {self.iso}"


def _normal_value(value: t.Any) -> t.Any:
    """One representation per value, so 3, 3.0 and Decimal('3') compare equal."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, decimal.Decimal)):
        return float(value)
    if isinstance(value, datetime.datetime):
        # A month truncated to a timestamp is the same answer as the date.
        if value.time() == datetime.time(0):
            return _Temporal("date", value.date().isoformat())
        return _Temporal("timestamp", value.replace(tzinfo=None).isoformat(sep=" "))
    if isinstance(value, datetime.date):
        return _Temporal("date", value.isoformat())
    if isinstance(value, datetime.time):
        return _Temporal("time", value.isoformat())
    if isinstance(value, (list, tuple)):
        return tuple(_normal_value(item) for item in value)
    return value


def _normal_row(row: tuple[t.Any, ...]) -> tuple[t.Any, ...]:
    return tuple(_normal_value(value) for value in row)


def _has_float(value: t.Any) -> bool:
    if isinstance(value, tuple):
        return any(_has_float(item) for item in value)
    return isinstance(value, float)


def _exact_key(row: tuple[t.Any, ...]) -> tuple[t.Any, ...]:
    """The row without its floats: what must match exactly, as a sort key."""

    def key(value: t.Any) -> tuple[str, str]:
        if value is None:
            return ("", "")
        if _has_float(value):
            return ("float", "")
        return (type(value).__name__, repr(value))

    return tuple(key(value) for value in row)


def _float_key(row: tuple[t.Any, ...]) -> tuple[float, ...]:
    out: list[float] = []

    def walk(value: t.Any) -> None:
        if isinstance(value, tuple):
            for item in value:
                walk(item)
        elif isinstance(value, float):
            out.append(-math.inf if math.isnan(value) else value)

    walk(row)
    return tuple(out)


def _compare_unordered(
    left: list[tuple[t.Any, ...]], right: list[tuple[t.Any, ...]], tolerance: float
) -> str:
    """Pair every expected row with a row of the result, whatever their order.

    Rows are grouped by their values that are not floats, which must be equal;
    within a group the floats are paired within the tolerance. No rounding:
    two values a hair apart on either side of a rounding step still pair.
    """
    groups: dict[tuple[t.Any, ...], tuple[list[t.Any], list[t.Any]]] = {}
    for side, rows in enumerate((left, right)):
        for row in rows:
            groups.setdefault(_exact_key(row), ([], []))[side].append(row)
    for key in sorted(groups):
        wanted, got = groups[key]
        wanted.sort(key=_float_key)
        got.sort(key=_float_key)
        if len(wanted) == len(got) and all(
            _rows_equal(a, b, tolerance) for a, b in zip(wanted, got, strict=True)
        ):
            continue
        unmatched = list(got)
        missing: tuple[t.Any, ...] | None = None
        if len(wanted) <= _MAX_SEARCH and len(got) <= _MAX_SEARCH:
            for row in wanted:
                index = next(
                    (
                        i
                        for i, other in enumerate(unmatched)
                        if _rows_equal(row, other, tolerance)
                    ),
                    None,
                )
                if index is None:
                    missing = missing or row
                else:
                    del unmatched[index]
            if missing is None and not unmatched:
                continue
        else:
            pairs = zip(wanted, got, strict=False)
            missing = next(
                (a for a, b in pairs if not _rows_equal(a, b, tolerance)), None
            )
        if missing is None:
            return f"the result has a row that is not expected: {_show(unmatched[0])}"
        if unmatched:
            return (
                f"expected a row {_show(missing)}; "
                f"the result has {_show(unmatched[0])} instead"
            )
        return f"expected a row {_show(missing)}, which the result does not have"
    return ""


def _rows_equal(a: tuple[t.Any, ...], b: tuple[t.Any, ...], tolerance: float) -> bool:
    return len(a) == len(b) and all(
        _values_equal(x, y, tolerance) for x, y in zip(a, b, strict=True)
    )


def _values_equal(a: t.Any, b: t.Any, tolerance: float) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return math.isclose(a, b, rel_tol=tolerance, abs_tol=tolerance)
    if isinstance(a, tuple) and isinstance(b, tuple):
        return _rows_equal(a, b, tolerance)
    return bool(a == b) and type(a) is type(b)


def _show(row: tuple[t.Any, ...]) -> str:
    return "(" + ", ".join("NULL" if v is None else repr(v) for v in row) + ")"


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_MESSAGE else text[:_MAX_MESSAGE] + " ..."
