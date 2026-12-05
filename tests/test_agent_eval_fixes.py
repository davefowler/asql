"""Defects found while running the agent evals (evals/rounds/)."""

from __future__ import annotations

import re

import pytest

from .fixtures import transpile


# A column named like a function, then a word step -----------------------------
@pytest.mark.parametrize(
    "step",
    [
        "extend revenue * 2 as doubled",
        "rename revenue as total",
        "per month first by -revenue",
        "rank by -revenue",
        "sample 10",
        "stash as totals",
    ],
)
def test_step_word_is_not_a_natural_function_argument(step: str) -> None:
    """`order by month` then a step on the next line: `month` is the column,
    not `month(extend)`."""
    with_alias = transpile(
        "from orders group by month(created_at) as m (sum(amount) as revenue) "
        f"order by m {step.replace('month', 'm')}"
    )
    named_month = transpile(
        "from orders group by month(created_at) as month (sum(amount) as revenue) "
        f"order by month {step}"
    )
    assert named_month == re.sub(r"\bm\b", "month", with_alias)


def test_natural_function_still_takes_a_column_argument() -> None:
    assert transpile("from orders select sum amount as total") == (
        "SELECT SUM(amount) AS total FROM orders"
    )
    # `rank`, `number` are step words only before `by`.
    assert transpile("from t select max rank as top") == (
        "SELECT MAX(rank) AS top FROM t"
    )
