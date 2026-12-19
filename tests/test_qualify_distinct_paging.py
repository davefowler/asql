"""`lift_paging_out_of_qualify` on a SELECT that has DISTINCT, QUALIFY and an
ordering key DISTINCT could not carry.

No ASQL query compiles to that SELECT today (`select distinct` and a ranking
step are staged apart; the whole suite, slow tests included, never enters the
branch), so the pass is given the tree directly. The SQL it returns for a
target without QUALIFY is plain SQL and runs on DuckDB, beside the QUALIFY
form DuckDB runs natively.
"""

from __future__ import annotations

import pytest
import sqlglot

from asql.stdlib.targets.qualify import lift_paging_out_of_qualify
from tests.conftest import Row, run, unordered

SETUP = """create table t as select * from (values
    (1, 1, 9), (1, 2, 8), (2, 1, 7), (2, 2, 1), (3, 1, 5)) v(a, c, b)"""
FIRST_OF_EACH = "QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY c) = 1"


def both(query: str) -> tuple[list[Row], list[Row]]:
    """The rows of `query` as DuckDB runs it, and as rewritten for PostgreSQL."""
    tree = sqlglot.parse_one(query, read="duckdb")
    rewritten = lift_paging_out_of_qualify(tree, "postgres").sql(dialect="postgres")
    assert "QUALIFY" not in rewritten
    return run(query, SETUP), run(rewritten, SETUP)


def test_without_distinct_the_key_is_carried_and_the_limit_moves_out() -> None:
    native, rewritten = both(f"SELECT a FROM t {FIRST_OF_EACH} ORDER BY b LIMIT 2")
    assert native == rewritten == [(3,), (2,)]


def test_distinct_with_a_key_it_selects_pages_outside() -> None:
    native, rewritten = both(
        f"SELECT DISTINCT a FROM t {FIRST_OF_EACH} ORDER BY a DESC LIMIT 2"
    )
    assert native == rewritten == [(3,), (2,)]


def test_distinct_with_another_key_and_no_paging_keeps_the_rows() -> None:
    # The ordering stays inside, with the column it names: the rows are the
    # same, and nothing outside orders them.
    native, rewritten = both(f"SELECT DISTINCT a FROM t {FIRST_OF_EACH} ORDER BY b")
    assert unordered(native) == unordered(rewritten) == [(1,), (2,), (3,)]
    # Carried as a column, the key would be one more thing to be distinct by:
    # the first row of each `c` is a = 1, with two values of b.
    native, rewritten = both(
        "SELECT DISTINCT a FROM t "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY c ORDER BY a) = 1 ORDER BY b"
    )
    assert native == rewritten == [(1,)]


@pytest.mark.xfail(
    strict=True,
    reason="DISTINCT, QUALIFY, an ordering key that is not selected and a LIMIT: "
    "the pass leaves the statement as it is, and sqlglot's rewrite limits the "
    "rows before the QUALIFY filter (one row where there are two). Unreachable "
    "from ASQL today; if it becomes reachable it has to be refused with a code",
)
def test_distinct_with_another_key_and_a_limit() -> None:
    native, rewritten = both(
        f"SELECT DISTINCT a FROM t {FIRST_OF_EACH} ORDER BY b LIMIT 2"
    )
    assert native == rewritten
