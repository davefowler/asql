"""Another language's word for a step is named, with ASQL's.

`from users filter status = 'active'` is PRQL's or dplyr's `where`. The word
is not a misspelling of any step, so ERR-UNKNOWN-STEP has nothing to offer
for it; the steps say which words of other languages mean them
(`plugin.step(..., foreign=...)`), and such a word, written where the step
can stand, is ERR-FOREIGN-STEP at the word.
"""

from __future__ import annotations

import pytest

import asql
from asql.dialect import ASQL
from asql.errors import ASQLError, ASQLSyntaxError

CODE = "ERR-FOREIGN-STEP"


def _error(query: str, **options: object) -> ASQLSyntaxError:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query, **options)  # type: ignore[arg-type]
    assert isinstance(raised.value, ASQLSyntaxError), str(raised.value)
    return raised.value


def _at(error: ASQLError) -> tuple[int, int]:
    assert error.diagnostic is not None and error.diagnostic.span is not None
    return error.diagnostic.span.line, error.diagnostic.span.column


# query, the word written, ASQL's for it
REPLACED = [
    ("from users filter status = 'active'", "filter", "where"),
    ("from users derive age * 2 as double", "derive", "extend"),
    ("from users mutate age * 2 as double", "mutate", "extend"),
    ("from users with_columns age * 2 as double", "with_columns", "extend"),
    ("from users take 5", "take", "limit"),
    ("from users head 5", "head", "limit"),
    ("from users top 5", "top", "limit"),
    ("from users sort name", "sort", "order by"),
    ("from users arrange name", "arrange", "order by"),
    ("from users distinct country", "distinct", "select distinct"),
    # The word of two that the other language writes too.
    ("from users sort by name", "sort by", "order by"),
    # After a step, where the word is not read as a name.
    ("from users where age > 30 filter status = 'active'", "filter", "where"),
    ("from users select name, age sort -age limit 5", "sort", "order by"),
    ("from users order by -age take 5", "take", "limit"),
    ("from users\n  where age > 30\n  top 5", "top", "limit"),
    ("from (from users filter age > 30) as u", "filter", "where"),
    ("from users FILTER age > 30", "FILTER", "where"),
]


@pytest.mark.parametrize(("query", "word", "step"), REPLACED)
def test_the_word_is_named_with_the_step_and_the_fix_compiles(
    query: str, word: str, step: str
) -> None:
    error = _error(query)
    assert error.code == CODE
    assert error.diagnostic is not None
    assert error.diagnostic.fields["word"] == word
    assert error.diagnostic.fields["step"] == step
    assert f"`{word}`" in error.diagnostic.message
    assert f"`{step}`" in error.diagnostic.message
    assert f"Write `{step}` in place of `{word}`" in error.diagnostic.fix
    # The error is at the word, and the fix written there is a query.
    line, column = _at(error)
    lines = query.split("\n")
    text = lines[line - 1]
    assert text.startswith(word, column - 1), (text, column)
    lines[line - 1] = text[: column - 1] + step + text[column - 1 + len(word) :]
    assert asql.transpile("\n".join(lines))


def test_the_issues_query_names_filter_and_offers_where() -> None:
    """It named `status`, and offered `stash`."""
    error = _error("from users filter status = 'active'")
    assert str(error).split("\n")[0] == (
        "error[ERR-FOREIGN-STEP]: `filter` is another language's word for "
        "this step; ASQL's is `where`"
    )
    assert error.diagnostic.fix == "Write `where` in place of `filter`."
    assert _at(error) == (1, 12)
    assert asql.transpile("from users where status = 'active'") == [
        "SELECT * FROM users WHERE status = 'active'"
    ]


AGGREGATED = [
    ("from users aggregate count(*) as n", "aggregate"),
    ("from users summarize count(*) as n", "summarize"),
    ("from users summarise count(*) as n", "summarise"),
    ("from users group by country summarize count(*) as n", "summarize"),
    ("from users where age > 30 aggregate sum(age) as total", "aggregate"),
]


@pytest.mark.parametrize(("query", "word"), AGGREGATED)
def test_an_aggregating_word_is_told_the_block_of_group_by(
    query: str, word: str
) -> None:
    """`group by` in place of the word is not the query: the aggregates go
    in its block, after the keys, and the fix says so."""
    error = _error(query)
    assert error.code == CODE
    assert error.diagnostic.fields["word"] == word
    assert error.diagnostic.fields["step"] == "group by"
    assert _at(error) == (1, query.index(word) + 1)
    fix = error.diagnostic.fix
    assert "`group by country (count(*) as n)`" in fix
    assert "`select count(*) as n`" in fix
    assert "in place of" not in fix


def test_the_forms_the_aggregating_fix_names_compile() -> None:
    assert asql.transpile("from users group by country (count(*) as n)") == [
        "SELECT country, COUNT(*) AS n FROM users GROUP BY country"
    ]
    assert asql.transpile("from users select count(*) as n") == [
        "SELECT COUNT(*) AS n FROM users"
    ]


def test_distinct_with_columns_is_told_both_ways_to_write_it() -> None:
    """`distinct` is a step of ASQL, of whole rows: it takes no columns."""
    error = _error("from users distinct country, city")
    assert error.code == CODE
    assert _at(error) == (1, 12)
    fix = error.diagnostic.fix
    assert fix.startswith("Write `select distinct` in place of `distinct`")
    assert "`deduplicate by`" in fix
    assert asql.transpile("from users select distinct country, city") == [
        "SELECT DISTINCT country, city FROM users"
    ]
    assert asql.transpile("from users deduplicate by country order by -id")


@pytest.mark.parametrize(
    "query",
    [
        "from users distinct",
        "from users select country distinct",
        "from users distinct on (country)",
        "from users distinct limit 5",
        "from users select distinct country",
    ],
)
def test_distinct_as_asql_writes_it_is_a_query(query: str) -> None:
    assert asql.transpile(query)


@pytest.mark.parametrize(
    "query",
    [
        # Columns.
        "from t select filter, top",
        "from t select filter, top, head, sort, take, derive, mutate, arrange",
        "from t select aggregate, summarize, summarise, with_columns",
        "from t where filter = 1 and top > 2",
        "from t where take > 1 order by sort, head",
        "from t group by filter (sum(top) as take)",
        "from t extend top * 2 as head",
        "from t select a as filter, b as top",
        "from t order by -top limit 5",
        # A table, and a name for one.
        "from filter",
        "from top where a > 1",
        "from users filter",
        "from users take",
        "from users top where top.a > 1",
        "from users sort select sort.name",
        # A function of another dialect.
        "from t select count(*) filter (where a > 1) as n",
    ],
)
def test_a_name_that_is_another_languages_step_word_is_a_name(query: str) -> None:
    assert asql.transpile(query)


@pytest.mark.parametrize(
    "query",
    [
        # `where` cannot be written in an alias slot or an argument.
        "from users select name as filter age",
        "from users select upper(filter name)",
        # `limit` is no item of a list.
        "from t select a, top 5",
        "from t select top 5",
        # A quoted name is a name.
        "from users `filter` age > 30",
        "from users as filter age > 30",
    ],
)
def test_a_word_where_the_step_cannot_stand_is_not_blamed(query: str) -> None:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    assert raised.value.code != CODE


def test_a_misspelt_step_is_still_a_misspelt_step() -> None:
    assert _error("from users wher age > 30").code == "ERR-UNKNOWN-STEP"
    # Of the two, the first is named.
    first = _error("from users filter age > 30 oder by name")
    assert (first.code, _at(first)) == (CODE, (1, 12))
    second = _error("from users where age > 30 oder by name")
    assert (second.code, _at(second)) == ("ERR-UNKNOWN-STEP", (1, 27))


# --- the registry -------------------------------------------------------------


def test_every_word_of_the_table_is_a_steps_own() -> None:
    """The words are registered with the steps, and read from there."""
    words = {
        word: step.keyword.lower()
        for word, (step, _) in ASQL.Parser.REGISTRY.foreign_step_words().items()
    }
    assert words == {
        "filter": "where",
        "derive": "extend",
        "mutate": "extend",
        "with_columns": "extend",
        "take": "limit",
        "head": "limit",
        "top": "limit",
        "sort": "order by",
        "arrange": "order by",
        "aggregate": "group by",
        "summarize": "group by",
        "summarise": "group by",
        "distinct": "select",
    }


def test_a_plugins_step_says_its_own_foreign_words() -> None:
    plugin = asql.Plugin("acme")

    @plugin.step(
        "winsorize",
        writes=("where",),
        shape="<condition:condition>",
        foreign=("clip", asql.Foreign("clamp", fix="Write `winsorize`, friend.")),
    )
    def winsorize(lowering, query, operands):  # type: ignore[no-untyped-def]
        return query.where(operands.condition, copy=False)

    error = _error("from users clip age > 3", plugins=[plugin])
    assert error.code == CODE
    assert error.diagnostic.fix == "Write `winsorize` in place of `clip`."
    error = _error("from users clamp age > 3", plugins=[plugin])
    assert error.diagnostic.fix == "Write `winsorize`, friend."
    # Without the plugin the word is no step's.
    assert _error("from users clip age > 3").code == "ERR-SYNTAX"
    # A column of that name is a column.
    assert asql.transpile("from users select clip, clamp", plugins=[plugin])


def test_a_word_cannot_be_foreign_for_two_steps_or_be_a_step() -> None:
    def step(plugin: asql.Plugin, keyword: str, foreign: tuple[str, ...]) -> None:
        @plugin.step(
            keyword, writes=("where",), shape="<condition:condition>", foreign=foreign
        )
        def apply(lowering, query, operands):  # type: ignore[no-untyped-def]
            return query

    twice = asql.Plugin("acme")
    step(twice, "keep", ("filter",))
    with pytest.raises(ValueError, match="`filter`.*`where`.*`keep`"):
        asql.compile("from t", plugins=[twice])

    with pytest.raises(ValueError, match="one word"):
        step(asql.Plugin("acme"), "keep", ("only if",))
