"""What follows the aggregate block of `group by`.

The block is the parenthesis that ends the step. With a stray word after it
the step does not end there, and the block was read as a call to the last
key (`status (sum(amount) as total)` as the function `status`), so the error
blamed the block and told the user to write what was written. The error is
the stray token's.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLError, ASQLSyntaxError

BLOCKS = [
    "status (sum(amount) as total)",
    "status, region (sum(amount) as total)",
    "status, region (sum(amount) as total, count(*) as n)",
    "month(created_at) (sum(amount) as total)",
    "month(created_at) as m (sum(amount) as total)",
    "left(status, 2), region (sum(amount) as total)",
    "o.status (sum(amount) as total)",
    "`status` (sum(amount) as total)",
    "status (sum(amount))",
    "status (# as total)",
    "created_at::date (sum(amount) as total)",
]


def _error(query: str) -> ASQLSyntaxError:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    assert isinstance(raised.value, ASQLSyntaxError)
    return raised.value


def _at(error: ASQLError) -> int:
    assert error.diagnostic is not None and error.diagnostic.span is not None
    return error.diagnostic.span.column


@pytest.mark.parametrize("block", BLOCKS)
def test_a_misspelt_step_after_the_block_is_the_error(block: str) -> None:
    query = f"from orders as o group by {block} wher total > 5"
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert _at(error) == query.index("wher") + 1
    assert "`where`" in error.diagnostic.fix
    assert asql.transpile(query.replace("wher", "where"))


@pytest.mark.parametrize("block", BLOCKS)
@pytest.mark.parametrize("stray", ["if total > 5", "foo", "foo bar", "5", "+ 1", ", x"])
def test_a_stray_token_after_the_block_is_the_error(block: str, stray: str) -> None:
    query = f"from orders as o group by {block} {stray}"
    error = _error(query)
    assert error.code == "ERR-UNEXPECTED-TOKEN"
    assert _at(error) == len(f"from orders as o group by {block} ") + 1
    assert error.diagnostic.fields["found"] == repr(stray.split()[0])
    assert "next pipeline step" in error.diagnostic.message


@pytest.mark.parametrize("block", BLOCKS)
@pytest.mark.parametrize(
    "step",
    [
        "where total > 5",
        "having total > 5",
        "select *",
        "order by -total",
        "limit 5",
        "offset 2",
        "extend total * 2 as double",
        "distinct",
        "sample 5",
        "& regions on regions.id = 1",
        "| where total > 5",
        "union from archived group by status (sum(amount) as total)",
        "stash as totals from totals",
    ],
)
def test_a_step_after_the_block_still_follows_it(block: str, step: str) -> None:
    alone = asql.transpile(f"from orders as o group by {block}")[0]
    (sql,) = asql.transpile(f"from orders as o group by {block} {step}")
    # The block was read as the block: its aggregate is in the projection of
    # the grouped query, and no key is a call that swallowed it.
    grouped = sqlglot.parse_one(alone, read="duckdb")
    assert grouped.args["group"] is not None
    assert all(
        not key.find(sqlglot.exp.AggFunc) for key in grouped.args["group"].expressions
    )
    assert sqlglot.parse_one(sql, read="duckdb").find(sqlglot.exp.Group) is not None


def test_a_block_in_a_nested_pipeline_followed_by_a_typo() -> None:
    query = "from (from orders group by status (sum(amount) as total) wher total > 5)"
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert _at(error) == query.index("wher") + 1


# --- a key that is a call, with nothing that reads as a block -----------------


@pytest.mark.parametrize(
    ("keys", "sql"),
    [
        ("month(d) m", "SELECT DATE_TRUNC('MONTH', d) AS m FROM orders GROUP BY m"),
        (
            "cast(a as int)",
            "SELECT CAST(a AS INT) AS cast_a FROM orders GROUP BY CAST(a AS INT)",
        ),
        (
            "cast(a as int), b",
            "SELECT CAST(a AS INT) AS cast_a, b FROM orders GROUP BY CAST(a AS INT), b",
        ),
    ],
)
def test_a_call_with_no_aggregate_in_it_is_a_key(keys: str, sql: str) -> None:
    (compiled,) = asql.transpile(f"from orders group by {keys}")
    assert sqlglot.parse_one(compiled, read="duckdb") == sqlglot.parse_one(
        sql, read="duckdb"
    )


def test_an_aggregate_in_a_known_functions_call_is_still_said_to_be_one() -> None:
    error = _error("from orders group by coalesce(sum(a), 0) foo")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"


def test_a_parenthesized_key_that_is_an_aggregate_is_said_to_be_one() -> None:
    error = _error("from orders group by status, (count(*) > 1) as busy select *")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    assert "a grouping key cannot be an aggregate" in error.diagnostic.message
