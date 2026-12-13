"""A word that names a step is also a good column name: where it is read as which."""

from __future__ import annotations

import re

import pytest
import sqlglot

from .fixtures import transpile


def _tree(sql: str) -> sqlglot.exp.Expr:
    return sqlglot.parse_one(sql, read="duckdb")


# A column named like a function, then a word step -----------------------------
@pytest.mark.parametrize(
    "step",
    [
        "extend revenue * 2 as doubled",
        "extend (revenue + 1) * 2 as doubled",
        "extend (revenue + 1) as more",
        "per (month) first by -revenue",
        "extend `revenue` as same",
        "extend sum(revenue) over () as total",
        "explode tags as tag",
        "rename revenue as total",
        "replace revenue with revenue * 2",
        "per month first by -revenue",
        "per month number by -revenue as n",
        "rank by -revenue",
        "number by -revenue",
        "dense rank by -revenue",
        "deduplicate by month order by -revenue",
        "sample 10",
        "sample 10%",
        "spine by month (sum(revenue) as r)",
    ],
)
@pytest.mark.parametrize("gap", [" ", "\n"])
def test_step_word_is_not_a_natural_function_argument(step: str, gap: str) -> None:
    """`order by month` then a step, on the same line or the next: `month` is
    the column, not `month(extend)`."""
    with_alias = transpile(
        "from orders group by month(created_at) as m (sum(amount) as revenue) "
        f"order by m{gap}{step.replace('month', 'm')}"
    )
    named_month = transpile(
        "from orders group by month(created_at) as month (sum(amount) as revenue) "
        f"order by month{gap}{step}"
    )
    assert _tree(named_month) == _tree(re.sub(r"\bm\b", "month", with_alias))


def test_recurse_after_a_column_named_like_a_function() -> None:
    query = "from employees where id = {} recurse(manager_id)"
    assert _tree(transpile(query.format("month"))) == _tree(
        re.sub(r"\bm\b", "month", transpile(query.format("m")))
    )


def _word_steps() -> list[str]:
    from asql.dialect.parser import ASQLParser

    return sorted(word.lower() for word in ASQLParser.WORD_STEPS)


# Every paren-free way to call a function on one column.
PAREN_FREE = ["max {}", "sum of {}", "month {}", "year of {}", "# {}", "## {}"]


# Where the call sits, and what follows the column.
AROUND = [
    "from t select {}",
    "from t select {}, a",
    "from t select a, {}",
    "from t select {} order by a",
    "from t select {} + 1 as v",
    "from t select {} - 1 as v",
    "from t select ({}) as v",
    "from t select {} as v",
    "from t select {} as v, a",
    "from t group by a ({} as v)",
    "from t group by a ({}, sum(b) as c)",
    "from t where {} is not null",
    "from t where {} is not null extend a as b",
    "from t order by {}",
    "from t order by {} desc limit 3",
    "from t order by {}\nextend a as b",
]


def _at_the_top(around: str) -> bool:
    """An alias follows the call, and no parenthesis is open around it."""
    return "{} as v" in around and "({} as v" not in around


def _reads_two_ways(form: str, around: str, word: str) -> bool:
    """`max stash as v` at the top of a list: the function with an alias, or
    the column `max` and then `stash as v`."""
    return word == "stash" and form in ("max {}", "month {}") and _at_the_top(around)


@pytest.mark.parametrize("word", _word_steps())
@pytest.mark.parametrize("form", PAREN_FREE)
def test_a_step_word_is_a_column_after_a_paren_free_function(
    form: str, word: str
) -> None:
    """A column may be named like a step: `max sample`, `sum of extend`,
    `month per`, `# rank` read it wherever a step does not start."""
    from asql.errors import ASQLSyntaxError

    for around in AROUND:
        query = around.format(form.format(word))
        if (form, word) == ("# {}", "stash") and _at_the_top(around):
            # A bare `#` counts the rows, here as before any other step.
            if around.endswith("as v"):
                assert _tree(transpile(query)) == _tree(
                    transpile(around.replace("{} as v", "# | stash as v"))
                )
            continue
        if _reads_two_ways(form, around, word):
            with pytest.raises(ASQLSyntaxError, match="ERR-STEP-WORD-OR-COLUMN"):
                transpile(query)
            continue
        plain = transpile(around.format(form.format("zzz")))
        assert _tree(transpile(query)) == _tree(plain.replace("zzz", word)), query


@pytest.mark.parametrize("word", _word_steps())
@pytest.mark.parametrize("form", ["month {}", "year of {}"])
@pytest.mark.parametrize(
    "around",
    [
        "from t group by {} (sum(b) as c)",
        "from t group by {} (sum(b) as c) limit 3",
        "from t group by a, {} (sum(b) as c, # as n) where c > 1",
    ],
)
def test_a_step_word_is_a_group_key_column_before_the_aggregate_block(
    around: str, form: str, word: str
) -> None:
    """`group by month extend (...)`: the parenthesis is the aggregate block,
    not the start of `extend (a + b) as c`."""
    plain = transpile(around.format(form.format("zzz")))
    assert _tree(transpile(around.format(form.format(word)))) == _tree(
        plain.replace("zzz", word)
    )


def test_a_word_that_reads_two_ways_says_how_to_write_each() -> None:
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError) as raised:
        transpile("from t select month stash as v")
    assert "month(stash)" in str(raised.value)
    assert "| stash" in str(raised.value)
    # Each of the two spellings it names compiles.
    assert _tree(transpile("from t select month(stash) as v")) == _tree(
        "SELECT DATE_TRUNC('MONTH', stash) AS v FROM t"
    )
    assert _tree(transpile("from t select month | stash as v")) == _tree(
        "WITH v AS (SELECT month FROM t) SELECT * FROM v"
    )
    # `of` takes an argument, so there is one reading.
    assert _tree(transpile("from t select sum of stash as v")) == _tree(
        "SELECT SUM(stash) AS v FROM t"
    )


def test_natural_function_still_takes_a_column_argument() -> None:
    assert transpile("from orders select sum amount as total") == (
        "SELECT SUM(amount) AS total FROM orders"
    )
