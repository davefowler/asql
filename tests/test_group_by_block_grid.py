"""`group by`: which parenthesis is the aggregate block, over a grid.

A parenthesis in the keys is a call's arguments, a parenthesized key or the
aggregate block. This is every shape of key, in every place among the keys,
with every shape of block (or none), followed by every step, by nothing and
by a token that starts no step. Each query compiles to the keys and the
aggregates that were written, or is refused at the token that is wrong.

What a key means is asked of another step: `where oracle(<key>)` reads the
same text as one expression, with no block to look for.
"""

from __future__ import annotations

import itertools

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError

KEYS = {
    "plain": "status",
    "call": "month(created_at)",
    "call of two": "substring(status, 2)",
    "a step word's call": "left(status, 2)",
    "another step word's call": "replace(status, 'x', 'y')",
    "the user's call": "myfn(status)",
    "a qualified call": "util.clean(status)",
    "parenthesized": "(a + b)",
    "a name in parentheses": "(flags)",
    "bitwise and after parentheses": "(flags) & mask",
    "bitwise and": "flags & mask",
    "parentheses last": "b * (c)",
    "parentheses first": "(a + b) * 2",
    "parentheses inside": "a * (b + c) + 1",
    "parentheses and bitwise and": "b * (c) & mask",
    "backticked": "`status`",
    "qualified": "o.status",
    "cast": "cast(a as int)",
    "cast operator": "created_at::date",
    "cast operator with a size": "a::decimal(10, 2)",
    "in a list": "a in (1, 2)",
    "compared with parentheses": "a > (b)",
    "ends in a number": "a + 1",
    "ends in a string": "a || 'x'",
    "subscript": "tags[1]",
    "case": "case when a > 1 then 'x' else 'y' end",
    "a call ASQL knows": "coalesce(a, 0)",
    "named like a step": "sample",
    # A word of the grammar before a parenthesis: the key holds it.
    "in a subquery": "a in (from u select id)",
    "in a SQL subquery": "a in (select id from u)",
    "not in a list": "a not in (1, 2)",
    "not in a subquery": "a not in (from u select id)",
    "in a list of one name": "a in (sum_total)",
    "exists": "exists (from u select id)",
    "compared with any": "a = any (from u select id)",
    "a window": "row_number() over (partition by a order by b)",
    "case with a subquery": "case when a > 1 then (from u select id limit 1) end",
    "nested calls": "coalesce(nullif(a, 1), 2)",
    "a call of a call": "upper(left(status, 2))",
    "a subquery": "(from u select id limit 1)",
    "a SQL subquery": "(select id from u limit 1)",
    "is null": "a is null",
    "is not null": "a is not null",
}
PLACES = {"alone": "{key}", "first": "{key}, region", "last": "region, {key}"}
BLOCKS = {
    "named": " (sum(amount) as total)",
    "two": " (sum(amount) as total, count(*) as n)",
    "not named": " (sum(amount))",
    "count sign": " (# as total)",
    "no space": "(sum(amount) as total)",
}
# The steps a block may be followed by, and (second) a bare `group by` too.
STEPS = {
    " where total > 5": False,
    " having total > 5": True,
    " select *": True,
    " order by -total": True,
    " limit 5": True,
    " extend total * 2 as double": False,
    " & regions on regions.id = 1": False,
    " | where total > 5": False,
}
STRAYS = [" foo", " 5", " + 1", " if total > 5", " (x)", " as y"]

GRID = list(itertools.product(KEYS, PLACES))


def _keys(key: str, place: str) -> str:
    return PLACES[place].format(key=KEYS[key])


def _meant(key: str) -> exp.Expr:
    """The expression `key` is, read where there is no block to find."""
    (sql,) = asql.transpile(f"from orders as o where oracle({key})")
    call = sqlglot.parse_one(sql, read="duckdb").find(exp.Anonymous)
    assert call is not None and call.name.lower() == "oracle"
    (argument,) = call.expressions
    return argument


def _grouped(sql: str) -> exp.Select:
    """The SELECT of `sql` that has the GROUP BY."""
    group = sqlglot.parse_one(sql, read="duckdb").find(exp.Group)
    assert group is not None, sql
    select = group.parent
    assert isinstance(select, exp.Select)
    return select


def _assert_keys(sql: str, key: str, place: str) -> exp.Select:
    """`sql` groups by the keys written, and by nothing that is an aggregate."""
    select = _grouped(sql)
    wanted = [
        _meant(part.strip()) for part in PLACES[place].format(key="\0").split(",")
    ]
    wanted = [_meant(KEYS[key]) if part.name == "\0" else part for part in wanted]
    found = select.args["group"].expressions
    assert found == wanted, sql
    assert not any(each.find(exp.AggFunc) for each in found), sql
    return select


def _refused(query: str) -> ASQLError:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    return raised.value


def _at(error: ASQLError) -> int:
    assert error.diagnostic is not None and error.diagnostic.span is not None
    assert error.diagnostic.span.line == 1
    return error.diagnostic.span.column


@pytest.mark.parametrize(("key", "place"), GRID)
def test_keys_without_a_block(key: str, place: str) -> None:
    query = f"from orders as o group by {_keys(key, place)}"
    select = _assert_keys(asql.transpile(query)[0], key, place)
    assert not select.find(exp.AggFunc)
    for step, after_bare in STEPS.items():
        if after_bare:
            _assert_keys(asql.transpile(query + step)[0], key, place)
        elif not step.startswith(" &"):
            # The step is read as the step, and refused for what it follows.
            error = _refused(query + step)
            assert error.code == "ERR-STEP-AFTER-BARE-GROUP", query + step
            assert _at(error) == len(query + step) - len(step.lstrip(" |")) + 1


@pytest.mark.parametrize("block", BLOCKS)
@pytest.mark.parametrize(("key", "place"), GRID)
def test_keys_and_a_block(key: str, place: str, block: str) -> None:
    query = f"from orders as o group by {_keys(key, place)}{BLOCKS[block]}"
    select = _assert_keys(asql.transpile(query)[0], key, place)
    aggregates = [each for each in select.expressions if each.find(exp.AggFunc)]
    assert len(aggregates) == BLOCKS[block].count(",") + 1, query
    if " as total" in BLOCKS[block]:
        assert aggregates[0].alias == "total"
    assert len(select.expressions) == len(aggregates) + PLACES[place].count(",") + 1
    for step in STEPS:
        _assert_keys(asql.transpile(query + step)[0], key, place)


@pytest.mark.parametrize("block", BLOCKS)
@pytest.mark.parametrize(("key", "place"), GRID)
def test_what_starts_no_step_after_the_block_is_the_error(
    key: str, place: str, block: str
) -> None:
    query = f"from orders as o group by {_keys(key, place)}{BLOCKS[block]}"
    for stray in STRAYS:
        error = _refused(query + stray)
        assert error.code == "ERR-UNEXPECTED-TOKEN", query + stray
        assert _at(error) == len(query) + 2, query + stray
        assert "next pipeline step after the aggregate block" in str(error)
    error = _refused(query + " wher total > 5")
    assert error.code == "ERR-UNKNOWN-STEP"
    assert _at(error) == len(query) + 2


@pytest.mark.parametrize(("key", "place"), GRID)
def test_a_comma_after_a_block_that_reads_as_nothing_else(key: str, place: str) -> None:
    """A named item is no argument of a call, so the parenthesis is the
    block, and the keys do not go on after it."""
    query = f"from orders as o group by {_keys(key, place)} (sum(amount) as total)"
    error = _refused(query + ", x")
    assert error.code == "ERR-UNEXPECTED-TOKEN"
    assert _at(error) == len(query) + 1


AGGREGATE_KEYS = [
    "count(*) filter (where x > 1)",
    "count(distinct a)",
    "lag(a) over (order by b)",
    "sum(a) over (partition by b)",
    "percentile_cont(0.5) within group (order by a)",
]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("key", AGGREGATE_KEYS)
def test_an_aggregate_with_a_parenthesis_of_its_own_is_refused_as_the_key(
    key: str, place: str
) -> None:
    """`filter (...)`, `over (...)`, `within group (...)` belong to the
    aggregate before them: none is taken for the block, with or without one
    after it."""
    keys = PLACES[place].format(key=key)
    for after in ("", " (sum(amount) as total)", " (sum(amount) as total) limit 5"):
        query = f"from orders as o group by {keys}{after}"
        error = _refused(query)
        assert error.code == "ERR-AGGREGATE-IN-GROUP-BY", query
        assert _at(error) == query.index(key) + 1, query


@pytest.mark.parametrize(
    "keys",
    [
        # What the word takes does not read, so `a in` was never a key.
        "a in (sum(x) as s)",
        "a not in (count(*) as n)",
        "region, a in (sum(x) as s)",
        "row_number() over (sum(x) as s)",
        "a = any (sum(x) as s)",
    ],
)
def test_a_word_left_without_its_operand_is_not_a_key(keys: str) -> None:
    error = _refused(f"from orders as o group by {keys}")
    assert error.code in ("ERR-SYNTAX", "ERR-AGGREGATE-IN-GROUP-BY"), keys
    assert "aggregate block" not in str(error).split("Fix:")[0]


# --- the two readings of `name (...)` -----------------------------------------


@pytest.mark.parametrize(
    ("keys", "grouped_by", "aggregates"),
    [
        # A name ASQL has no function for: a key and a block.
        ("status (sum(amount))", ["status"], 1),
        ("status (sum_amount)", ["status"], 1),
        ("status (sum amount)", ["status"], 1),
        ("status (#)", ["status"], 1),
        ("status (count_if(amount > 1))", ["status"], 1),
        ("status (first(amount order by id) as f)", ["status"], 1),
        ("x.region (sum(amount))", ["x.region"], 1),
        # A function ASQL knows, with a named item: no call has one.
        ("date (sum(amount) as total)", ["date"], 1),
        ("month (sum(amount) as total)", ["month"], 1),
        ("month (count(*) n)", ["month"], 1),
        ("left (sum(amount) as total)", ['"left"'], 1),
        # A type takes no aggregate.
        ("created_at::date (sum(amount))", ["CAST(created_at AS DATE)"], 1),
        # The block may be the only parenthesis, or follow others.
        ("month(created_at) as m (sum(amount))", ["m"], 1),
        ("region, left(status, 2) (sum(amount))", ["region", "LEFT(status, 2)"], 1),
        ("a in (1, 2) (sum(amount))", ["a IN (1, 2)"], 1),
        # Calls, with nothing after them that is a block.
        ("month(created_at)", ["DATE_TRUNC('MONTH', created_at)"], 0),
        ("myfn(status)", ["MYFN(status)"], 0),
        ("cast(a as int)", ["CAST(a AS INT)"], 0),
        ("now()", ["CURRENT_TIMESTAMP"], 0),
        ("(a + b)", ["(a + b)"], 0),
        ("(flags) & mask", ["(flags) & mask"], 0),
        ("region, (flags) & mask", ["region", "(flags) & mask"], 0),
        ("region, b * (c) & mask", ["region", "b * (c) & mask"], 0),
    ],
)
def test_a_name_and_a_parenthesis(
    keys: str, grouped_by: list[str], aggregates: int
) -> None:
    (sql,) = asql.transpile(f"from orders as o group by {keys}")
    select = _grouped(sql)
    assert [key.sql("duckdb") for key in select.args["group"].expressions] == grouped_by
    found = [each for each in select.expressions if each.find(exp.AggFunc)]
    assert len(found) == aggregates
    assert not any(key.find(exp.AggFunc) for key in select.args["group"].expressions)


@pytest.mark.parametrize(
    ("query", "code", "points_at", "says"),
    [
        # An aggregate that is a key, or in one: the error explains it.
        ("group by a, myfn(sum(x)), b", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "myfn"),
        ("group by myfn(sum(x)), b", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "myfn"),
        (
            "group by status (sum(x)), b",
            "ERR-AGGREGATE-IN-GROUP-BY",
            "sum(x)",
            "status",
        ),
        ("group by sum(x)", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by a, sum(x)", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by (sum(x))", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by (sum(x)) & mask", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by a + (sum(x))", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by a, (sum(x) as s)", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "SUM(x)"),
        ("group by a, (count(*) > 1) as y", "ERR-AGGREGATE-IN-GROUP-BY", "count", ""),
        # A function ASQL knows is called, and says which reading was taken.
        ("group by month(sum(x))", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "month"),
        (
            "group by date (sum(x))",
            "ERR-AGGREGATE-IN-GROUP-BY",
            "sum(x)",
            "`date (...)`",
        ),
        ("group by cast(sum(x) as int)", "ERR-AGGREGATE-IN-GROUP-BY", "sum(x)", "cast"),
        # A block and no keys.
        ("group by (sum(x) as s)", "ERR-MISSING-EXPRESSION", "(sum", "group by"),
        # The block's own mistakes.
        ("group by a ()", "ERR-EMPTY-AGGREGATE-BLOCK", ")", ""),
        ("group by a (sum(x) as s,)", "ERR-TRAILING-COMMA", ",)", ""),
        ("group by a (sum(x) as s", "ERR-UNCLOSED", None, ""),
        ("group by a (last(x order by b, c) as s)", "ERR-ORDERED-PICK-KEYS", "c)", ""),
        # Two blocks: the second is what is wrong.
        (
            "group by a (sum(x) as s) (sum(y) as t)",
            "ERR-UNEXPECTED-TOKEN",
            "(sum(y)",
            "",
        ),
    ],
)
def test_a_mistake_is_reported_as_what_it_is(
    query: str, code: str, points_at: str | None, says: str
) -> None:
    query = f"from orders as o {query}"
    error = _refused(query)
    assert error.code == code, str(error)
    if points_at is not None:
        assert _at(error) == query.index(points_at) + 1, str(error)
    assert says in str(error)


def test_a_later_step_s_parenthesis_is_not_the_block() -> None:
    """The keys end where the next step starts, whatever it holds."""
    for step in (
        "having sum(x) > 1 select a, coalesce(sum(y), 0) as s",
        "select a, sum(y) as s",
        "order by a limit 5",
    ):
        (sql,) = asql.transpile(f"from orders as o group by a {step}")
        assert [key.sql() for key in _grouped(sql).args["group"].expressions] == ["a"]
    (sql,) = asql.transpile(
        "from orders group by a (sum(x) as s) where s > (select max(z) as m from q)"
    )
    assert [key.sql() for key in _grouped(sql).args["group"].expressions] == ["a"]
    first, second = asql.transpile(
        "from orders group by a; from t group by b (count(*) as n)"
    )
    assert not _grouped(first).find(exp.AggFunc)
    assert _grouped(second).find(exp.Count)


# --- several levels of grouping ------------------------------------------------


@pytest.mark.parametrize(
    ("keys", "written"),
    [
        ("rollup(region, status)", "rollup"),
        ("cube(region, status)", "cube"),
        ("region, rollup(status)", "rollup"),
        ("grouping sets ((region), (status))", "grouping sets"),
        ("rollup(region, status) (sum(amount) as total)", "rollup"),
    ],
)
def test_rollup_among_the_keys_is_refused_with_its_code(
    keys: str, written: str
) -> None:
    """It compiled to `GROUP BY rollup AS (region, status)`."""
    with pytest.raises(ASQLError) as refused:
        asql.transpile(f"from orders group by {keys}")
    assert refused.value.code == "ERR-GROUPING-SETS"
    assert f"`{written} (...)`" in str(refused.value)


@pytest.mark.parametrize(
    "written", ["rollup(region, status)", "grouping sets ((region), ())"]
)
def test_the_form_the_rollup_message_offers_compiles(written: str) -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile(f"from orders group by {written}")
    word = written.split("(")[0].strip()
    assert f"group by {word} (...)`" in (refused.value.diagnostic.fix or "")
    (sql,) = asql.transpile(
        f"select region, sum(amount) as total from orders group by {written}"
    )
    group = sqlglot.parse_one(sql, read="duckdb").args["group"]
    assert group.find(exp.Rollup, exp.GroupingSets) is not None


def test_a_column_called_rollup_is_a_key() -> None:
    (sql,) = asql.transpile("from orders group by rollup (sum(amount) as total)")
    assert sql == "SELECT rollup, SUM(amount) AS total FROM orders GROUP BY rollup"


# --- each stretch of the query is read once ------------------------------------


def _seconds(query: str) -> float:
    import time

    best = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        asql.transpile(query)
        best = min(best, time.perf_counter() - start)
    return best


def _nested(depth: int) -> str:
    block = "sum(x) as s"
    for level in range(depth):
        block = f"sum((from t{level} group by a ({block}) select s)) as s"
    return f"from t group by a ({block})"


def _many(count: int, key: str, block: str = " (sum(x) as s)") -> str:
    return "from t group by " + ", ".join(key.format(n) for n in range(count)) + block


def test_a_block_in_a_block_is_not_read_again_by_each_one_around_it() -> None:
    """Deciding whether a parenthesis is the block reads what is in it. Read
    again at each level, seven levels took a second: three times the level
    before. One level more now costs what one level costs."""
    one, seven = _seconds(_nested(1)), _seconds(_nested(7))
    assert seven < 3 * 7 * one, (one, seven)


@pytest.mark.parametrize("key", ["(a{})", "upper(a{})", "a{0} + (b{0})"])
@pytest.mark.parametrize("block", [" (sum(x) as s)", ""])
def test_the_keys_before_a_parenthesis_are_not_read_again_for_each_one(
    key: str, block: str
) -> None:
    """400 keys took 16 times what 100 took. Four times the keys now take
    about four times as long."""
    hundred = _seconds(_many(100, key, block))
    four_hundred = _seconds(_many(400, key, block))
    assert four_hundred < 3 * 4 * hundred, (hundred, four_hundred)


def test_the_parentheses_of_later_steps_are_not_asked_about() -> None:
    keys = "from t group by a select " + ", ".join(
        f"upper(a{n}) as b{n}" for n in range(400)
    )
    plain = "from t select " + ", ".join(f"upper(a{n}) as b{n}" for n in range(400))
    assert _seconds(keys) < 3 * _seconds(plain)


def test_a_comment_after_a_key_stays_with_it() -> None:
    query = (
        "from events group by\n  channel,  -- how they came\n"
        "  month(signed_up) as cohort  -- when\n  (count(*) as n)"
    )
    (sql,) = asql.transpile(query)
    assert "channel /* how they came */" in sql
    (again,) = asql.transpile(query, write="asql")
    assert "how they came" in again and "when" in again
