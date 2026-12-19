"""`when` expressions, by the rows they give.

Every form in the reference (`docs/spec.md`, "Multi-Branch Conditionals") and
every branch of the parser (`asql/stdlib/syntax.py`, `_when`) is compiled, run
on DuckDB and compared with the value each seeded row must get. The rows are
chosen so that `and` and `or`, a comparison and its neighbour, and a branch
and the one after it never give the same answer.
"""

from __future__ import annotations

import typing as t

import pytest

from asql.errors import ASQLSyntaxError
from tests.conftest import compile_, rows

#  id  a     b  status     flag   n
SETUP = """create table t as select * from (values
    (1, 2,    2, 'active',  true,  3),
    (2, 2,    1, 'pending', false, 10),
    (3, 0,    2, 'deleted', true,  15),
    (4, 0,    0, NULL,      NULL,  40),
    (5, NULL, 2, 'shipped', false, NULL)) v(id, a, b, status, flag, n)"""


def values(expression: str) -> list[t.Any]:
    """What `expression` is for rows 1 to 5."""
    return [
        value
        for (_, value) in rows(
            f"from t select id, {expression} as r order by id", SETUP
        )
    ]


CASES: dict[str, list[t.Any]] = {
    # A compound condition: `and` binds tighter than `or`, wherever each stands.
    "when a > 1 and b = 2 then 'x', otherwise 'y'": ["x", "y", "y", "y", "y"],
    "when a > 1 or b = 2 then 'x', otherwise 'y'": ["x", "x", "x", "y", "x"],
    "when a > 1 and b = 2 and n = 3 then 'x', otherwise 'y'": [*"xyyyy"],
    "when a > 1 and b = 2 or n = 40 then 'x', otherwise 'y'": [*"xyyxy"],
    "when a > 1 or b = 2 and n = 15 then 'x', otherwise 'y'": [*"xxxyy"],
    "when (a > 1 or b = 2) and n = 15 then 'x', otherwise 'y'": [*"yyxyy"],
    "when a > 1 and flag then 'x', otherwise 'y'": [*"xyyyy"],
    "when a + b = 4 and n = 3 then 'x', otherwise 'y'": [*"xyyyy"],
    # ... in a later branch as well.
    "when a > 1 and b = 2 then 'x', a = 0 and b = 0 then 'z', otherwise 'y'": [
        *"xyyzy"
    ],
    "when a > 1 or b = 0 then 'x', a = 0 or n = 15 then 'z', otherwise 'y'": [*"xxzxy"],
    "when a > 1 and b = 2 then 'x', b = 2 then 'b', otherwise 'y'": [*"xybyb"],
    "when n < 10 then 'a', n < 20 or a = 0 then 'b', otherwise 'c'": [*"abbbc"],
    # A bare column is its own condition; NULL is not true.
    "when flag then 'yes', otherwise 'no'": ["yes", "no", "yes", "no", "no"],
    "when not flag then 'no', otherwise 'yes'": ["yes", "no", "yes", "yes", "no"],
    "when flag or n = 40 then 'x', otherwise 'y'": [*"xyxxy"],
    "when flag then 'yes', n > 20 then 'big', otherwise 'no'": [
        "yes",
        "no",
        "yes",
        "big",
        "no",
    ],
    # No `otherwise`: NULL where no branch holds.
    "when flag then 'yes'": ["yes", None, "yes", None, None],
    "when n <= 3 then 'a', > 20 then 'c'": ["a", None, None, "c", None],
    "when a > 1 then 'x', b = 2 then 'y'": ["x", "x", "y", None, "y"],
    # `otherwise` and `else`, with and without the comma before them.
    "when a > 1 then 'x', otherwise 'y'": [*"xxyyy"],
    "when a > 1 then 'x' otherwise 'y'": [*"xxyyy"],
    "when a > 1 then 'x', else 'y'": [*"xxyyy"],
    "when a > 1 then 'x' else 'y'": [*"xxyyy"],
    # `is`: equality, and IS for NULL and booleans; `is not` its negation.
    "when status is 'active' then 1, is 'pending' then 0, otherwise -1": [
        1,
        0,
        -1,
        -1,
        -1,
    ],
    "when status is 'active' then 1, 'pending' then 0, otherwise -1": [
        1,
        0,
        -1,
        -1,
        -1,
    ],
    "when status is not 'deleted' then 1, otherwise 0": [1, 1, 0, 0, 1],
    "when status is 'active' then 1, is not 'deleted' then 2, otherwise 0": [
        1,
        2,
        0,
        0,
        2,
    ],
    "when status is null then 'none', otherwise status": [
        "active",
        "pending",
        "deleted",
        "none",
        "shipped",
    ],
    "when status is not null then 1, otherwise 0": [1, 1, 1, 0, 1],
    "when flag is true then 't', is false then 'f', otherwise 'n'": [*"tftnf"],
    "when flag is not true then 'no', otherwise 'yes'": [
        "yes",
        "no",
        "yes",
        "no",
        "no",
    ],
    "when status is 'x' then 0, is null then 1, is not null then 2": [2, 2, 2, 1, 2],
    # `in`.
    "when status in ('active', 'pending') then 'open', in ('shipped') then 'done', "
    "otherwise 'unknown'": ["open", "open", "unknown", "unknown", "done"],
    # A comparison against the base, repeated without it; each operator.
    "when n < 4 then 'infant', < 12 then 'child', < 18 then 'teen', otherwise 'adult'": [
        "infant",
        "child",
        "teen",
        "adult",
        "adult",
    ],
    "when n >= 15 then 'hi', >= 10 then 'mid', otherwise 'lo'": [
        "lo",
        "mid",
        "hi",
        "hi",
        "lo",
    ],
    "when n > 10 then 'hi', > 3 then 'mid', otherwise 'lo'": [
        "lo",
        "mid",
        "hi",
        "hi",
        "lo",
    ],
    "when n <= 3 then 'lo', <= 10 then 'mid', otherwise 'hi'": [
        "lo",
        "mid",
        "hi",
        "hi",
        "hi",
    ],
    "when n = 10 then 'ten', != 3 then 'other', otherwise 'three'": [
        "three",
        "ten",
        "other",
        "other",
        "three",
    ],
    "when n != 3 then 'other', = 3 then 'three'": [
        "three",
        "other",
        "other",
        "other",
        None,
    ],
    "when a == 2 then 'two', otherwise 'not'": ["two", "two", "not", "not", "not"],
    "when a = b then 'same', otherwise 'diff'": [
        "same",
        "diff",
        "diff",
        "same",
        "diff",
    ],
    # A later branch that is a condition of its own, on the base or not.
    "when n < 10 then 'a', n < 20 then 'b', otherwise 'c'": [*"abbcc"],
    "when n < 10 then 'a', a = 0 then 'b', otherwise 'c'": [*"acbbc"],
    # The base is any operand, not only a column.
    "when upper(status) is 'ACTIVE' then 1, is 'PENDING' then 2, otherwise 0": [
        1,
        2,
        0,
        0,
        0,
    ],
    "when t.status is 'active' then 1, otherwise 0": [1, 0, 0, 0, 0],
    "when -a < 0 then 'pos', otherwise 'nonpos'": [
        "pos",
        "pos",
        "nonpos",
        "nonpos",
        "nonpos",
    ],
    # Anything else is read as a whole condition.
    "when a + b > 3 then 'big', otherwise 'small'": [
        "big",
        "small",
        "small",
        "small",
        "small",
    ],
    "when lower(status) = 'active' or b = 0 then 'x', otherwise 'y'": [*"xyyxy"],
    "when a between 1 and 3 then 'in', otherwise 'out'": [
        "in",
        "in",
        "out",
        "out",
        "out",
    ],
    "when status like 'a%' then 1, otherwise 0": [1, 0, 0, 0, 0],
    "when (a > 1 and b = 2) then 'x', otherwise 'y'": [*"xyyyy"],
    # A result is a whole expression.
    "when n < 10 then n + 1, otherwise n ?? 0": [4, 10, 15, 40, 0],
    "when a > 1 then b = 2, otherwise n > 20": [True, False, False, True, None],
    # Nested, with and without parentheses: the inner `otherwise` is the inner one's.
    "when a > 1 then when b = 2 then 'both', otherwise 'a only', otherwise 'neither'": [
        "both",
        "a only",
        "neither",
        "neither",
        "neither",
    ],
    "when a > 1 then (when b = 2 then 'both', otherwise 'a only'), otherwise 'neither'": [
        "both",
        "a only",
        "neither",
        "neither",
        "neither",
    ],
    "when a > 1 then 'big', otherwise (when b = 2 then 'b', otherwise 'none')": [
        "big",
        "big",
        "b",
        "none",
        "b",
    ],
    "when (when flag then a, otherwise b) > 1 then 'x', otherwise 'y'": [*"xyyyx"],
}


@pytest.mark.parametrize("expression", CASES)
def test_each_row_gets_the_value_of_its_first_true_branch(expression: str) -> None:
    assert values(expression) == CASES[expression]


def test_the_reference_s_multi_line_forms() -> None:
    assert values(
        """when status
                 is "active" then "Active User",
                 is "pending" then "Pending",
                 otherwise "Unknown"
            """
    ) == ["Active User", "Pending", "Unknown", "Unknown", "Unknown"]
    assert values(
        """when
                 n < 18 and status = "active" then "active minor",
                 n < 18 then "minor",
                 otherwise "adult"
            """
    ) == ["active minor", "minor", "minor", "adult", "adult"]
    assert values(
        """when
                 flag then "Won",
                 not flag and a > 1 then "Lost",
                 not flag and lower(status) in ("shipped", "sent") then "Pipeline",
                 otherwise "Other"
            """
    ) == ["Won", "Lost", "Won", "Other", "Pipeline"]


# In each clause ---------------------------------------------------------------


def test_in_where() -> None:
    def ids(condition: str) -> list[int]:
        return [
            i for (i,) in rows(f"from t where {condition} select id order by id", SETUP)
        ]

    assert ids("(when a > 1 and b = 2 then true, otherwise false)") == [1]
    assert ids("(when a > 1 or b = 2 then true, otherwise false)") == [1, 2, 3, 5]
    assert ids("(when flag then n > 5, otherwise n < 20)") == [2, 3]
    assert ids("(when status is 'active' then 1, is null then 1, otherwise 0) = 1") == [
        1,
        4,
    ]


def test_as_a_group_by_key() -> None:
    def groups(key: str) -> list[tuple[t.Any, ...]]:
        return rows(f"from t group by {key} as k (count(*) as c) order by k", SETUP)

    assert groups("(when a > 1 and b = 2 then 'x', otherwise 'y')") == [
        ("x", 1),
        ("y", 4),
    ]
    assert groups("when a > 1 or b = 2 then 'x', otherwise 'y'") == [("x", 4), ("y", 1)]
    assert groups("when n < 4 then 'lo', < 18 then 'mid', otherwise 'hi'") == [
        ("hi", 2),
        ("lo", 1),
        ("mid", 2),
    ]


def test_inside_an_aggregate() -> None:
    assert rows(
        "from t group by b ("
        "sum(when a > 1 and b = 2 then 1, otherwise 0) as both, "
        "sum(when a > 1 or b = 2 then 1, otherwise 0) as either, "
        "sum(when status is 'shipped' then n, otherwise 100) as shipped"
        ") order by b",
        SETUP,
    ) == [(0, 0, 0, 100), (1, 0, 1, 100), (2, 1, 3, 200)]


def test_in_order_by() -> None:
    assert rows(
        "from t select id order by (when status is 'deleted' then 0, otherwise 1), -id",
        SETUP,
    ) == [(3,), (5,), (4,), (2,), (1,)]


def test_several_in_one_select() -> None:
    assert rows(
        "from t select id, when flag then 'f' as one, "
        "when a > 1 and b = 2 then 'x', otherwise 'y' as two order by id limit 2",
        SETUP,
    ) == [(1, "f", "x"), (2, None, "y")]


# Refusals ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "says"),
    [
        ("when a > 1 then", "Expected a result after `then`"),
        ("when a > 1 then 'x', otherwise", "Expected a result after `otherwise`"),
        ("when then 1", "Expected a condition after `when`"),
        ("when a > 1 then 'x', then 'y'", "Unexpected 'then'"),
        ("when a > 1 then 'x', otherwise 'y', otherwise 'z'", "Unexpected 'otherwise'"),
        ("when a > 1 then 'x', otherwise 'y', b = 2 then 'z'", "Unexpected 'then'"),
    ],
)
def test_a_branch_with_a_part_missing_is_refused(expression: str, says: str) -> None:
    with pytest.raises(ASQLSyntaxError, match=says):
        compile_(f"from t select id, {expression} as r")


# Known gaps -------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    raises=ASQLSyntaxError,
    reason="`is`/`in` on the base followed by `and`/`or` is refused with "
    "\"Required keyword: 'this' missing for Or\": the simple-case branches of "
    "`_when` read one value and stop",
)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("when status is 'active' or b = 0 then 'x', otherwise 'y'", [*"xyyxy"]),
        ("when status in ('active') or b = 0 then 'x', otherwise 'y'", [*"xyyxy"]),
    ],
)
def test_is_or_in_followed_by_a_connective(
    expression: str, expected: list[str]
) -> None:
    assert values(expression) == expected


@pytest.mark.xfail(
    strict=True,
    reason="`then` is matched if present and never required: "
    "`when a > 1 'x'` compiles as if it were written",
)
@pytest.mark.parametrize(
    "expression",
    [
        "when a > 1 'x', otherwise 'y'",
        "when status is 'active' 1, otherwise 0",
        "when n < 10 then 'a', < 20 'b', otherwise 'c'",
    ],
)
def test_a_branch_without_then_is_refused(expression: str) -> None:
    with pytest.raises(ASQLSyntaxError):
        compile_(f"from t select id, {expression} as r")
