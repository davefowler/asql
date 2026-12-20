"""The ranking steps (`rank`, `number`, ...): several ordering keys and their directions."""

from __future__ import annotations

import pytest

import asql
from asql.errors import ASQLError

from .fixtures import transpile


# Several ordering keys in `per`, `rank by`, `deduplicate` ---------------------
def test_ranking_steps_take_several_ordering_keys() -> None:
    """A tie-break is the usual second key: `first by -order_date, -id`."""
    over = "OVER (PARTITION BY customer_id ORDER BY order_date DESC, id DESC)"
    assert transpile("from orders per customer_id first by -order_date, -id") == (
        f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1"
    )
    assert transpile(
        "from orders deduplicate by customer_id order by -order_date, -id"
    ) == (f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1")
    assert transpile("from orders per customer_id last by order_date, id") == (
        f"SELECT * FROM orders QUALIFY ROW_NUMBER() {over} = 1"
    )
    assert transpile("from orders per customer_id rank by -order_date, -id as r") == (
        f"SELECT *, RANK() {over} AS r FROM orders"
    )
    assert transpile("from orders number by -order_date, id as n") == (
        "SELECT *, ROW_NUMBER() OVER (ORDER BY order_date DESC, id ASC) AS n FROM orders"
    )
    # A step follows on the same line.
    assert transpile(
        "from orders per customer_id first by -order_date, -id select id"
    ).endswith("SELECT id FROM __tmp1")


def test_ranking_steps_take_desc_and_asc() -> None:
    assert transpile("from orders per customer_id first by order_date desc, id") == (
        "SELECT * FROM orders QUALIFY ROW_NUMBER() OVER "
        "(PARTITION BY customer_id ORDER BY order_date DESC, id ASC) = 1"
    )
    assert transpile("from orders rank by amount asc as r") == (
        "SELECT *, RANK() OVER (ORDER BY amount ASC) AS r FROM orders"
    )


@pytest.mark.parametrize(
    "step",
    [
        "per customer_id first by -order_date desc",
        "per customer_id last by -order_date asc",
        "per customer_id rank by id, -order_date desc as r",
        "rank by -amount desc as r",
        "number by -amount asc",
        "dense rank by -amount desc",
        "deduplicate by customer_id order by -order_date desc",
    ],
)
def test_ranking_step_refuses_a_direction_given_twice(step: str) -> None:
    """`-col desc`: descending twice, or `-(col desc)`, ascending. It was
    read as ascending without a word."""
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError, match="ERR-ORDER-DIRECTION-TWICE") as raised:
        transpile(f"from orders {step}")
    assert "-order_date" in str(raised.value) or "-amount" in str(raised.value)


@pytest.mark.parametrize(
    ("query", "after"),
    [
        ("from t number x", "number"),
        ("from t number 5", "number"),
        ("from t rank x", "rank"),
        ("from t dense rank x", "dense rank"),
        ("from orders rank where rank.a = 1", "rank"),
        ("from orders rank", "rank"),
        ("from orders dense rank where x = 1", "dense rank"),
        ("from orders number", "number"),
    ],
)
def test_a_ranking_step_without_by_says_so(query: str, after: str) -> None:
    """The step is the word where a step starts; `by` is what is missing."""
    with pytest.raises(ASQLError) as refused:
        asql.transpile(query)
    assert refused.value.code == "ERR-MISSING-KEYWORD"
    assert f"Expected `by` after `{after}`" in str(refused.value)


def test_a_table_named_rank_is_still_a_table() -> None:
    assert transpile("from rank where rank.a = 1") == (
        "SELECT * FROM rank WHERE rank.a = 1"
    )
