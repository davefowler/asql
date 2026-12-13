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
    assert _column(error) == at


@pytest.mark.parametrize(("query", "word", "at", "step"), MISSPELT)
def test_the_offered_step_is_a_step_word_and_fixes_the_query(
    query: str, word: str, at: tuple[int, int], step: str
) -> None:
    lines = query.split("\n")
    line = lines[at[0] - 1]
    lines[at[0] - 1] = line[: at[1] - 1] + step + line[at[1] - 1 + len(word) :]
    assert asql.transpile("\n".join(lines))


def test_the_candidates_are_the_registrys_steps() -> None:
    plugin = asql.Plugin("acme")

    @plugin.step("winsorize", writes=("where",))
    def winsorize(p, query):  # type: ignore[no-untyped-def]
        return query.where(p.parse_step_expression(), copy=False)

    with pytest.raises(ASQLSyntaxError) as raised:
        asql.compile("from users winsorise age > 3", plugins=[plugin])
    assert raised.value.code == "ERR-UNKNOWN-STEP"
    assert "`winsorize`" in raised.value.diagnostic.fix
    # Without the plugin there is no such step to offer.
    assert _error("from users winsorise age > 3").code == "ERR-SYNTAX"


def test_every_word_step_is_offered_for_its_own_misspelling() -> None:
    """Each step of the registry that is spelt in letters, with one letter
    dropped: no hand list to fall behind the registry."""
    words = sorted(
        keyword.lower()
        for keyword in ASQL.Parser.STEPS
        if keyword.replace(" ", "").isalpha()
    )
    assert {"where", "group by", "order by", "select", "limit"} <= set(words)
    for step in words:
        misspelt = step[:2] + step[3:]
        error = _error(f"from users {misspelt} x")
        assert error.code == "ERR-UNKNOWN-STEP", (step, misspelt, str(error))
        assert _column(error) == (1, 12)
        # Dropping a letter can land between two steps (`ofset`/`offset`).
        assert f"`{step}`" in error.diagnostic.fix, (step, str(error))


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
