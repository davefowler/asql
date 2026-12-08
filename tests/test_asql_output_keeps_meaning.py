"""ASQL printed by `write="asql"` means what the input meant.

`asql.transpile(q, write="asql")` (and `sqlglot.transpile(read=ASQL,
write=ASQL)`) print the parsed query back. Whatever they print has to
compile to the SQL the input compiles to, and a query that is refused when
compiled to SQL is refused when written as ASQL too.
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError
from asql.playground.examples import get_all_examples_flat
from asql.playground.schema import PLAYGROUND_SCHEMA

from .test_order_before_select import SHOP
from .test_visual_roundtrip import CARRIED_ORDER

# From the review of #50: an `order by` written before a `select` reads the
# input columns; printed after the select it read the select's aliases.
ORDER_BEFORE_SELECT = (
    "from orders order by created_at select amount as created_at, prior(id)",
    "from orders order by created_at select amount as created_at",
    "from orders order by -amount select id as amount, status",
    "from orders where amount > 1 order by created_at select amount as created_at",
    "from orders order by created_at limit 5 select amount as created_at",
    "from orders order by created_at select id, running_sum(amount) as so_far",
    "from orders order by amount select id, amount * 2 as amount limit 3",
)


# Examples the ASQL generator does not print back as a query that parses.
# None is about ordering; each is older than this test (issue 47).
NOT_PRINTED_BACK_YET = {
    "cohort: Revenue Cohort with Running Total": (
        "`running_sum(x) over (...)` is printed with two OVER clauses"
    ),
    "reshaping: Explode Array": (
        "`from posts explode tags as tag` is printed `from postscross join UNNEST`"
    ),
    "reshaping: Explode and Aggregate": (
        "`from posts explode tags as tag` is printed `from postscross join UNNEST`"
    ),
}


def _examples() -> list[tuple[str, str]]:
    return [
        (f"{category}: {name}", query)
        for category, name, query in get_all_examples_flat()
    ]


def _only_a_comment(text: str) -> bool:
    text = text.strip()
    return text.startswith("/*") and text.index("*/") == len(text) - 2


def _normal(sql: str) -> exp.Expr:
    """The SQL as a tree, less two things that carry no meaning: the order
    of the names a `*` leaves out, and where NULLs sort in a random order
    (`sample 100` is printed back as the `order by rand() limit` it is)."""
    tree = sqlglot.parse_one(sql, read="duckdb")
    for star in tree.find_all(exp.Star):
        for key in ("except_", "except"):
            if star.args.get(key):
                star.set(key, sorted(star.args[key], key=lambda column: column.name))
    for ordered in tree.find_all(exp.Ordered):
        if isinstance(ordered.this, exp.Rand):
            ordered.set("nulls_first", None)
    return tree


def _same(left: list[str], right: list[str]) -> bool:
    def trees(statements: list[str]) -> list[exp.Expr]:
        # A statement that was only a comment is printed as one.
        return [_normal(sql) for sql in statements if not _only_a_comment(sql)]

    return trees(left) == trees(right)


def _check(query: str, write: str = "duckdb", **settings: object) -> None:
    expected = asql.transpile(query, write=write, **settings)
    printed = asql.transpile(query, write="asql", **settings)
    again = [
        sql
        for text in printed
        if not _only_a_comment(text)
        for sql in asql.transpile(text, write=write, **settings)
    ]
    assert _same(again, expected), "\n".join(["printed:", *printed, *again, *expected])


@pytest.mark.parametrize("query", ORDER_BEFORE_SELECT)
def test_an_order_written_before_the_select_stays_there(query):
    (printed,) = asql.transpile(query, write="asql")
    assert printed.index("order by") < printed.index("select")
    _check(query)
    # The path that never ran a compile pass.
    (through_sqlglot,) = sqlglot.transpile(query, read=asql.ASQL, write=asql.ASQL)
    assert through_sqlglot == printed


def test_an_order_written_after_the_select_stays_there():
    query = "from orders select amount as created_at order by created_at"
    (printed,) = asql.transpile(query, write="asql")
    assert printed.index("select") < printed.index("order by")
    _check(query)


@pytest.mark.parametrize(
    ("name", "query"), CARRIED_ORDER, ids=[n for n, _ in CARRIED_ORDER]
)
def test_an_order_a_stage_carries_is_read_back(name, query):
    # Printed as the stage and the steps that read it, it is carried again;
    # the compiler's column and ORDER BY are not printed.
    (printed,) = asql.transpile(query, write="asql")
    assert "_o" not in printed
    assert printed.count("order by") == query.count("order by")
    _check(query)
    _check(query, write="postgres")


@pytest.mark.parametrize(
    ("name", "query"), _examples(), ids=[name for name, _ in _examples()]
)
def test_playground_examples_mean_the_same_printed_back(name, query):
    try:
        asql.transpile(query, write="duckdb", schema=PLAYGROUND_SCHEMA)
    except ASQLError:
        pytest.skip("the example does not compile to DuckDB with the schema")
    if name in NOT_PRINTED_BACK_YET:
        with pytest.raises((ASQLError, sqlglot.errors.SqlglotError, AssertionError)):
            _check(query, schema=PLAYGROUND_SCHEMA)
        pytest.xfail(NOT_PRINTED_BACK_YET[name])
    _check(query, schema=PLAYGROUND_SCHEMA)


class TestDiagnosticsWhenWritingASQL:
    """The checks of the compile stage say the query is wrong, whatever it is
    printed as. They run on a copy; the tree printed is the one parsed."""

    WRONG = "from orders order by -total select region, amount * 2 as total"

    @pytest.mark.parametrize("write", ["duckdb", "asql", "visual_asql"])
    def test_an_error_is_raised_for_every_output(self, write):
        with pytest.raises(ASQLError) as error:
            asql.transpile(self.WRONG, write=write, schema=SHOP)
        assert error.value.code == "ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT"

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_warnings_are_reported(self, write):
        query = "from orders order by created_at select amount as created_at"
        # Without a schema the key is qualified on trust, and a warning says so.
        to_sql = asql.compile(query, write="duckdb")
        written = asql.compile(query, write=write)
        assert [d.code for d in to_sql.diagnostics]
        assert [d.code for d in written.diagnostics] == [
            d.code for d in to_sql.diagnostics
        ]

    def test_the_tree_printed_is_the_one_parsed(self):
        query = "from orders spine by month(created_at) (sum(amount) as revenue)"
        (text,) = asql.transpile(query, write="asql")
        assert "GENERATE_SERIES" not in text
