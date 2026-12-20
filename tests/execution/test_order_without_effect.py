"""An `order by` that sorts rows nothing reads in order is warned about.

The order of a pipeline's rows ends at a step that makes other rows
(`group by`, an aggregate `select`, `sample`, a `distinct` of rows without
the keys, a set operation) and where the rows are read as a table (a
stash that a `from` reads, a query in parentheses). The `ORDER BY` is then
not the order of the result. When a step in between read the rows in it (a
`limit`, a window, a `distinct on`) it did its work, and nothing is said;
when none did, the `order by` had no effect, and
`WARN-ORDER-HAS-NO-EFFECT` says so. A second `order by` takes the place of
the first without a warning.

The grid is every way the order ends, after every way of having sorted
the rows; each query is run on DuckDB.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest

import asql

_SETUP = """
create table t as select * from (values
  (1, 'a', 30, 3), (2, 'b', 10, 1), (3, 'a', 50, 5), (4, 'c', 20, 2), (5, 'b', 40, 4)
) rows(id, g, v, w);
create table u as select * from t where id > 3;
"""

CODE = "WARN-ORDER-HAS-NO-EFFECT"

# The rows sorted, and whether a step reads them in that order.
SORTED: dict[str, bool] = {
    "from t order by v": False,
    "from t order by v where w > 1": False,
    # Carried past a stage that does not use it.
    "from t order by v select id, g, v, w, w + 1 as z where z > 2": False,
    "from t order by v limit 3": True,
    "from t order by v limit 3 where w > 1": True,
    "from t order by v offset 1": True,
    "from t order by v extend running_sum(w) as rs": True,
    "from t order by v distinct on (g)": True,
    "from t order by v limit 4 select id, g, v, w, w + 1 as z where z > 2": True,
}

# How the order ends: the query, given the sorted rows.
ENDS: dict[str, str] = {
    "group by": "{sorted} group by g (# as c)",
    "aggregate select": "{sorted} select sum(w) as total",
    "sample": "{sorted} sample 100",
    "distinct": "{sorted} select distinct g",
    "set operation": "{sorted} select id, g union all from u select id, g",
    "set operation, second side": (
        "from u select id, g union all {sorted} select id, g union all from u select id, g"
    ),
    "stash read by from": "{sorted} stash as s\n\nfrom s",
    "parentheses": "from ({sorted}) where id > 0",
    "joined parentheses": "from u join ({sorted}) as q on u.id = q.id",
}


# Not this feature's: a side of a set operation that keeps its ORDER BY for
# an `offset` (or a `distinct on`) is printed without the parentheses SQL
# needs around it (a side with a `limit` has them).
_SIDE_NOT_IN_PARENTHESES = "a set operation's side with ORDER BY and no LIMIT"
_NEEDS_PARENTHESES = ("from t order by v offset 1",)


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(_SETUP)
    return con


def _run(
    con: duckdb.DuckDBPyConnection, query: str
) -> tuple[list[str], list[tuple[t.Any, ...]]]:
    """The codes of the warnings of `query`, and its rows on DuckDB,
    sorted (they are in no order)."""
    compiled = asql.compile(query, write="duckdb")
    (sql,) = compiled.sql
    fetched = con.sql(sql).fetchall()
    return [w.code for w in compiled.warnings], sorted(fetched, key=repr)


def _grid() -> list[t.Any]:
    cases = []
    for end, shape in ENDS.items():
        for rows, used in SORTED.items():
            query = shape.format(sorted=rows)
            marks = (
                [pytest.mark.xfail(strict=True, reason=_SIDE_NOT_IN_PARENTHESES)]
                if end.startswith("set operation") and rows in _NEEDS_PARENTHESES
                else []
            )
            cases.append(pytest.param(query, used, id=f"{end}: {rows}", marks=marks))
    return cases


@pytest.mark.parametrize(("query", "used"), _grid())
def test_an_order_that_ends_unread_is_warned_about(
    con: duckdb.DuckDBPyConnection, query: str, used: bool
) -> None:
    codes, rows = _run(con, query)
    assert codes.count(CODE) == (0 if used else 1), codes
    if not used:
        # It had no effect: the query without it returns the same rows.
        silent, same = _run(con, query.replace(" order by v", ""))
        assert CODE not in silent
        assert rows == same


@pytest.mark.parametrize("rows", SORTED)
def test_a_second_order_by_replaces_the_first_without_a_warning(
    con: duckdb.DuckDBPyConnection, rows: str
) -> None:
    compiled = asql.compile(f"{rows} order by -id", write="duckdb")
    assert [w.code for w in compiled.warnings] == []
    ids = [row[0] for row in con.sql(compiled.sql[0]).fetchall()]
    assert ids == sorted(ids, reverse=True)


@pytest.mark.parametrize(
    "query",
    [
        # The order is the result's.
        "from t order by v",
        "from t order by v where w > 1 select id, v",
        "from t order by v stash as s",
        "from t union all from u order by v",
        "from t order by v stash as s where s.w > 1",
        # No `order by` at all.
        "from t group by g (# as c)",
        # SQL's own subquery is not a pipeline's.
        "select * from (select * from t order by v) as q where id > 0",
    ],
)
def test_an_order_that_is_kept_is_not_warned_about(
    con: duckdb.DuckDBPyConnection, query: str
) -> None:
    assert _run(con, query)[0] == []


def test_the_warning_names_the_key_the_step_and_where_to_write_it() -> None:
    (warning,) = asql.compile(
        "from t order by v select id, g, v, w + 1 as z where z > 2 group by g (# as c)"
    ).warnings
    assert warning.code == CODE
    assert "`order by v`" in warning.message
    assert "`group by` makes rows that have no order" in warning.message
    assert warning.fix.startswith("Write the `order by` after `group by`")
    assert (warning.span.line, warning.span.column) == (1, 17)


def test_what_the_warning_says_to_write_has_no_warning(
    con: duckdb.DuckDBPyConnection,
) -> None:
    codes, _ = _run(con, "from t order by v group by g (# as c)")
    assert codes == [CODE]
    compiled = asql.compile("from t group by g (# as c) order by -c, g")
    assert compiled.warnings == []
    assert con.sql(compiled.sql[0]).fetchall()[-1] == ("c", 1)


def test_a_def_used_twice_warns_once() -> None:
    compiled = asql.compile(
        "def by_g() = order by v group by g (max(v) as v); from t by_g() by_g()"
    )
    assert [w.code for w in compiled.warnings] == [CODE]
