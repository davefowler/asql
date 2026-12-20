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
from tests.conftest import compile_, rows, same_sql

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


# What `and`, `or` and `not` may join ---------------------------------------------
#
# The rule: a branch is one value, compared with the base an earlier branch
# gave, or a condition. In a condition every operand of `and`, `or` and `not`
# is a test: a comparison, or a column read as a boolean (the reference's
# `not is_won and is_closed then "Lost"`). A number or a string there is
# compared with nothing (`2 or 3` is true for every row), so it is refused,
# and the refusal's fix is the condition with each of them compared.
#
# The grid below is {operands bare, compared, one of each} x {first branch,
# later branch} x {or, and, not, nested} x {number, string, column, test}.
# What a cell must give is worked out here in three-valued logic from the
# truth of each operand on each row, not by a database.

#  id  n     s     p      q      k
PROSE_FIX = "a comparison with a column on each side"

GRID_SETUP = """create table g as select * from (values
    (1, 10,   'a',  true,  false, 2),
    (2, 15,   'b',  false, true,  0),
    (3, 3,    'c',  true,  true,  5),
    (4, NULL, NULL, NULL,  false, 1),
    (5, 40,   'a',  false, NULL,  9)) v(id, n, s, p, q, k)"""

Truth = list[bool | None]
T, F, N = True, False, None


class Operand(t.NamedTuple):
    bare: str  # as written with nothing to compare it with
    compared: str  # the test it stands for
    truth: Truth  # of that test, on rows 1 to 5


# kind -> (the base a later branch implies, never-true first branch, two operands)
OPERANDS: dict[str, tuple[str, tuple[Operand, Operand]]] = {
    "number": (
        "n",
        (
            Operand("10", "n = 10", [T, F, F, N, F]),
            Operand("15", "n = 15", [F, T, F, N, F]),
        ),
    ),
    "string": (
        "s",
        (
            Operand("'a'", "s = 'a'", [T, F, F, N, T]),
            Operand("'b'", "s = 'b'", [F, T, F, N, F]),
        ),
    ),
    # A bare column is legal: it is the boolean it holds.
    "column": (
        "n",
        (
            Operand("p", "p = true", [T, F, T, N, F]),
            Operand("q", "q = true", [F, T, T, F, N]),
        ),
    ),
    "test": (
        "n",
        (
            Operand("k > 1", "k > 1", [T, F, T, F, T]),
            Operand("n < 20", "n < 20", [T, T, T, N, F]),
        ),
    ),
}
REFUSED_BARE = {"number", "string"}


def _flipped(comparison: str) -> str:
    """`n = 10` as `10 = n`; a test that is not an equality as it is."""
    return " = ".join(reversed(comparison.split(" = ")))


def _fix_query(refused: pytest.ExceptionInfo[ASQLSyntaxError]) -> str:
    """The condition the refusal says to write."""
    assert refused.value.code == "ERR-WHEN-BARE-VALUE"
    instead = refused.value.diagnostic.fields["instead"]
    assert instead in refused.value.diagnostic.fix
    assert instead.startswith("`"), instead
    return str(instead.strip("`"))


def _not(a: bool | None) -> bool | None:
    return None if a is None else not a


def _and(a: bool | None, b: bool | None) -> bool | None:
    if a is False or b is False:
        return False
    return None if a is None or b is None else True


def _or(a: bool | None, b: bool | None) -> bool | None:
    return _not(_and(_not(a), _not(b)))


# shape -> (how it is written, what it is)
SHAPES: dict[str, tuple[str, t.Callable[[bool | None, bool | None], bool | None]]] = {
    "or": ("{0} or {1}", _or),
    "and": ("{0} and {1}", _and),
    "not": ("not {0}", lambda a, b: _not(a)),
    "nested": (
        "not ({0} and {1}) and ({0} or {1})",
        lambda a, b: _and(_not(_and(a, b)), _or(a, b)),
    ),
}
WRITTEN = {
    "bare": lambda a, b: (a.bare, b.bare),
    "compared": lambda a, b: (a.compared, b.compared),
    # `when n = 10 or 15 then`: the first is a test, the second is not.
    "one of each": lambda a, b: (a.compared, b.bare),
    # `when 10 = n or 15 then`: the same with the value written first.
    "one of each, value first": lambda a, b: (_flipped(a.compared), b.bare),
}
GRID = [
    pytest.param(written, first, shape, kind, id=f"{written}-{position}-{shape}-{kind}")
    for written in WRITTEN
    for position, first in (("first", True), ("later", False))
    for shape in SHAPES
    for kind in OPERANDS
    # `not` takes one operand, so "one of each" is "compared" there.
    if not (written.startswith("one of each") and shape == "not")
]


def _grid_rows(condition: str, base: str, first: bool) -> list[t.Any]:
    lead = (
        "" if first else f"{base} is {'-1' if base == 'n' else repr('zz')} then 'z', "
    )
    query = f"from g select id, when {lead}{condition} then 'x', otherwise 'y' as r"
    return [value for (_, value) in rows(f"{query} order by id", GRID_SETUP)]


@pytest.mark.parametrize(("written", "first", "shape", "kind"), GRID)
def test_what_and_or_and_not_join_is_tested_or_refused(
    written: str, first: bool, shape: str, kind: str
) -> None:
    base, (one, two) = OPERANDS[kind]
    template, meaning = SHAPES[shape]
    condition = template.format(*WRITTEN[written](one, two))
    expected = [
        "x" if meaning(a, b) else "y" for a, b in zip(one.truth, two.truth, strict=True)
    ]
    if written == "compared" or kind not in REFUSED_BARE:
        assert _grid_rows(condition, base, first) == expected
        return

    with pytest.raises(ASQLSyntaxError) as refused:
        _grid_rows(condition, base, first)
    if first and written == "bare":
        # Nothing in `when 10 or 15 then` says what the values are of: the
        # fix is said in words, with no query that could be the wrong one.
        assert refused.value.code == "ERR-WHEN-BARE-VALUE"
        assert PROSE_FIX in refused.value.diagnostic.fix
        assert "`" not in refused.value.diagnostic.fields["instead"]
    else:
        assert _grid_rows(_fix_query(refused), base, first) == expected


@pytest.mark.parametrize(
    "condition",
    [
        "10 = 15 or 3",  # two constants compared
        "n = k or 3",  # two columns: which one is 3 a value of?
        "n + 1 = 4 or 3",  # no column alone on either side
    ],
)
def test_no_fix_is_computed_where_what_to_compare_with_is_not_known(
    condition: str,
) -> None:
    with pytest.raises(ASQLSyntaxError) as refused:
        compile_(f"from g select when {condition} then 'x' as r")
    assert refused.value.code == "ERR-WHEN-BARE-VALUE"
    assert PROSE_FIX in refused.value.diagnostic.fix
    assert "`" not in refused.value.diagnostic.fields["instead"]


def test_the_refusal_s_other_fix_one_of_several_values() -> None:
    with pytest.raises(ASQLSyntaxError) as refused:
        compile_("from g select when n is 3 then 'c', 10 or 15 then 'x' as r")
    assert "`in (2, 3) then`" in refused.value.diagnostic.fix
    assert [
        value
        for (_, value) in rows(
            "from g select id, when n is 3 then 'c', in (10, 15) then 'x', "
            "otherwise 'y' as r order by id",
            GRID_SETUP,
        )
    ] == [*"xxcyy"]


def test_null_beside_a_refused_value_is_left_as_written() -> None:
    with pytest.raises(ASQLSyntaxError) as refused:
        compile_("from g select when n is 3 then 'c', null or 10 then 'x' as r")
    assert _grid_rows(_fix_query(refused), "n", False) == [*"xyyyy"]


def test_parentheses_around_the_whole_condition_do_not_hide_it() -> None:
    with pytest.raises(ASQLSyntaxError) as refused:
        compile_("from g select when n is 3 then 'c', (10 or 15) then 'x' as r")
    assert _grid_rows(_fix_query(refused), "n", False) == [*"xxyyy"]


def test_a_test_that_is_not_a_comparison_stands_alone_after_a_base() -> None:
    assert [
        value
        for (_, value) in rows(
            "from g select id, when n < 10 then 'low', n between 10 and 20 "
            "then 'mid', s like 'a%' then 'a', otherwise 'y' as r order by id",
            GRID_SETUP,
        )
    ] == ["mid", "mid", "low", "y", "a"]


def test_one_column_alone_is_a_value_when_a_base_is_implied() -> None:
    # Alone after a base, `k` is what `n` is compared with; with no base
    # (and inside `and` / `or` / `not`) a column is a boolean.
    assert same_sql(
        compile_("from g select when n is 3 then 'c', k then 'k' as r"),
        "SELECT CASE WHEN n = 3 THEN 'c' WHEN n = k THEN 'k' END AS r FROM g",
    )
    assert same_sql(
        compile_("from g select when p then 'p', q then 'q' as r"),
        "SELECT CASE WHEN p THEN 'p' WHEN q THEN 'q' END AS r FROM g",
    )


def test_a_later_branch_naming_its_own_column_with_is_compares_it() -> None:
    assert [
        value
        for (_, value) in rows(
            "from g select id, when n < 10 then 'low', s is 'a' then 'a', "
            "< 20 then 'mid', otherwise 'high' as r order by id",
            GRID_SETUP,
        )
    ] == ["a", "mid", "low", "high", "a"]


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
