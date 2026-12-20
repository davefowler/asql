"""What the compiler's coded errors say: the branch reached, the names from
the query, and the place.

`tests/diagnostic_cases/` has one query per code; these cover the raise sites
and wordings one query per code does not.
"""

from __future__ import annotations

import string
from pathlib import Path

import pytest

import asql
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLCompilationError, ASQLError, ASQLResolutionError
from asql.schema import Column, Schema, Table
from asql.semantic import load_graph
from asql.stdlib import REGISTRY

_GRAPH = Path(__file__).parent / "semantic" / "marketplace.graph.yaml"


def _error(sql: str, **settings: object) -> Diagnostic:
    with pytest.raises(ASQLError) as raised:
        asql.compile(sql, **settings)
    assert raised.value.diagnostic is not None, raised.value
    return raised.value.diagnostic


def _tables(tables: dict[str, tuple[str, ...]]) -> Schema:
    schema = Schema()
    for name, columns in tables.items():
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
    return schema


def _graph() -> Schema:
    return Schema.from_graph(load_graph(_GRAPH))


# --- bucket: each way of calling it wrongly names what is wrong ----------------


@pytest.mark.parametrize(
    ("call", "problem"),
    [
        ("bucket(amount)", "no boundaries were given"),
        ("bucket(amount, limits)", "`limits` is not a list of boundaries"),
        ("bucket(amount, [100])", "fewer than two numeric boundaries were given (1)"),
        (
            "bucket(amount, start=0, end=100, width=0)",
            "width is 0, which is not greater than zero",
        ),
        (
            "bucket(amount, start=0, end=100)",
            "neither a list of boundaries nor all of start, end and width",
        ),
        (
            "bucket(amount, start='a', end=100, width=10)",
            "start is `'a'`, which is not a number",
        ),
        (
            "bucket(amount, start=0, end=limit, width=10)",
            "end is `limit`, which is not a number",
        ),
        (
            "bucket(amount, start=100, end=0, width=10)",
            "end (0) is less than start (100)",
        ),
        (
            "bucket(amount, start=5, end=5, width=10)",
            "fewer than two numeric boundaries were given (1)",
        ),
    ],
)
def test_bucket_usage_names_the_argument(call: str, problem: str) -> None:
    error = _error(f"from orders select {call} as size")
    assert error.code == "ERR-BUCKET-USAGE"
    assert problem in error.message
    assert "bucket(amount, [0, 100, 1000])" in error.fix


# --- # table --------------------------------------------------------------------


def test_count_entity_with_the_conventional_key_on_two_tables_is_ambiguous() -> None:
    schema = _tables(
        {
            "orders": ("id", "user_id"),
            "shipments": ("id", "order_id", "user_id"),
            "users": ("id",),
        }
    )
    error = _error(
        "from orders & shipments on orders.id = shipments.order_id select # users",
        schema=schema,
    )
    assert error.code == "ERR-COUNT-ENTITY-AMBIGUOUS"
    assert "several tables have 'user_id'" in error.message


def test_count_entity_of_a_table_without_a_primary_key() -> None:
    error = _error(
        "from users select # users", schema=_tables({"users": ("name", "email")})
    )
    assert error.code == "ERR-COUNT-ENTITY-NO-KEY"
    assert "table 'users' has no primary key" in error.message


@pytest.mark.parametrize(
    ("query", "tables", "code"),
    [
        (
            "from orders\nselect # products",
            {"orders": ("id", "user_id"), "products": ("id",)},
            "ERR-COUNT-ENTITY-NO-KEY",
        ),
        (
            "from users\nselect # users",
            {"users": ("name", "email")},
            "ERR-COUNT-ENTITY-NO-KEY",
        ),
        (
            "from orders & shipments on orders.id = shipments.order_id\nselect # users",
            {
                "orders": ("id", "user_id"),
                "shipments": ("id", "order_id", "user_id"),
                "users": ("id",),
            },
            "ERR-COUNT-ENTITY-AMBIGUOUS",
        ),
    ],
)
def test_count_entity_errors_say_where(
    query: str, tables: dict[str, tuple[str, ...]], code: str
) -> None:
    error = _error(query, schema=_tables(tables))
    assert error.code == code
    assert error.span is not None
    assert error.span.line == 2
    assert "\n  At: line 2, column " in error.render()


# --- metrics ---------------------------------------------------------------------

_ITEMS = (
    "from transactions & line_items "
    "on transactions.transaction_id = line_items.transaction_id\n"
)


def test_metric_over_a_join_without_group_by_asks_for_one() -> None:
    error = _error(_ITEMS + "select volume", schema=_graph())
    assert error.code == "ERR-METRIC-JOIN-NEEDS-GROUP-BY"
    assert "volume has no group by" in error.message
    assert "Add a `group by`" in error.fix


def test_grouped_metric_with_fanout_protection_off_names_the_setting() -> None:
    error = _error(
        _ITEMS + "group by transactions.status ( volume )",
        schema=_graph(),
        fanout_protection=False,
    )
    assert error.code == "ERR-METRIC-JOIN-NEEDS-FANOUT-PROTECTION"
    assert "`fanout_protection` off" in error.message
    assert "has no group by" not in error.message
    # The query has a group by: the fix must not ask for one.
    assert "group by" not in error.fix
    assert "fanout_protection" in error.fix


@pytest.mark.parametrize(
    ("query", "code"),
    [
        (
            "from line_items\ngroup by quantity ( volume )",
            "ERR-METRIC-WRONG-MODEL",
        ),
        (
            "from transactions\ngroup by buyer.nickname ( volume )",
            "ERR-ATTRIBUTE-NOT-FOUND",
        ),
        (
            "from transactions\ngroup by buyer.region ( volume )",
            "ERR-ATTRIBUTE-GRAIN-NOT-UNIQUE",
        ),
        ("from user_addresses\nselect as_of.ts", "ERR-RELATIONSHIP-PREDICATE-KEY"),
        (_ITEMS + "group by line_items.quantity ( volume )", "ERR-METRIC-UNSAFE-JOIN"),
    ],
)
def test_metric_errors_say_where(query: str, code: str) -> None:
    error = _error(query, schema=_graph())
    assert error.code == code
    assert error.span is not None
    assert "\n  At: line " in error.render()


def test_unsafe_join_error_points_at_the_join() -> None:
    error = _error(
        "from transactions\n& line_items "
        "on transactions.transaction_id = line_items.transaction_id\n"
        "group by line_items.quantity ( volume )",
        schema=_graph(),
    )
    assert error.span is not None
    assert (error.span.line, error.span.column) == (2, 3)


# --- windows that take their ordering from the query -------------------------------


def test_prior_without_an_ordering() -> None:
    error = _error("from sales select day, prior(amount) as before")
    assert error.code == "ERR-WINDOW-NEEDS-ORDER"
    assert error.message.startswith("`prior()` needs an ordering")


def test_ordering_by_the_position_of_the_window_itself() -> None:
    error = _error("from sales select day, running_sum(amount) as total order by 2")
    assert error.code == "ERR-WINDOW-ORDERED-BY-ITSELF"
    assert "`order by 2`" in error.message


def test_position_past_the_select_list_gives_the_real_count() -> None:
    error = _error("from sales select day, running_sum(amount) as total order by 3")
    assert error.code == "ERR-ORDER-POSITION-OUT-OF-RANGE"
    assert "it selects 2" in error.message


@pytest.mark.parametrize("position", [1, 2, 3])
def test_position_at_or_past_a_star_is_refused_not_guessed(position: int) -> None:
    # `*` stands for a number of columns unknown here: position 1 is not `*`,
    # position 2 need not be the window, and nothing says how many there are.
    error = _error(
        f"from sales select *, running_sum(amount) as total order by {position}"
    )
    assert error.code == "ERR-ORDER-POSITION-AFTER-STAR"
    assert f"`order by {position}`" in error.message
    assert "selects" not in error.message


def test_position_before_a_star_still_resolves() -> None:
    (sql,) = asql.compile(
        "from sales select day, *, running_sum(amount) as total order by 1"
    ).sql
    assert "OVER (ORDER BY day" in sql


# --- the message alone identifies the problem ---------------------------------------


def test_ambiguous_left_table_message_names_the_candidates() -> None:
    from .diagnostic_cases.joins import CASES

    error = _error(**CASES["ERR-JOIN-AMBIGUOUS-LEFT"])  # type: ignore[arg-type]
    for candidate in ("notes.user_id = users.id", "notes.order_id = orders.id"):
        assert candidate in error.message
        assert candidate in error.fix


def test_no_relationship_message_says_what_the_convention_would_guess() -> None:
    error = _error("from orders & users")
    assert error.code == "ERR-JOIN-NO-RELATIONSHIP"
    assert "orders.user_id = users.id" in error.message
    assert "`join users on orders.user_id = users.id`" in error.fix


def test_unqualified_except_names_the_column_and_the_tables() -> None:
    error = _error(
        "from orders & users on orders.user_id = users.id except password_hash"
    )
    assert error.code == "ERR-STAR-COLUMN-NEEDS-TABLE"
    assert "`password_hash`" in error.message
    assert "orders, users" in error.message
    assert "`except <table>.password_hash`" in error.fix


@pytest.mark.parametrize(
    ("step", "named"),
    [
        ("order by name", "`order by`"),
        ("& teams on employees.team_id = teams.id", "a join"),
    ],
)
def test_recurse_after_a_step_names_the_step(step: str, named: str) -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        asql.compile(f"from employees {step} recurse(manager_id)")
    error = raised.value.diagnostic
    assert error is not None
    assert error.code == "ERR-RECURSE-AFTER-STEP"
    assert f"{named} before it would be lost" in error.message
    assert f"write {named} after recurse" in error.fix


def test_unknown_attribute_message_lists_the_ones_there_are() -> None:
    with pytest.raises(ASQLResolutionError) as raised:
        asql.compile(
            "from transactions group by buyer.nickname ( volume )", schema=_graph()
        )
    assert "country, country_lower, email, theme" in raised.value.message


def _fields(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


# ERR-FANOUT-UNPROTECTED builds its advice from the shape of the query. So do
# the stage-boundary error (what the stage outputs decides the way out) and the
# SQL -> ASQL codes that cover several clauses, each with its own replacement,
# and the try_cast refusal (the cast and the test to write, from the argument).
# An aggregate in GROUP BY is fixed one way after SELECT and another after
# `from`. What lets the rows be read in their order again depends on why
# they cannot be. A join with no relationship: the example condition and
# whether `infer_join_keys` would help depend on why the convention gave none.
# A window without an order: where the `order by` goes depends on whether a
# query in parentheses has one already.
# (ERR-FOREIGN-STEP: the fix is `{step}` in place of `{word}` where that is
# a query, and what the step registered for the word where it is not, e.g.
# the block of a `group by` for `summarize count(*)`. One sentence or the
# other, so the whole fix is a field.)
# A spelling that is not implemented has its own replacement; a comparison
# chain is two conditions or a value in parentheses, by what was chained.
_FIX_HAS_ITS_OWN_FIELDS = {
    "ERR-NOT-IMPLEMENTED",
    "ERR-COMPARISON-CHAIN",
    "ERR-JOIN-NO-RELATIONSHIP",
    "ERR-TARGET-NO-TRY-CAST",
    "ERR-ORDER-NOT-KEPT",
    "ERR-WINDOW-NEEDS-ORDER",
    "ERR-AGGREGATE-IN-GROUP-BY",
    "ERR-FANOUT-UNPROTECTED",
    "ERR-CLOSED-STAGE-REFERENCE",
    "ERR-FOREIGN-STEP",
    "ERR-NO-ASQL-SPELLING",
    "ERR-SQL-ALL-SHORTHAND",
    "ERR-SQL-DISTINCT-ON",
    "ERR-SQL-JOIN-KIND",
    "ERR-SQL-JOIN-USING",
    "ERR-SQL-LIMIT-VARIANT",
    "ERR-SQL-SAFE-FUNCTION",
}


@pytest.mark.parametrize(
    "code", sorted(set(REGISTRY.diagnostics) - _FIX_HAS_ITS_OWN_FIELDS)
)
def test_fix_uses_only_names_the_message_gives(code: str) -> None:
    """`DiagnosticDef`: "the fix may use only fields the message uses", so a
    reader of the message alone has every name from the query."""
    declared = REGISTRY.diagnostics[code]
    assert _fields(declared.fix) <= _fields(declared.message)


# --- naming what was written --------------------------------------------------------


def test_order_position_after_star_names_the_function_as_written() -> None:
    error = _error("from orders select *, running_sum(amount) as total order by 1")
    assert error.code == "ERR-ORDER-POSITION-AFTER-STAR"
    assert "`running_sum(amount)`" in error.message
    assert "SUM(" not in error.message


def test_unqualified_except_names_the_column_once() -> None:
    with pytest.raises(ASQLError) as raised:
        asql.compile(
            "from orders & users on orders.user_id = users.id except password_hash",
            write="postgres",
        )
    error = raised.value
    assert error.code == "ERR-STAR-COLUMN-NEEDS-TABLE"
    assert error.message.count("password_hash") == 1
    with pytest.raises(ASQLError) as raised:
        asql.compile(
            "from orders & users on orders.user_id = users.id except x.password_hash",
            write="postgres",
        )
    assert "qualified with `x`" in raised.value.message
