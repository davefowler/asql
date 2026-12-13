"""`sample N%` and `fill_forward` on targets without TABLESAMPLE or IGNORE NULLS.

- `sample 10%` keeps each row with that probability. MySQL, SQLite and
  Redshift have no TABLESAMPLE; there it is a filter on a uniform random
  number, run here on SQLite.
- `fill_forward` / `fill_backward` need IGNORE NULLS, which PostgreSQL,
  MySQL and SQLite lack. They are refused (`ERR-TARGET-NO-FILL`) with two
  steps to write instead; those steps return what DuckDB's own
  `fill_forward` returns, on DuckDB, on SQLite and on PostgreSQL.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError
from asql.testing.executors import EXECUTORS, get_available_executors

NO_TABLESAMPLE = ["mysql", "sqlite", "redshift"]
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


# --- sample N% ----------------------------------------------------------------


@pytest.fixture(scope="module")
def numbers() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute("create table n (x integer, kind integer)")
    con.executemany("insert into n values (?, ?)", [(x, x % 2) for x in range(20000)])
    con.execute("create table kinds (kind integer, name text)")
    con.executemany("insert into kinds values (?, ?)", [(0, "even"), (1, "odd")])
    return con


@pytest.mark.parametrize("target", NO_TABLESAMPLE)
@pytest.mark.parametrize(
    "query",
    [
        "from n sample 10%",
        "from n where kind = 1 sample 10%",
        "from n sample 10% & kinds on kinds.kind = n.kind",
        "from n & kinds on kinds.kind = n.kind sample 10%",
        "from n sample 10% group by kind (count(*) as c)",
    ],
)
def test_a_percentage_compiles_without_tablesample(target: str, query: str) -> None:
    (sql,) = asql.transpile(query, write=target)
    tree = sqlglot.parse_one(sql, read=target)
    assert tree.find(exp.TableSample) is None
    assert tree.find(exp.Rand) is not None or "RANDOM()" in sql


@pytest.mark.parametrize(
    ("query", "of", "percent"),
    [
        ("from n sample 10%", 20000, 10),
        ("from n sample 50%", 20000, 50),
        ("from n sample 0.5%", 20000, 0.5),
        ("from n where kind = 1 sample 10%", 10000, 10),
        # The table is sampled, and each kept row joins its one kind.
        ("from n sample 10% & kinds on kinds.kind = n.kind", 20000, 10),
        ("from n & kinds on kinds.kind = n.kind sample 10%", 20000, 10),
    ],
)
def test_sqlite_keeps_about_that_share_of_the_rows(
    numbers: sqlite3.Connection, query: str, of: int, percent: float
) -> None:
    (sql,) = asql.transpile(query, write="sqlite")
    kept = len(numbers.execute(sql).fetchall())
    expected = of * percent / 100
    # Binomial: six standard deviations either side never fails by chance.
    spread = 6 * (expected * (1 - percent / 100)) ** 0.5
    assert expected - spread <= kept <= expected + spread


def test_sqlite_samples_rows_one_by_one(numbers: sqlite3.Connection) -> None:
    """Not a block of the table, and not the same rows twice."""
    (sql,) = asql.transpile("from n sample 10% select x", write="sqlite")
    first = {row[0] for row in numbers.execute(sql)}
    second = {row[0] for row in numbers.execute(sql)}
    assert first != second
    assert max(first) - min(first) > 15000


def test_sample_all_and_none(numbers: sqlite3.Connection) -> None:
    (everything,) = asql.transpile("from n sample 100%", write="sqlite")
    assert len(numbers.execute(everything).fetchall()) == 20000
    (nothing,) = asql.transpile("from n sample 0%", write="sqlite")
    assert numbers.execute(nothing).fetchall() == []


@pytest.mark.parametrize("target", ["postgres", "duckdb", "snowflake", "bigquery"])
def test_a_target_with_tablesample_keeps_it(target: str) -> None:
    (sql,) = asql.transpile("from n sample 10%", write=target)
    assert sqlglot.parse_one(sql, read=target).find(exp.TableSample) is not None


def test_a_sample_beside_a_join_samples_the_table_not_the_joined_rows(
    numbers: sqlite3.Connection,
) -> None:
    """A sample on one table of a join, which SQL can write and an ASQL
    `sample` step (the rows so far) cannot: the table is read through a
    filtered subquery, under its own name."""
    for sql in (
        "SELECT n.x, kinds.name FROM n TABLESAMPLE BERNOULLI (0 PERCENT) "
        "RIGHT JOIN kinds ON kinds.kind = n.kind",
        "SELECT n.x, kinds.name FROM kinds LEFT JOIN n TABLESAMPLE BERNOULLI "
        "(0 PERCENT) ON kinds.kind = n.kind",
    ):
        (written,) = asql.transpile(sql, write="sqlite")
        assert "TABLESAMPLE" not in written
        tree = sqlglot.parse_one(written, read="sqlite")
        (subquery,) = tree.find_all(exp.Subquery)
        assert subquery.alias == "n" and subquery.this.args["where"] is not None
        # None of `n` is drawn, and every row of `kinds` is still returned.
        rows = numbers.execute(written).fetchall()
        assert sorted(rows) == [(None, "even"), (None, "odd")]
    (written,) = asql.transpile(
        "SELECT * FROM n TABLESAMPLE BERNOULLI (100 PERCENT) JOIN kinds "
        "ON kinds.kind = n.kind",
        write="mysql",
    )
    assert "RAND() * 100 < 100" in written and "TABLESAMPLE" not in written


# A sampled table by how its name is written (parts), whether it has an
# alias, how its columns are referred to, and whether it is beside a join.
SAMPLED = [
    (parts, aliased, qualified, joined, target)
    for parts in (1, 2, 3)
    for aliased in (False, True)
    for qualified in (False, True)
    for joined in (False, True)
    for target in NO_TABLESAMPLE
]


def _sampled(parts: int, aliased: bool, qualified: bool, joined: bool) -> str:
    table = ".".join(["cat", "main", "n"][3 - parts :])
    by = "s" if aliased else table
    x = f"{by}.x" if qualified else "x"
    kind = f"{by}.kind" if qualified or joined else "kind"
    source = f"{table}{' AS s' if aliased else ''} TABLESAMPLE BERNOULLI (100 PERCENT)"
    if joined:
        return f"SELECT {x}, kinds.name FROM {source} JOIN kinds ON kinds.kind = {kind}"
    return f"SELECT {x} FROM {source} WHERE {kind} = 1"


@pytest.mark.parametrize(("parts", "aliased", "qualified", "joined", "target"), SAMPLED)
def test_a_sampled_table_by_the_parts_of_its_name(
    numbers: sqlite3.Connection,
    parts: int,
    aliased: bool,
    qualified: bool,
    joined: bool,
    target: str,
) -> None:
    """The query compiles to SQL in which every reference still names
    something, or is refused under its code: beside a join the table is read
    through a subquery, which a name with a schema and no alias cannot name."""
    query = _sampled(parts, aliased, qualified, joined)
    if joined and parts > 1 and not aliased:
        with pytest.raises(ASQLDialectError) as refused:
            asql.transpile(query, write=target)
        assert refused.value.code == "ERR-TARGET-SAMPLE-NEEDS-ALIAS"
        # What the fix says to write compiles.
        table = ".".join(["cat", "main", "n"][3 - parts :])
        assert f"`{table} AS s TABLESAMPLE ...`" in (refused.value.diagnostic.fix or "")
        assert asql.transpile(_sampled(parts, True, True, joined), write=target)
        return
    (written,) = asql.transpile(query, write=target)
    tree = sqlglot.parse_one(written, read=target)
    assert tree.find(exp.TableSample) is None
    # Every qualifier is the name or alias of something in FROM.
    named = {source.alias_or_name for source in tree.find_all(exp.Table, exp.Subquery)}
    for column in tree.find_all(exp.Column):
        if column.table and not column.args.get("db"):
            assert column.table in named, written
    if target == "sqlite" and parts < 3:
        # SQLite has the schema `main`; a sample of 100% keeps every row.
        rows = numbers.execute(written).fetchall()
        assert len(rows) == (20000 if joined else 10000), written


def test_clickhouse_gets_the_filter_and_not_a_clause_it_does_not_read() -> None:
    (sql,) = asql.transpile("from events sample 10%", write="clickhouse")
    assert sql == "SELECT * FROM events WHERE randCanonical() * 100 < 10"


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
    """The query with the fix of its refusal for `target` written in: the
    step the fix gives first, and its second expression where the fill was."""
    import re

    diagnostic = _refusal(f"{before} {step.format(fill=fill)}", target)
    numbered, value, _replaced = re.findall(r"`([^`]+)`", diagnostic.fix)[:3]
    assert numbered.startswith("extend count(") and numbered.endswith(" as run")
    if " over (partition by " in fill:
        # "Where the function has a `partition by` of its own, its keys go
        # before the run."
        assert "its keys go before the run" in diagnostic.fix
        value = value.replace("partition by run", "partition by sym, run")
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


def test_every_fill_of_the_query_is_named_and_the_fix_covers_them_all(
    duck: duckdb.DuckDBPyConnection, lite: sqlite3.Connection
) -> None:
    import re

    query = (
        "from prices order by day select sym, day, "
        "fill_forward(price) over (partition by sym order by day) as f, "
        "fill_backward(price) over (partition by sym order by day) as b"
    )
    diagnostic = _refusal(query, "sqlite")
    for written in ("fill_forward(price)", "fill_backward(price)"):
        assert f"`{written}`" in diagnostic.message
        assert f"in place of `{written}`" in diagnostic.fix
    numbered, forward, _, backward = re.findall(r"`([^`]+)`", diagnostic.fix)[:4]
    assert " as run_1, " in numbered and numbered.endswith(" as run_2")
    fixed = (
        f"from prices {numbered} select sym, day, "
        f"{forward.replace('partition by', 'partition by sym,')} as f, "
        f"{backward.replace('partition by', 'partition by sym,')} as b"
    )
    expected = _rows(duck.execute(asql.transpile(query)[0]).fetchall())
    assert _rows(duck.execute(asql.transpile(fixed)[0]).fetchall()) == expected
    (sql,) = asql.transpile(fixed, write="sqlite")
    assert _rows(lite.execute(sql).fetchall()) == expected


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
