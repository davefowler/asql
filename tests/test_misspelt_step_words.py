"""A misspelt step word is named, with the step it is nearest to.

`from users wher age > 30` reads `wher` as a name for `users`, and the parser
stops at `age`. The error is at `wher`, says it is no pipeline step, and
offers `where`; the query line is printed with the word marked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import asql
from asql.dialect import ASQL
from asql.errors import ASQLError, ASQLSyntaxError


def _error(query: str) -> ASQLSyntaxError:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query)
    assert isinstance(raised.value, ASQLSyntaxError)
    return raised.value


def _column(error: ASQLError) -> tuple[int, int]:
    assert error.diagnostic is not None and error.diagnostic.span is not None
    return error.diagnostic.span.line, error.diagnostic.span.column


def _word_start(error: ASQLError, text: str) -> int:
    """Where on its line the words ERR-UNKNOWN-STEP names start (from 0).
    The error is at the first of them that is not the step's own: `bye` in
    `order bye`, which is what the caret is under."""
    assert error.diagnostic is not None
    word, step = error.diagnostic.fields["word"], error.diagnostic.fields["step"]
    column = _column(error)[1] - 1
    wrong = 0
    for written, meant in zip(word.split(" "), step.split(" "), strict=False):
        if written.lower() != meant:
            break
        wrong += len(written) + 1
    else:
        wrong = 0  # `order` for `order by`: the step's first word, alone
    assert text.startswith(word, column - wrong), (text, word, column)
    return column - wrong


MISSPELT = [
    # query, the word, where it is, the step meant
    ("from users wher age > 30", "wher", (1, 12), "where"),
    ("from users gruop by country (count(*) as n)", "gruop by", (1, 12), "group by"),
    ("from users gruop country", "gruop", (1, 12), "group by"),
    ("from users selct name", "selct", (1, 12), "select"),
    ("from users oder by name", "oder by", (1, 12), "order by"),
    ("from users limt 5", "limt", (1, 12), "limit"),
    ("form users", "form", (1, 1), "from"),
    ("form users where age > 30", "form", (1, 1), "from"),
    # After a step, where the word is not read as a name.
    ("from users where age > 30 limt 5", "limt", (1, 27), "limit"),
    ("from users where age > 30 wher active", "wher", (1, 27), "where"),
    ("from users select name, age oder by name", "oder by", (1, 29), "order by"),
    ("from users\n  where age > 30\n  slect name", "slect", (3, 3), "select"),
    ("from users order by name limt 5", "limt", (1, 26), "limit"),
    ("from users dedupe by email order by -id", "dedupe", (1, 12), "deduplicate"),
    ("from users smaple 10", "smaple", (1, 12), "sample"),
    ("from a; from users wher age > 30", "wher", (1, 20), "where"),
    ("from (from users wher age > 30) as u", "wher", (1, 18), "where"),
    # The second word of the step is the misspelt one: both are replaced.
    ("from users order bye name", "order bye", (1, 12), "order by"),
    ("from users gruop bye country", "gruop bye", (1, 12), "group by"),
    # ... and where it is the column, the first alone.
    ("from users order b", "order", (1, 12), "order by"),
    ("from users oder b", "oder", (1, 12), "order by"),
    # After a key that ends in a keyword, which no name follows.
    ("from o group by d::date havin count(*) > 5", "havin", (1, 25), "having"),
    (
        "from o group by case when a then 1 end oder by 1",
        "oder by",
        (1, 40),
        "order by",
    ),
]


@pytest.mark.parametrize(("query", "word", "at", "step"), MISSPELT)
def test_the_word_is_named_and_the_step_offered(
    query: str, word: str, at: tuple[int, int], step: str
) -> None:
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert error.diagnostic is not None
    assert f"`{word}`" in error.diagnostic.message
    assert f"`{step}`" in error.diagnostic.fix
    line = query.split("\n")[at[0] - 1]
    assert (_column(error)[0], _word_start(error, line) + 1) == at


@pytest.mark.parametrize(("query", "word", "at", "step"), MISSPELT)
def test_the_offered_step_is_a_step_word_and_fixes_the_query(
    query: str, word: str, at: tuple[int, int], step: str
) -> None:
    lines = query.split("\n")
    line = lines[at[0] - 1]
    lines[at[0] - 1] = line[: at[1] - 1] + step + line[at[1] - 1 + len(word) :]
    assert asql.transpile("\n".join(lines))
    assert "\n".join(lines) == _corrected(query, _error(query))


def test_the_candidates_are_the_registrys_steps() -> None:
    plugin = asql.Plugin("acme")

    @plugin.step("winsorize", writes=("where",), shape="<condition:condition>")
    def winsorize(lowering, query, operands):  # type: ignore[no-untyped-def]
        return query.where(operands.condition, copy=False)

    with pytest.raises(ASQLSyntaxError) as raised:
        asql.compile("from users winsorise age > 3", plugins=[plugin])
    assert raised.value.code == "ERR-UNKNOWN-STEP"
    assert "`winsorize`" in raised.value.diagnostic.fix
    # Without the plugin there is no such step to offer.
    assert _error("from users winsorise age > 3").code == "ERR-SYNTAX"


def _examples() -> list[tuple[str, str]]:
    """Each step of the registry that is spelt in letters, with the example
    it is registered with: no hand list to fall behind the registry."""
    return sorted(
        (keyword.lower(), step.example)
        for keyword, step in ASQL.Parser.STEPS.items()
        if keyword.replace(" ", "").isalpha()
    )


def _misspellings(word: str) -> list[str]:
    """`word` with a letter dropped, doubled or swapped with the next."""
    found = []
    for at in range(1, len(word)):
        if word[at] == " ":
            continue
        found.append(word[:at] + word[at + 1 :])
        found.append(word[:at] + word[at] + word[at:])
        if at + 1 < len(word) and " " not in word[at : at + 2]:
            found.append(word[:at] + word[at + 1] + word[at] + word[at + 2 :])
    return [each for each in dict.fromkeys(found) if each != word]


def _refusal(query: str) -> ASQLError | None:
    try:
        asql.compile(query)
    except ASQLError as error:
        return error
    return None


def _corrected(query: str, error: ASQLSyntaxError) -> str:
    """`query` with the fix of ERR-UNKNOWN-STEP applied where the error is."""
    assert error.diagnostic is not None
    word, step = error.diagnostic.fields["word"], error.diagnostic.fields["step"]
    assert error.diagnostic.fix == f"Write `{step}` in place of `{word}`."
    line = _column(error)[0]
    lines = query.split("\n")
    text = lines[line - 1]
    start = _word_start(error, text)
    lines[line - 1] = text[:start] + step + text[start + len(word) :]
    return "\n".join(lines)


@pytest.mark.parametrize(("step", "example"), _examples())
def test_every_step_misspelt_in_its_example_gets_a_fix_that_compiles(
    step: str, example: str
) -> None:
    """Every step word of the registry, misspelt every way in its own
    example. Whatever is offered is written in and compiled: no offer is of
    a step that cannot be written there. Most are told from the step."""
    at = example.index(f" {step}") + 1
    assert f"{example} "[at + len(step)] in " ("
    asql.transpile(example)
    refused = offered = 0
    for wrong in _misspellings(step):
        query = example[:at] + wrong + example[at + len(step) :]
        error = _refusal(query)
        if error is None:
            continue
        refused += 1
        if error.code != "ERR-UNKNOWN-STEP":
            continue
        assert isinstance(error, ASQLSyntaxError)
        assert _word_start(error, query) == at, query
        assert asql.transpile(_corrected(query, error)), (query, str(error))
        offered += error.diagnostic.fields["step"] == step
    # A misspelt word that reads as a name (`orders lft join customers`) is
    # a query, and not refused at all.
    if step == "cross":
        # `users coss join products`: `coss` names the table, and the join
        # that is left is refused for having no `on`, which is its error.
        assert (offered, refused) == (0, len(_misspellings(step)))
        return
    assert offered >= refused * 0.6, (step, offered, refused)


def test_every_listed_fix_compiles() -> None:
    for query, _word, _at, _step in MISSPELT:
        error = _error(query)
        assert asql.transpile(_corrected(query, error)), query


def test_of_two_misspelt_steps_the_first_is_named() -> None:
    query = "from users wher age > 30 oder by name"
    first = _error(query)
    assert (first.code, _column(first)) == ("ERR-UNKNOWN-STEP", (1, 12))
    second = _error(_corrected(query, first))
    assert (second.code, _column(second)) == ("ERR-UNKNOWN-STEP", (1, 27))
    assert asql.transpile(_corrected(_corrected(query, first), second))


def test_a_step_that_cannot_follow_is_still_the_step_meant() -> None:
    """`where` after a bare `group by` is refused, and says so itself: the
    misspelt word is told for the step, whose own error comes next."""
    query = "from o group by d::date wher total > 5"
    error = _error(query)
    assert (error.code, _column(error)) == ("ERR-UNKNOWN-STEP", (1, 25))
    with pytest.raises(ASQLError) as refused:
        asql.compile(_corrected(query, error))
    assert refused.value.code == "ERR-STEP-AFTER-BARE-GROUP"


@pytest.mark.parametrize(
    ("query", "at"),
    [
        # `numbers` names the count, and `number` cannot be written there.
        ("from t select count(*) numbers 5", (1, 32)),
        ("from t select count(*) numbers, 5 6", (1, 35)),
        # `name` is a letter or two from `rename`, and is the key.
        ("from users order by name foo bar", (1, 26)),
        ("from users group by name (count(*) as offsets) 5", (1, 48)),
    ],
)
def test_a_correct_word_near_a_step_word_is_not_blamed(
    query: str, at: tuple[int, int]
) -> None:
    error = _error(query)
    assert error.code != "ERR-UNKNOWN-STEP"
    assert _column(error) == at


@pytest.mark.parametrize(
    ("query", "code", "at"),
    [
        # A name, then something that cannot follow one: no step is near.
        ("from users u age > 30", "ERR-SYNTAX", (1, 14)),
        ("from orders where x = 1 foo bar", "ERR-UNEXPECTED-TOKEN", (1, 25)),
        ("from users select a b c", "ERR-UNEXPECTED-TOKEN", (1, 23)),
        # A quoted name is a name, however it is spelt.
        ("from users `wher` age > 30", "ERR-SYNTAX", (1, 19)),
        ("from users as wher age > 30", "ERR-SYNTAX", (1, 20)),
    ],
)
def test_a_word_near_no_step_keeps_the_error_where_the_parser_stopped(
    query: str, code: str, at: tuple[int, int]
) -> None:
    error = _error(query)
    assert error.code == code
    assert _column(error) == at


@pytest.mark.parametrize(
    "query",
    [
        "from users wher",  # a name for the table, and nothing wrong after it
        "from users limt",
        "from users select name selct",
        "from users u where u.age > 30",
    ],
)
def test_a_name_that_looks_like_a_step_is_a_name_where_the_query_reads(
    query: str,
) -> None:
    assert asql.transpile(query)


# --- the excerpt --------------------------------------------------------------


def test_the_rendered_error_shows_the_line_with_the_token_marked() -> None:
    text = str(_error("from users wher age > 30"))
    assert text.split("\n")[:1] == [
        "error[ERR-UNKNOWN-STEP]: `wher` is not a pipeline step; `where` is"
    ]
    lines = text.split("\n")
    at = lines.index("  At: line 1, column 12")
    assert lines[at + 1] == "    from users wher age > 30"
    assert lines[at + 2] == "               ^^^^"
    assert "\x1b" not in text


def test_the_excerpt_is_the_line_of_the_error_only() -> None:
    text = str(_error("from users\n  where age > 30 foo bar\n  select name"))
    lines = text.split("\n")
    at = lines.index("  At: line 2, column 18")
    assert lines[at + 1] == "      where age > 30 foo bar"
    assert lines[at + 2] == "                     ^^^"


def test_any_syntax_error_has_the_excerpt() -> None:
    text = str(_error("from orders group by region ()"))
    assert "    from orders group by region ()\n" in text
    assert "\n" + " " * 33 + "^" in text


def test_the_command_line_prints_the_excerpt(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from asql.cli import main

    query = tmp_path / "q.asql"
    query.write_text("from users wher age > 30")
    assert main(["compile", str(query), "--no-config"]) == 1
    printed = capsys.readouterr().err
    assert "    from users wher age > 30\n               ^^^^" in printed
    assert "`where`" in printed


def test_a_long_line_is_cut_around_the_token() -> None:
    query = "from users select " + ", ".join(f"col_{n}" for n in range(60)) + " wher x"
    text = str(_error(query))
    lines = text.split("\n")
    excerpt = lines[
        lines.index(f"  At: line 1, column {query.index(' wher ') + 2}") + 1
    ]
    assert len(excerpt) < 140
    assert "wher" in excerpt and excerpt.lstrip().startswith("...")


@pytest.mark.parametrize("name", ["prom", "firm", "fromm", "form"])
def test_a_name_near_from_is_the_name_it_was(name: str) -> None:
    """`form users` is a misspelt `from users`. `form` alone is a column:
    `from` written in its place is no query, and neither is a column."""
    with pytest.raises(ASQLError, match="ERR-NOT-A-QUERY"):
        asql.transpile(name)
    error = _error(f"{name} users")
    assert (error.code, _column(error)) == ("ERR-UNKNOWN-STEP", (1, 1))


@pytest.mark.parametrize(
    ("query", "column", "under"),
    [
        ("from users order bye name", 18, "bye"),
        ("from users oder by name", 12, "oder"),
        ("from users gruop bye country", 12, "gruop"),
        ("from users gruop country", 12, "gruop"),
    ],
)
def test_the_caret_is_under_the_misspelt_word(
    query: str, column: int, under: str
) -> None:
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert _column(error) == (1, column)
    line = str(error).split("\n")
    marked = next(at for at, each in enumerate(line) if each.strip() == query)
    carets = line[marked + 1]
    assert carets.strip() == "^" * len(under)
    assert line[marked][carets.index("^") :].startswith(under)


def test_the_query_is_read_again_with_the_settings_it_started_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `SET` of the query has changed the dialect by the time the error is
    looked at; the second reading starts where the first did, and reports
    nothing into the first one's warnings."""
    from asql.dialect import ASQLParser

    seen: list[tuple[bool, object, int]] = []
    parse = ASQLParser.parse

    def spy(self: ASQLParser, tokens: list[object], sql: str) -> object:
        seen.append(
            (
                self.offers_steps,
                self.dialect.settings.get("auto_spine"),
                id(self.dialect.diagnostics),
            )
        )
        return parse(self, tokens, sql)  # type: ignore[arg-type]

    monkeypatch.setattr(ASQLParser, "parse", spy)
    error = _error("set auto_spine = false; from users wher age > 30")
    assert error.code == "ERR-UNKNOWN-STEP"
    (first, *again) = seen
    assert first[0] and again and not any(offers for offers, _, _ in again)
    assert first[1] is not False
    assert {setting for _, setting, _ in again} == {first[1]}
    assert first[2] not in {warnings for _, _, warnings in again}


def test_a_misspelt_step_after_an_aggregate_block_is_the_error() -> None:
    """It raised `ERR-AGGREGATE-IN-GROUP-BY` at the block, with a fix that
    said to write what was written."""
    query = "from orders group by status (sum(amount) as total) wher total > 5"
    error = _error(query)
    assert error.code == "ERR-UNKNOWN-STEP"
    assert _column(error) == (1, query.index("wher") + 1)


@pytest.mark.parametrize(
    "query",
    [
        "with x as (from orders group by sum(amount)) select * from x",
        "from (from orders group by sum(amount))",
        "from orders group by sum(amount);",
        "from users where id in (from orders group by sum(amount) select id)",
    ],
)
def test_an_aggregate_key_reads_the_same_wherever_its_query_stands(query: str) -> None:
    """A body in parentheses ends at the `)`: a placed token, as the end of
    the text is, and the body is judged as it is standing alone."""
    alone = _error("from orders group by sum(amount)")
    nested = _error(query)
    assert nested.code == alone.code == "ERR-AGGREGATE-IN-GROUP-BY"
    assert nested.diagnostic.message == alone.diagnostic.message
    assert nested.diagnostic.fix == alone.diagnostic.fix


@pytest.mark.parametrize(
    "query",
    [
        # After `as`: the alias slot. `as select age` is no better a query.
        "from users select name as selct age",
        "from users select name as gruop by age",
        "from users where id > 1 select name as wher age",
        # A function argument.
        "from users select upper(wher name)",
    ],
)
def test_a_word_in_a_name_slot_is_not_a_misspelt_step(query: str) -> None:
    """Written as the step, the word fails where it stands, in the slot it
    sits in: the re-read did not get past it, so it is not blamed."""
    assert _error(query).code != "ERR-UNKNOWN-STEP"


@pytest.mark.parametrize(
    "query",
    [
        "from users select name as wher, age",
        "from users select name, selct age",
        "from users select name as limt",
    ],
)
def test_a_name_that_looks_like_a_step_is_a_name(query: str) -> None:
    assert asql.transpile(query)
