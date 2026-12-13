"""`fill_forward` / `fill_backward` on targets without IGNORE NULLS.

PostgreSQL, MySQL and SQLite lack it. The functions are refused there
(`ERR-TARGET-NO-FILL`) with two steps to write instead. The text the fix
prints is run as printed: it returns what DuckDB's own fill returns, on
DuckDB, on SQLite and on PostgreSQL.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLDialectError
from asql.testing.executors import EXECUTORS, get_available_executors

NO_IGNORE_NULLS = ["postgres", "mysql", "sqlite"]


@pytest.fixture(scope="module")
def postgres() -> t.Iterator[t.Any]:
    if "postgres" not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS["postgres"]()
    executor.setup()
    _prices(executor.execute)
    yield executor
    executor.teardown()


# --- fill_forward / fill_backward ---------------------------------------------

PRICES: list[tuple[t.Any, ...]] = [
    ("a", 1, None),
    ("a", 2, 5),
    ("a", 3, None),
    ("a", 4, None),
    ("a", 5, 7),
    ("a", 6, None),
    ("b", 1, 3),
    ("b", 2, None),
    ("b", 3, None),
    ("b", 4, 1),
    ("c", 1, None),
]


def _prices(execute: t.Callable[[str], t.Any]) -> None:
    execute("CREATE TABLE prices (sym VARCHAR(3), day INTEGER, price INTEGER)")
    execute("CREATE TABLE dated (sym VARCHAR(3), day DATE, price INTEGER)")
    for row in PRICES:
        values = ", ".join("NULL" if v is None else repr(v) for v in row)
        execute(f"INSERT INTO prices VALUES ({values})")
        sym, day, price = row
        price = "NULL" if price is None else price
        execute(f"INSERT INTO dated VALUES ('{sym}', '2024-01-0{day}', {price})")


@pytest.fixture(scope="module")
def duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    _prices(con.execute)
    return con


@pytest.fixture(scope="module")
def lite() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    _prices(con.execute)
    return con


# A query with a fill, as (what is before the step that holds it, that step
# with `{fill}` where the function is written, the function).
FILL_QUERIES = [
    ("from prices where sym = 'a' order by day", "select day, {fill} as p", f)
    for f in ("fill_forward(price)", "fill_backward(price)")
]
FILL_QUERIES += [
    # A date for the key: turned round with `desc`, not negated.
    ("from dated where sym = 'a' order by day", "select day, {fill} as p", f)
    for f in ("fill_forward(price)", "fill_backward(price)")
]
FILL_QUERIES += [
    ("from dated", "select sym, day, {fill} as p", f)
    for f in (
        "fill_forward(price) over (partition by sym order by day)",
        "fill_backward(price) over (partition by sym order by day)",
        "fill_forward(price) over (order by sym desc, day)",
        # Written without ASQL's function.
        "last_value(price ignore nulls) over (partition by sym order by day)",
    )
]


def _rows(rows: t.Iterable[t.Sequence[t.Any]]) -> list[tuple[t.Any, ...]]:
    return sorted((tuple(str(v) for v in row) for row in rows), key=repr)


def _refusal(query: str, target: str) -> t.Any:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-NO-FILL", str(refused.value)
    return diagnostic


def _steps(before: str, step: str, fill: str, target: str) -> str:
    """The query with the fix of its refusal for `target` written in, as
    printed: the step the fix gives first, and its second expression where
    the fill was."""
    import re

    diagnostic = _refusal(f"{before} {step.format(fill=fill)}", target)
    numbered, value, _replaced = re.findall(r"`([^`]+)`", diagnostic.fix)[:3]
    assert numbered.startswith("extend count(") and numbered.endswith(" as run")
    order = " order by day" if " order by day" in before else ""
    return f"{before.replace(order, '')} {numbered} {step.format(fill=value)}"


FILLS = [
    (f"{before} {step.format(fill=fill)}", (before, step, fill))
    for before, step, fill in FILL_QUERIES
]


@pytest.mark.parametrize("target", NO_IGNORE_NULLS)
@pytest.mark.parametrize(("before", "step", "fill"), FILL_QUERIES)
def test_fill_is_refused_with_what_was_written_and_its_own_columns(
    target: str, before: str, step: str, fill: str
) -> None:
    diagnostic = _refusal(f"{before} {step.format(fill=fill)}", target)
    written = fill.split(" over ")[0]
    assert f"`{written}`" in diagnostic.message
    assert f"in place of `{written}`" in diagnostic.fix
    assert "Rewrite that part" not in diagnostic.fix
    backward = fill.startswith("fill_backward")
    assert ("day desc" in diagnostic.fix) == backward
    assert "-day" not in diagnostic.fix
    if "order by sym desc, day" in fill:
        assert "(order by sym desc, day) as run`" in diagnostic.fix


# Every fill by how many the query has, what it is partitioned by and what
# it is ordered by. `seq` is unique, so every ordering is total (a fill over
# tied rows has no one answer), and the symbols are interleaved in it.
GRID_ROWS = [
    ("a", "x", 1, 1, None),
    ("b", "x", 1, 2, 3),
    ("a", "x", 1, 3, 5),
    ("c", "x", 1, 4, None),
    ("a", "y", 2, 5, None),
    ("b", "x", 2, 6, None),
    ("a", "x", 2, 7, None),
    ("b", "y", 2, 8, None),
    ("a", "y", 3, 9, 7),
    ("b", "y", 3, 10, 1),
    ("a", "y", 3, 11, None),
]
PARTITIONS = ["", "partition by sym ", "partition by sym, venue "]
ORDERS = ["order by day, seq", "order by day desc, seq"]
FILL_GRID = [
    (fills, partition, order)
    for fills in (("fill_forward",), ("fill_forward", "fill_backward"))
    for partition in PARTITIONS
    for order in ORDERS
] + [(("fill_backward",), partition, "order by seq, day") for partition in PARTITIONS]


@pytest.fixture(scope="module")
def ticks() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE ticks (sym VARCHAR, venue VARCHAR, day INTEGER, seq INTEGER, "
        "price INTEGER)"
    )
    con.executemany("INSERT INTO ticks VALUES (?, ?, ?, ?, ?)", GRID_ROWS)
    return con


@pytest.mark.parametrize("target", NO_IGNORE_NULLS)
@pytest.mark.parametrize(("fills", "partition", "order"), FILL_GRID)
def test_the_fix_as_printed_returns_what_the_fill_returns(
    ticks: duckdb.DuckDBPyConnection,
    fills: tuple[str, ...],
    partition: str,
    order: str,
    target: str,
) -> None:
    """The backticked text of the fix, unchanged: the `extend` step, and
    each expression in place of the fill it is said to stand for."""
    import re

    written = [f"{fill}(price) over ({partition}{order})" for fill in fills]
    columns = "sym, venue, day, seq"
    select = ", ".join(f"{each} as f{n}" for n, each in enumerate(written))
    query = f"from ticks select {columns}, {select}"
    diagnostic = _refusal(query, target)
    need = "needed by " + " and ".join(f"`{fill}(price)`" for fill in fills)
    assert need in diagnostic.message
    extend, *rest = re.findall(r"`([^`]+)`", diagnostic.fix)
    assert extend.startswith("extend count(price) over (")
    taken = dict(zip(rest[1::2], rest[0::2], strict=True))
    assert list(taken) == [f"{fill}(price)" for fill in fills]
    select = ", ".join(
        f"{taken[fill + '(price)']} as f{n}" for n, fill in enumerate(fills)
    )
    fixed = f"from ticks {extend} select {columns}, {select}"
    expected = _rows(ticks.execute(asql.transpile(query)[0]).fetchall())
    assert _rows(ticks.execute(asql.transpile(fixed)[0]).fetchall()) == expected
    # And it compiles for the target that refused the fill.
    (sql,) = asql.transpile(fixed, write=target)
    sqlglot.parse_one(sql, read=target)


def test_the_grid_tells_a_fix_that_forgets_the_partition(
    ticks: duckdb.DuckDBPyConnection,
) -> None:
    """With the runs numbered within `sym` and the value taken over the run
    alone, the rows differ from the fill's: the data separates the two."""
    fill = "fill_forward(price) over (partition by sym order by day, seq)"
    right = ticks.execute(
        asql.transpile(f"from ticks select sym, day, seq, {fill} as f")[0]
    ).fetchall()
    wrong = ticks.execute(
        asql.transpile(
            "from ticks extend count(price) over (partition by sym order by day, "
            "seq) as run select sym, day, seq, max(price) over (partition by run) as f"
        )[0]
    ).fetchall()
    assert _rows(right) != _rows(wrong)


@pytest.mark.parametrize(
    "window",
    [
        # The first value so far, and the last of all the rows: neither fills.
        "first_value(price ignore nulls) over (order by day)",
        "last_value(price ignore nulls) over (order by day rows between "
        "unbounded preceding and unbounded following)",
    ],
)
def test_an_ignore_nulls_that_is_no_fill_keeps_the_general_refusal(window: str) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(f"from prices select day, {window} as p", write="postgres")
    assert refused.value.code == "ERR-TARGET-UNSUPPORTED"


@pytest.mark.parametrize(("function", "parts"), FILLS)
def test_the_steps_return_what_fill_returns_on_duckdb(
    duck: duckdb.DuckDBPyConnection, function: str, parts: tuple[str, str, str]
) -> None:
    (native,) = asql.transpile(function, write="duckdb")
    assert "IGNORE NULLS" in native
    (written,) = asql.transpile(_steps(*parts, "postgres"), write="duckdb")
    reference = _rows(duck.execute(native).fetchall())
    assert any(row[-1] == "None" for row in reference)  # a leading or trailing gap
    assert _rows(duck.execute(written).fetchall()) == reference


@pytest.mark.parametrize(("function", "parts"), FILLS)
def test_the_steps_return_the_same_on_sqlite(
    duck: duckdb.DuckDBPyConnection,
    lite: sqlite3.Connection,
    function: str,
    parts: tuple[str, str, str],
) -> None:
    (native,) = asql.transpile(function, write="duckdb")
    (written,) = asql.transpile(_steps(*parts, "sqlite"), write="sqlite")
    assert _rows(lite.execute(written).fetchall()) == _rows(
        duck.execute(native).fetchall()
    )


@pytest.mark.parametrize(("function", "parts"), FILLS)
def test_the_steps_return_the_same_on_postgres(
    duck: duckdb.DuckDBPyConnection,
    postgres: t.Any,
    function: str,
    parts: tuple[str, str, str],
) -> None:
    (native,) = asql.transpile(function, write="duckdb")
    (written,) = asql.transpile(_steps(*parts, "postgres"), write="postgres")
    assert _rows(postgres.execute(written)) == _rows(duck.execute(native).fetchall())


@pytest.mark.parametrize("target", NO_IGNORE_NULLS)
@pytest.mark.parametrize(("function", "parts"), FILLS)
def test_the_steps_compile_for_every_target_that_refuses(
    target: str, function: str, parts: tuple[str, str, str]
) -> None:
    (sql,) = asql.transpile(_steps(*parts, target), write=target)
    sqlglot.parse_one(sql, read=target)
