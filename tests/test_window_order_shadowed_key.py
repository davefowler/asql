"""A window after a query in parentheses that orders its rows.

A query in parentheses is a table, and a table has no order: `prior()`
outside it has none to take, whatever the query inside sorts by or names
its columns. (`from (from orders order by created_at select *, amount as
created_at)` returns two columns named `created_at`; read by that name
outside, the ordering would be by the amount, or ambiguous.) The window is
refused, and the fix, an `order by` of the pipeline's own, compiles.
"""

from __future__ import annotations

import pytest

import asql
from asql.errors import ASQLCompilationError
from tests.conftest import rows

SETUP = """create table orders as select * from (values
    (1, date '2024-01-03', 30), (2, date '2024-01-01', 20), (3, date '2024-01-02', 10)
) v(id, created_at, amount)"""


@pytest.mark.parametrize(
    "inner",
    [
        "from orders order by created_at select *, amount as created_at",
        # Names are compared as the databases compare unquoted ones.
        "from orders order by created_at select *, amount as CREATED_AT",
        "from orders order by CREATED_AT select *, amount as created_at",
        "from orders order by created_at select *, amount + 1 as created_at",
        # Any column of a key, and any key.
        "from orders order by created_at + interval 1 day select *, amount as created_at",
        "from orders order by amount, id select *, created_at as id",
        # ... and a key the query keeps.
        "from orders order by created_at select *, amount as other",
        "from orders select *, amount as sort order by sort",
    ],
)
def test_the_order_inside_the_parentheses_is_not_the_window_s(inner: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"from ({inner}) select id, prior(id) as p")
    assert refused.value.code == "ERR-WINDOW-NEEDS-ORDER"


def test_an_order_by_of_the_pipeline_orders_the_window() -> None:
    # By created_at the ids run 2, 3, 1; by amount they would run 3, 2, 1.
    inner = "from orders order by created_at select *, amount as other"
    assert rows(
        f"from ({inner}) order by created_at select id, prior(id) as p", SETUP
    ) == [(2, None), (3, 2), (1, 3)]
    assert rows(
        "from (from orders select *, amount as sort) order by sort "
        "select id, prior(id) as p",
        SETUP,
    ) == [(3, None), (2, 3), (1, 2)]


def test_the_fix_is_the_order_by_after_the_parentheses() -> None:
    inner = "from orders order by created_at select *, amount as other"
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"from ({inner}) select id, prior(id) as p")
    fix = refused.value.diagnostic.fix
    assert "(`from (...) order by created_at ...`)" in fix
    # As the fix says, with the query that was in the parentheses in them.
    # The rows are the ones the window had when it read the order through
    # the parentheses: by created_at the ids run 2, 3, 1.
    moved = "from (...) order by created_at".replace(
        "...", inner.replace(" order by created_at", "")
    )
    compiled = asql.compile(f"{moved} select id, prior(id) as p")
    assert compiled.warnings == []
    assert rows(f"{moved} select id, prior(id) as p", SETUP) == [
        (2, None),
        (3, 2),
        (1, 3),
    ]


def _refused(query: str) -> ASQLCompilationError:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(query)
    assert refused.value.code == "ERR-WINDOW-NEEDS-ORDER"
    # The query in the parentheses has an `order by`: it is not the window's.
    assert "has no `order by`" not in refused.value.diagnostic.message
    assert "the `order by` in the parentheses" in refused.value.diagnostic.message
    return refused.value


def test_an_order_the_inner_query_keeps_rows_by_is_repeated() -> None:
    # The two first orders by created_at are 2 and 3. Moving the `order by`
    # out would keep two other rows; it is written again outside.
    inner = "from orders order by created_at limit 2"
    fix = _refused(f"from ({inner}) select id, prior(id) as p").diagnostic.fix
    assert fix.startswith("Write the `order by` after the parentheses as well")
    assert "leave the one inside" in fix
    assert rows(
        f"from ({inner}) order by created_at select id, prior(id) as p", SETUP
    ) == [(2, None), (3, 2)]


def test_a_key_the_inner_query_leaves_out_is_kept_in_it() -> None:
    fix = _refused(
        "from (from orders order by created_at select id) select id, prior(id) as p"
    ).diagnostic.fix
    assert fix.startswith("Move the `order by` to after the parentheses")
    assert "keeping `created_at` in the columns" in fix
    assert rows(
        "from (from orders select id, created_at) order by created_at "
        "select id, prior(id) as p",
        SETUP,
    ) == [(2, None), (3, 2), (1, 3)]


def test_a_key_left_out_of_a_query_that_keeps_rows_by_it() -> None:
    fix = _refused(
        "from (from orders order by created_at select id limit 2) "
        "select id, prior(id) as p"
    ).diagnostic.fix
    assert "after the parentheses as well" in fix
    assert "keeping `created_at` in the columns" in fix
    assert rows(
        "from (from orders order by created_at select id, created_at limit 2) "
        "order by created_at select id, prior(id) as p",
        SETUP,
    ) == [(2, None), (3, 2)]


def test_a_key_whose_name_another_column_has_is_named_apart() -> None:
    # Outside, `created_at` is the amount: sorting by it is another order
    # (by amount the ids run 3, 2, 1).
    fix = _refused(
        "from (from orders order by created_at select id, amount as created_at) "
        "select id, prior(id) as p"
    ).diagnostic.fix
    assert "another column the query in the parentheses returns has the name" in fix
    assert rows(
        "from (from orders select id, amount as created_at, "
        "orders.created_at as sort_key) order by sort_key select id, prior(id) as p",
        SETUP,
    ) == [(2, None), (3, 2), (1, 3)]
