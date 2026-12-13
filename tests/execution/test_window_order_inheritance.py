"""A window takes the ordering of the rows it reads, whatever the select
that holds it names its columns.

`order by created_at` and then `select amount as created_at, prior(id)`:
the ordering was written for the rows before the select, so it is by the
input column, in the window and in the rows that come back. Each case runs
on every database the tests reach and is compared, in order, with the rows
of a hand-written SQL query.
"""

from __future__ import annotations

import typing as t

import pytest

from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.testing.executors import EXECUTORS, get_available_executors

from ..fixtures import transpile


@pytest.fixture(params=get_available_executors())
def executor(request: pytest.FixtureRequest) -> t.Any:
    instance = EXECUTORS[request.param]()
    instance.setup()
    # The second has the same rows under a name that needs its quotes.
    for name in ("orders", '"MixedOrders"'):
        instance.create_table(
            name,
            columns={
                "id": "INT",
                "amount": "INT",
                "created_at": "DATE",
                "region": "VARCHAR",
            },
            # Not in the order of any column the tests order by.
            rows=[
                (2, 10, "2024-01-02", "a"),
                (1, 30, "2024-01-01", "b"),
                (3, 20, "2024-01-03", "a"),
            ],
        )
    yield instance
    instance.teardown()


def _schema(executor: t.Any) -> str:
    """The schema the executor's tables are in."""
    return str(getattr(executor, "schema", "main"))


def _names_its_columns(source: str) -> bool:
    """The source selects the columns by name: a `*` of its rows is known
    without a schema."""
    return "select id, amount, created_at, region" in SOURCES[source]


# Where the ordering is written, relative to the select that holds the window.
SOURCES = {
    "earlier stage": "from orders select id, amount, created_at, region order by {order} ",
    "same stage": "from orders order by {order} ",
    "limit between": "from orders order by {order} limit 2 ",
    "parenthesized, no alias": (
        "from (from orders select id, amount, created_at, region order by {order}) "
    ),
    # The relation's name is what qualifies the key: its quotes, an alias
    # that needs them, and a table read through its schema.
    "quoted mixed-case table": "from `MixedOrders` order by {order} ",
    "quoted alias": "from orders as `O` order by {order} ",
    "schema-qualified table": "from {schema}.orders order by {order} ",
    "quoted table, earlier stage": (
        "from `MixedOrders` select id, amount, created_at, region order by {order} "
    ),
}

BY_DATE = "o.created_at"
BY_REGION = "o.region, o.amount desc"

# name: (the ordering, the steps after it, the SQL that says what they mean).
# In the SQL `o` is the table, so `o.created_at` is the input column whatever
# the select list calls its columns.
SHADOWS: dict[str, tuple[str, str, str]] = {
    "no shadow": (
        "created_at",
        "select id, amount, prior(id) as p",
        f"select id, amount, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "key not selected": (
        "created_at",
        "select id, prior(id) as p",
        f"select id, lag(id) over (order by {BY_DATE}) from orders o order by {BY_DATE}",
    ),
    "same-name alias": (
        "created_at",
        "select id, amount as created_at, prior(id) as p",
        f"select id, amount, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "alias in another case": (
        "created_at",
        "select id, amount as CREATED_AT, prior(id) as p",
        f"select id, amount, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "running total under the key's name": (
        "created_at",
        "select id, running_sum(amount) as created_at",
        f"select id, sum(amount) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "* replace": (
        "created_at",
        "select * replace (amount as created_at), prior(id) as p",
        f"select id, amount, amount, region, lag(id) over (order by {BY_DATE}) "
        f"from orders o order by {BY_DATE}",
    ),
    "* rename": (
        "created_at",
        "select * rename (amount as created_at), prior(id) as p",
        f"select id, amount, created_at, region, lag(id) over (order by {BY_DATE}) "
        f"from orders o order by {BY_DATE}",
    ),
    "key renamed": (
        "created_at",
        "select id, created_at as day select id, day, prior(id) as p",
        f"select id, created_at, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "key renamed by * rename": (
        "created_at",
        "rename created_at as day select id, day, prior(id) as p",
        f"select id, created_at, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "key renamed, name reused": (
        "created_at",
        "select id, created_at as day, amount as created_at "
        "select id, created_at, prior(id) as p",
        f"select id, amount, lag(id) over (order by {BY_DATE}) from orders o "
        f"order by {BY_DATE}",
    ),
    "two keys, one shadowed": (
        "region, -amount",
        "select id, id as amount, running_sum(id) as total",
        f"select id, id, sum(id) over (order by {BY_REGION}) from orders o "
        f"order by {BY_REGION}",
    ),
    "two keys, both shadowed": (
        "region, -amount",
        "select id as region, id as amount, prior(id) as p",
        f"select id, id, lag(id) over (order by {BY_REGION}) from orders o "
        f"order by {BY_REGION}",
    ),
}

# The ordering column is gone from the rows the window reads: the stage
# carries it, and the window runs in the order written all the same.
DROPPED = {
    "key dropped": (
        "except created_at extend prior(id) as p",
        "select id, amount, region, lag(id) over (order by {by}) from {table} o "
        "order by {by}",
    ),
    "key dropped by a select": (
        "select id, amount select id, prior(id) as p",
        "select id, lag(id) over (order by {by}) from {table} o order by {by}",
    ),
    "key replaced": (
        "replace created_at with amount extend prior(id) as p",
        "select id, amount, region, amount, lag(id) over (order by {by}) "
        "from {table} o order by {by}",
    ),
}


def _dates(rows: list[tuple[t.Any, ...]]) -> list[tuple[t.Any, ...]]:
    return [
        tuple(str(value) if hasattr(value, "year") else value for value in row)
        for row in rows
    ]


@pytest.mark.parametrize("shadow", SHADOWS)
@pytest.mark.parametrize("source", SOURCES)
def test_window_runs_in_the_order_written_before_it(
    executor: t.Any, source: str, shadow: str
) -> None:
    order, steps, reference = SHADOWS[shadow]
    query = SOURCES[source].format(order=order, schema=_schema(executor)) + steps
    if source == "limit between":
        reference += " limit 2"
    if (
        executor.dialect != "duckdb"
        and ("rename" in steps or "replace" in steps)
        and ("* re" in steps or not _names_its_columns(source))
    ):
        # `* replace` / `* rename` need a schema where the target has no
        # such star; so do the steps, where the statement does not name
        # the columns.
        with pytest.raises(ASQLDialectError) as refused:
            transpile(query, dialect=executor.dialect)
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
        return
    sql = transpile(query, dialect=executor.dialect)
    assert _dates(executor.execute(sql)) == _dates(executor.execute(reference)), sql


@pytest.mark.parametrize("dropped", DROPPED)
@pytest.mark.parametrize("source", SOURCES)
def test_window_order_by_a_column_that_is_gone(
    executor: t.Any, source: str, dropped: str
) -> None:
    steps, reference = DROPPED[dropped]
    query = SOURCES[source].format(order="created_at", schema=_schema(executor)) + steps
    if source == "parenthesized, no alias":
        # The ordering is the inner query's own: nothing carries it out of
        # the parentheses, and the window is not given one by guessing.
        with pytest.raises(
            ASQLCompilationError, match="ERR-WINDOW-ORDER-COLUMN-DROPPED"
        ):
            transpile(query)
        return
    reference = reference.format(by=BY_DATE, table="orders")
    if source == "limit between":
        reference += " limit 2"
    if (
        executor.dialect != "duckdb"
        and ("except" in steps or "replace" in steps)
        and not _names_its_columns(source)
    ):
        # The user's `except` / `replace` of the `*` needs a schema where
        # the target has no such star, and the statement does not name the
        # columns. (A `*` less only the carried key is listed from the
        # columns the steps name: no schema.)
        with pytest.raises(ASQLDialectError) as refused:
            transpile(query, dialect=executor.dialect)
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
        return
    sql = transpile(query, dialect=executor.dialect)
    assert _dates(executor.execute(sql)) == _dates(executor.execute(reference)), sql


@pytest.mark.parametrize("source", ["same stage", "limit between"])
def test_rows_come_back_in_the_order_written_before_a_select(
    executor: t.Any, source: str
) -> None:
    """Without a window too: `order by created_at select amount as created_at`."""
    query = (
        SOURCES[source].format(order="created_at") + "select id, amount as created_at"
    )
    reference = "select id, amount from orders o order by o.created_at"
    if source == "limit between":
        reference += " limit 2"
    sql = transpile(query, dialect=executor.dialect)
    assert executor.execute(sql) == executor.execute(reference), sql


def test_an_order_by_written_after_the_select_reads_its_aliases(
    executor: t.Any,
) -> None:
    sql = transpile(
        "from orders select id, amount as created_at, prior(id) as p order by created_at",
        dialect=executor.dialect,
    )
    assert executor.execute(sql) == executor.execute(
        "select id, amount, lag(id) over (order by amount) from orders order by amount"
    )
