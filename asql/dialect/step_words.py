"""A misspelt step word, found where the parser gave up.

`from users wher age > 30` is not wrong at `wher`: a bare word after a table
is its name. The parser stops at `age`, and what it can say there (an
unexpected token) is about the wrong word. This module looks at the word the
parser stopped at and the one before it, and where one of them is a letter
or two from a step word, the error is that word's.

The step words are the registry's (`parser.STEPS`): a plugin's steps are
offered like the standard library's.
"""

from __future__ import annotations

import difflib
import typing as t

from sqlglot.errors import ParseError
from sqlglot.tokens import TokenType

from asql.dialect import diagnostics as dx
from asql.errors import ASQLSyntaxError

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

# How a query starts: the one word of the pipeline that is the skeleton's
# and no step's.
_FROM = "from"
# What a name can directly follow, making it the name of what is before it
# (`users u`, `sum(x) total`).
_NAMED = frozenset(
    {
        TokenType.VAR,
        TokenType.IDENTIFIER,
        TokenType.R_PAREN,
        TokenType.R_BRACKET,
        TokenType.NUMBER,
        TokenType.STRING,
        TokenType.STAR,
    }
)
# The codes that say no more than "this token does not fit".
_UNPLACED = frozenset({None, dx.UNEXPECTED_TOKEN.code})


def _step_words(parser: ASQLParser) -> list[str]:
    """The steps spelt in letters (`group by`, not `&`), and `from`."""
    words = {
        keyword.lower()
        for keyword in parser.STEPS
        if keyword.replace(" ", "").isalpha()
    }
    return sorted(words | {_FROM})


def nearest_step(
    parser: ASQLParser, index: int, among: t.Sequence[str] | None = None
) -> str | None:
    """The step word the plain word at token `index` is a misspelling of."""
    tokens = parser._tokens
    token = tokens[index]
    if token.token_type != TokenType.VAR:
        return None
    words = _step_words(parser) if among is None else list(among)
    word = token.text.lower()
    if word in words:
        return None
    if index + 1 < len(tokens):
        # `gruop by`: both words against the steps of two.
        pair = f"{word} {tokens[index + 1].text.lower()}"
        found = difflib.get_close_matches(
            pair, [each for each in words if " " in each], 1, 0.8
        )
        if found:
            return found[0]
    found = difflib.get_close_matches(word, words, 1, 0.7)
    if found:
        return found[0]
    # `gruop country`: the first word of a step of two.
    first = {each.split()[0]: each for each in words if " " in each}
    found = difflib.get_close_matches(word, list(first), 1, 0.7)
    return first[found[0]] if found else None


def unknown_step(parser: ASQLParser, index: int, step: str) -> ASQLSyntaxError:
    """ERR-UNKNOWN-STEP at the word at token `index`, which `step` is meant by."""
    tokens = parser._tokens
    token = tokens[index]
    written = [token.text]
    # `oder by`: the second word of the step is there, and stays.
    for offset, word in enumerate(step.split()[1:], 1):
        if index + offset < len(tokens) and tokens[index + offset].text.lower() == word:
            written.append(tokens[index + offset].text)
    return t.cast(
        ASQLSyntaxError,
        parser.coded_error(
            dx.UNKNOWN_STEP, token=token, word=" ".join(written), step=step
        ),
    )


def _stopped_at(parser: ASQLParser, error: ParseError) -> int | None:
    """The index of the token `error` points at."""
    first: dict[str, t.Any] = error.errors[0] if error.errors else {}
    line, col = first.get("line"), first.get("col")
    for index, token in enumerate(parser._tokens):
        if token.line == line and token.col == col:
            return index
    return None


def misspelt_step(parser: ASQLParser, error: ParseError) -> ASQLSyntaxError | None:
    """`error` as the error of a misspelt step word, when it is one: the
    word the parser stopped at, the word before it that was read as a name,
    or the word the statement starts with in place of `from`."""
    if getattr(error, "code", None) not in _UNPLACED:
        return None
    stopped = _stopped_at(parser, error)
    if stopped is None:
        return None
    tokens = parser._tokens
    before = stopped - 1
    if before >= 1 and tokens[before - 1].token_type in _NAMED:
        step = nearest_step(parser, before)
        if step is not None:
            return unknown_step(parser, before, step)
    step = nearest_step(parser, stopped)
    if step is not None:
        return unknown_step(parser, stopped, step)
    start = stopped
    while start > 0 and tokens[start - 1].token_type != TokenType.SEMICOLON:
        start -= 1
    if start < stopped and nearest_step(parser, start, among=[_FROM]):
        return unknown_step(parser, start, _FROM)
    return None
