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


def test_a_foreign_word_before_a_word_near_a_step_is_the_one_named() -> None:
    """`status` is two letters from `stash`, which says what it lacks when
    it is written there; `where` for `filter` reads the whole step."""
    query = "from orders\n  filter status = 'paid'\n  sort -shipping_cost\n  take 2"
    error = _error(query)
    assert (error.code, _at(error)) == (CODE, (2, 3))
    assert error.diagnostic.fields["word"] == "filter"
    error = _error("from users summarize status = count(*)")
    assert (error.code, error.diagnostic.fields["word"]) == (CODE, "summarize")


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
        "distinct": "distinct",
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
    # Its own fix, where the keyword in the word's place is no query.
    error = _error("from users clamp age >", plugins=[plugin])
    assert error.diagnostic.fix == "Write `winsorize`, friend."
    error = _error("from users clamp age > 3", plugins=[plugin])
    assert error.diagnostic.fix == "Write `winsorize` in place of `clamp`."
    # Without the plugin the word is no step's.
    assert _error("from users clip age > 3").code == "ERR-SYNTAX"
    # A column of that name is a column.
    assert asql.transpile("from users select clip, clamp", plugins=[plugin])


def _step(
    plugin: asql.Plugin, keyword: str, foreign: object, shape: str = "<n:number>"
) -> None:
    @plugin.step(keyword, writes=("limit",), shape=shape, foreign=foreign)  # type: ignore[arg-type]
    def apply(lowering, query, operands):  # type: ignore[no-untyped-def]
        return query.limit(operands.n, copy=False)


def test_a_plugins_word_replaces_the_standard_librarys() -> None:
    """`head` and `take` are `limit`'s, until a plugin says they are its
    step's: what is loaded later says what the word means."""
    plugin = asql.Plugin("acme")
    _step(plugin, "tail", ("head", "take"))
    error = _error("from users head 5", plugins=[plugin])
    assert error.diagnostic.fix == "Write `tail` in place of `head`."
    assert asql.transpile("from users tail 5", plugins=[plugin])
    # The standard library's other words, and its own without the plugin.
    assert _error("from users top 5", plugins=[plugin]).diagnostic.fields["step"] == (
        "limit"
    )
    assert _error("from users head 5").diagnostic.fields["step"] == "limit"


def test_a_plugins_step_takes_the_word_from_the_standard_library() -> None:
    """A step called `top` is a step: the word is no longer another
    language's for `limit`."""
    plugin = asql.Plugin("acme")
    _step(plugin, "top", ())
    assert asql.transpile("from users top 5", plugins=[plugin]) == [
        "SELECT * FROM users LIMIT 5"
    ]
    assert _error("from users top x", plugins=[plugin]).code != CODE
    assert "top" not in ASQL.with_plugins([plugin]).Parser.REGISTRY.foreign_step_words()


def test_two_plugins_cannot_claim_one_word() -> None:
    one, two = asql.Plugin("acme"), asql.Plugin("zenith")
    _step(one, "tail", ("last",))
    _step(two, "bottom", ("last",))
    with pytest.raises(ValueError, match="`last`.*'acme'.*'zenith'"):
        asql.compile("from t", plugins=[one, two])
    # Nor one plugin for two of its steps.
    both = asql.Plugin("acme")
    _step(both, "tail", ("last",))
    _step(both, "bottom", ("last",))
    with pytest.raises(ValueError, match="`last`.*`tail`.*`bottom`"):
        asql.compile("from t", plugins=[both])


def test_a_word_cannot_be_another_steps_keyword() -> None:
    plugin = asql.Plugin("acme")
    _step(plugin, "tail", ("limit",))
    with pytest.raises(ValueError, match="`limit` is a step"):
        asql.compile("from t", plugins=[plugin])
    # A plugin's own step, too.
    plugin = asql.Plugin("acme")
    _step(plugin, "tail", ("bottom",))
    _step(plugin, "bottom", ())
    with pytest.raises(ValueError, match="`bottom` is a step"):
        asql.compile("from t", plugins=[plugin])


def test_the_words_are_a_list_or_one_text_of_them() -> None:
    """As `starts_with`: a text is its words, not its letters."""
    plugin = asql.Plugin("acme")
    _step(plugin, "tail", "last bottom")
    words = ASQL.with_plugins([plugin]).Parser.REGISTRY.foreign_step_words()
    assert {"last", "bottom"} <= set(words) and "l" not in words
    with pytest.raises(ValueError, match="one word"):
        _step(asql.Plugin("acme"), "tail", (asql.Foreign("only if"),))
    with pytest.raises(ValueError, match="lower case"):
        _step(asql.Plugin("acme"), "tail", ("Last",))


# --- a name before a misspelt step ---------------------------------------------


@pytest.mark.parametrize(
    ("query", "word", "step"),
    [
        ("from users top wher a > 1", "wher", "where"),
        ("from orders sort selct id", "selct", "select"),
        ("from users select name head wher age > 3", "wher", "where"),
        ("from users take limt 5", "limt", "limit"),
        ("from o group by d top wher total > 5", "wher", "where"),
    ],
)
def test_a_name_before_a_misspelt_step_is_not_blamed(
    query: str, word: str, step: str
) -> None:
    """`top`, `sort` and `head` name the table or the column, as the query
    with the step spelt right shows: it is a query."""
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert error.diagnostic.fields == {"word": word, "step": step}
    assert _at(error) == (1, query.index(word) + 1)


@pytest.mark.parametrize(
    "query", ["from distinct", "from distinct.users select a", "from filter x y"]
)
def test_a_word_right_after_from_is_the_table(query: str) -> None:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    assert raised.value.code != CODE
    assert raised.value.code == _base_code(query)


def _base_code(query: str) -> str:
    """What the parser says of `query` when no word is looked at again."""
    from asql.dialect import ASQLParser

    offers, ASQLParser.offers_steps = ASQLParser.offers_steps, False
    try:
        asql.compile(query)
    except ASQLError as error:
        return str(error.code)
    finally:
        ASQLParser.offers_steps = offers
    raise AssertionError(query)


def test_a_word_over_two_lines_is_reported_on_one() -> None:
    error = _error("from users sort\n  by name")
    assert error.diagnostic.fields["word"] == "sort by"
    assert error.diagnostic.fix == "Write `order by` in place of `sort by`."
    assert "\n" not in error.diagnostic.message
    two = _error("from users summarize\n by a (count(*) as n)")
    assert two.diagnostic.fields["word"] == "summarize by"


@pytest.mark.parametrize(
    ("query", "word"),
    [
        ("from users summarize by a (count(*) as n)", "summarize by"),
        ("from users aggregate by a, b (count(*) as n)", "aggregate by"),
        ("from users summarise a (count(*) as n)", "summarise"),
    ],
)
def test_an_aggregating_word_before_keys_and_a_block_is_group_by(
    query: str, word: str
) -> None:
    """Where `group by` in the word's place is the query, that is the fix."""
    error = _error(query)
    assert error.code == CODE
    assert error.diagnostic.fix == f"Write `group by` in place of `{word}`."
    assert asql.transpile(query.replace(word, "group by"))


# --- what was a misspelt step is one still --------------------------------------


@pytest.mark.parametrize(
    ("query", "word", "step"),
    [
        # `distinct` is a step of ASQL, and the one after it is misspelt.
        (
            "from events select user_id distinct\n  oder by user_id\n  limt 5",
            "oder by",
            "order by",
        ),
        (
            "from users select country distinct wher country is not null "
            "oder by country",
            "wher",
            "where",
        ),
        ("from users select a distinct ordr by a,", "ordr by", "order by"),
        ("from users distinct jion orders", "jion", "join"),
        # A misspelt step before a step of two words.
        ("from users oder by group by a", "oder by", "order by"),
        ("from users gruop by order by a", "gruop by", "group by"),
        # Of two misspelt steps, the first.
        ("from users selct extnd a * 2 as d", "selct", "select"),
    ],
)
def test_what_was_a_misspelt_step_is_one_still(
    query: str, word: str, step: str
) -> None:
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert error.diagnostic.fields == {"word": word, "step": step}


@pytest.mark.parametrize(
    ("query", "word"),
    [
        # A short operand before a step of two words is no misspelt step
        # with the step's own words in it (`x group by`).
        ("from users filter x group by x (count(*) as n)", "filter"),
        ("from users filter ok order by id", "filter"),
        ("from users arrange a order by -a", "arrange"),
    ],
)
def test_a_short_operand_before_a_step_of_two_words(query: str, word: str) -> None:
    error = _error(query)
    assert (error.code, error.diagnostic.fields["word"]) == (CODE, word)
    assert _at(error) == (1, query.index(word) + 1)


@pytest.mark.parametrize(
    "query",
    [
        # Before a comma or an operator the word is a name.
        "from users head, orders",
        "from users head + 1",
        "from users top = 1",
        "from users x filter.a > 1",
        # ... and before a step.
        "from t x top select a",
        "from t x filter where a >> 1 2",
    ],
)
def test_a_word_before_what_no_operand_starts_with_is_a_name(query: str) -> None:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    assert raised.value.code == _base_code(query) != CODE


@pytest.mark.parametrize("word", ["order", "group", "from", "limit"])
def test_a_word_cannot_be_the_first_word_of_a_step(word: str) -> None:
    plugin = asql.Plugin("acme")
    _step(plugin, "tail", (word,))
    with pytest.raises(ValueError, match=f"`{word}` is a step"):
        asql.compile("from t", plugins=[plugin])


@pytest.mark.parametrize(
    ("query", "word"),
    [
        ("from users filter orders > 5", "filter"),
        ("from users filter selected = true", "filter"),
        ("from users filter grouped = 1", "filter"),
        ("from users filter wheres = 1", "filter"),
        ("from users filter havings > 1", "filter"),
        ("from users filter excerpt is null", "filter"),
        ("from users filter orders in (1, 2)", "filter"),
        ("from users filter orders not in (1, 2)", "filter"),
        # A sort direction after the word: it is what is sorted by.
        ("from users sort orders desc", "sort"),
        ("from users arrange grouped asc, name", "arrange"),
        ("from users filter orders.total > 5", "filter"),
        ("from users derive extent = 1", "derive"),
        ("from users mutate extent = 1", "mutate"),
        ("from users derive extent * 2 as d", "derive"),
        ("from users sort orders, name", "sort"),
    ],
)
def test_a_column_near_a_step_word_before_an_operator_is_an_operand(
    query: str, word: str
) -> None:
    """`orders > 5` is a condition: no step is followed by an operator."""
    error = _error(query)
    assert (error.code, error.diagnostic.fields["word"]) == (CODE, word)
    assert "in place of" in error.diagnostic.fix
    step = error.diagnostic.fields["step"]
    assert asql.transpile(query.replace(f" {word} ", f" {step} "))


@pytest.mark.parametrize(
    ("query", "word"),
    [
        ("from users top wher a > 1", "wher"),
        # `not` alone starts a condition; it stands between no operands.
        ("from users top wher not a", "wher"),
        # A star, and a sign, start what a step takes.
        ("from users top selct *", "selct"),
        ("from users top selct -a", "selct"),
        ("from users top oder by -a", "oder by"),
    ],
)
def test_a_misspelt_step_before_its_operand_is_the_misspelt_step(
    query: str, word: str
) -> None:
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert error.diagnostic.fields["word"] == word
