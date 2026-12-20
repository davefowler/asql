"""A misspelt step word, found where the parser gave up.

`from users wher age > 30` is not wrong at `wher`: a bare word after a table
is its name. The parser stops at `age`, and what it can say there (an
unexpected token) is about the wrong word. This module looks at the word the
parser stopped at, the one before it and the one the statement starts with.
Where one of them is a letter or two from a step word, the step is written
in its place and the query read again: the word is the mistake only if the
parser then reads on past it. So a name that only looks like a step is not
blamed (`count(*) numbers 5` is wrong at `5`), and the step offered is one
that can be written there.

The step words are the registry's (`parser.STEPS`): a plugin's steps are
offered like the standard library's.

Another language's word for a step (`filter` for `where`) is found the same
way, and by the same rule. It is near no step word, so the steps say which
words they are meant by (`StepDef.foreign`); such a word may be a keyword of
SQL (`filter`, `distinct`) that was read as a name, or as a step of its own.
"""

from __future__ import annotations

import difflib
import typing as t

from sqlglot.errors import ParseError
from sqlglot.tokens import TokenType

from asql.dialect import diagnostics as dx
from asql.errors import ASQLError, ASQLSyntaxError

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

# How a query starts: the one word of the pipeline that is the skeleton's
# and no step's.
_FROM = "from"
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
    following = tokens[index + 1].text.lower() if index + 1 < len(tokens) else ""
    # (`x group by`: the step after the word, spelt as it is.)
    if following and following not in words:
        # `gruop by`: both words against the steps of two.
        pair = f"{word} {following}"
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


def unknown_step(
    parser: ASQLParser, index: int, step: str, count: int = 1
) -> ASQLSyntaxError:
    """ERR-UNKNOWN-STEP for the `count` words from token `index`, which
    `step` is meant by, at the first of them that is not the step's word:
    `bye` in `order bye`."""
    tokens = parser._tokens
    words = tokens[index : index + count]
    written = " ".join(token.text for token in words)
    wrong = next(
        (
            token
            for token, word in zip(words, step.split(), strict=False)
            if token.text.lower() != word
        ),
        words[0],
    )
    return t.cast(
        ASQLSyntaxError,
        parser.coded_error(dx.UNKNOWN_STEP, token=wrong, word=written, step=step),
    )


def _written(parser: ASQLParser, index: int) -> str:
    """The token at `index` as the query has it: a quoted `filter` with its
    quotes, `sort by` (one token) with the spaces between its words."""
    token = parser._tokens[index]
    return parser.sql[token.start : token.end + 1]


# After another language's step word, what no operand of a step starts
# with: there the word is a name (`users head, orders`, `head + 1`).
_AFTER_A_NAME = frozenset(
    {
        TokenType.COMMA,
        TokenType.DOT,
        TokenType.PLUS,
        TokenType.STAR,
        TokenType.SLASH,
        TokenType.EQ,
        TokenType.NEQ,
        TokenType.LT,
        TokenType.LTE,
        TokenType.GT,
        TokenType.GTE,
        TokenType.DPIPE,
        TokenType.AND,
        TokenType.OR,
    }
)
# After a word, what says it is an operand and no step: those, the words
# between two operands, and a sort direction. (A star only before what it
# multiplies: `selct *` is every column. `not` only before one of the words:
# `wher not a` is a condition.)
_BETWEEN_OPERANDS = frozenset(
    {TokenType.IN, TokenType.LIKE, TokenType.ILIKE, TokenType.BETWEEN}
)
_AFTER_AN_OPERAND = (
    (_AFTER_A_NAME - {TokenType.STAR})
    | _BETWEEN_OPERANDS
    | {TokenType.IS, TokenType.ASC, TokenType.DESC}
)
_MULTIPLIED = frozenset(
    {TokenType.VAR, TokenType.NUMBER, TokenType.L_PAREN, TokenType.IDENTIFIER}
)


def _is_operand(parser: ASQLParser, index: int) -> bool:
    """Whether what follows the word at token `index` makes it one side of
    an operator: `orders > 5`, `extent * 2`."""
    tokens = parser._tokens
    if index + 1 >= len(tokens):
        return False
    following = tokens[index + 1].token_type
    if following == TokenType.NOT:
        return (
            index + 2 < len(tokens)
            and tokens[index + 2].token_type in _BETWEEN_OPERANDS
        )
    if following != TokenType.STAR:
        return following in _AFTER_AN_OPERAND
    return (
        index + 2 < len(tokens)
        and tokens[index + 2].token_type in _MULTIPLIED
        and not _starts_step(parser, index + 2)
    )


def _starts_step(parser: ASQLParser, index: int) -> bool:
    """Whether the token at `index` is a step's keyword."""
    token = parser._tokens[index]
    return (
        token.token_type in parser.TOKEN_STEPS
        or token.text.upper() in parser.WORD_STEPS
    )


def _foreign_step(
    parser: ASQLParser, index: int, stopped: int
) -> ASQLSyntaxError | None:
    """ERR-FOREIGN-STEP for the word at token `index`, when it is another
    language's word for a step and stands where that step can: not where
    a step, a comma or an operator follows it, which is where it is a
    name, and only where the step written there is read."""
    tokens = parser._tokens
    # (`sort\n by`: one token, reported on one line.)
    word = " ".join(_written(parser, index).split())
    # A quoted `filter` is a name. `sort by` is one token to SQL.
    first, *rest = word.lower().split() or [""]
    found = parser.REGISTRY.foreign_step_words().get(first)
    if found is None:
        return None
    step, foreign = found
    write = foreign.write or step.keyword.lower()
    count = 1
    if rest and rest != write.split()[1:]:
        return None
    if (
        not rest
        and " " in write
        and index + 1 < len(tokens)
        and _written(parser, index + 1).lower() == write.split()[-1] != first
    ):
        # `sort by name`, where the two are two tokens: the `by` is the
        # step's own too.
        count = 2
        word = f"{word} {_written(parser, index + 1)}"
    after = index + count
    if after < len(tokens) and (
        tokens[after].token_type in _AFTER_A_NAME or _starts_step(parser, after)
    ):
        return None
    read = _reads_on(parser, index, count, write, stopped, placed=True)
    if read == _NOT_READ:
        return None
    replaced = f"Write `{write}` in place of `{word}`."
    # The step's keyword in the word's place is the fix where that is a
    # query (`summarize by k (...)`), whatever the step says of the word
    # for where it is not.
    fix = replaced if read == _PARSES and not foreign.write else foreign.fix
    return t.cast(
        ASQLSyntaxError,
        parser.coded_error(
            dx.FOREIGN_STEP,
            token=tokens[index],
            word=word,
            step=write,
            fix=fix or replaced,
        ),
    )


def misspelt_from(parser: ASQLParser, index: int) -> ASQLSyntaxError | None:
    """A statement that read as a name and starts at token `index`, as the
    error of a misspelt `from`: `form users` is a column `form` called
    `users`. By the rule of the others: only where the query with `from`
    written there is one. `prom` alone stays the name it is."""
    if nearest_step(parser, index, among=[_FROM]) is None:
        return None
    if _reads_on(parser, index, 1, _FROM, index) != _PARSES:
        return None
    return unknown_step(parser, index, _FROM)


def _counts(parser: ASQLParser, index: int, step: str) -> list[int]:
    """How many words from token `index` the step `step` may be written in
    place of: `oder by` and `order bye` are two for `order by`, `gruop` in
    `gruop country` one."""
    tokens = parser._tokens
    words = step.split()
    if len(words) == 1 or index + 1 >= len(tokens):
        return [1]
    following = tokens[index + 1].text.lower()
    if following == words[1]:
        return [2]
    pair = f"{tokens[index].text.lower()} {following}"
    if difflib.SequenceMatcher(None, pair, step).ratio() >= 0.8:
        return [2, 1]
    return [1]


def _position(parser: ASQLParser, error: ParseError) -> int | None:
    """The index of the token `error` points at."""
    first: dict[str, t.Any] = error.errors[0] if error.errors else {}
    line, col = first.get("line"), first.get("col")
    for index, token in enumerate(parser._tokens):
        if token.line == line and token.col == col:
            return index
    return None


def _offset(parser: ASQLParser, sql: str, error: Exception) -> int | None:
    """Where in `sql` the error is."""
    diagnostic = getattr(error, "diagnostic", None)
    span = diagnostic.span if diagnostic is not None else None
    if span is not None:
        lines = sql.split("\n")[: span.line - 1]
        return sum(len(line) + 1 for line in lines) + span.column - 1
    if isinstance(error, ParseError):
        at = _position(parser, error)
        return None if at is None else int(parser._tokens[at].start)
    return None


# What writing the step in place of a word comes to: the step is not read;
# it is, and does not take what follows it (`stash` for `status` in
# `status = 1`, `rename` for a last `name`): the syntax is refused at the
# step or at the token after it; it is, and takes what follows; the query
# parses.
_NOT_READ, _NOT_TAKEN, _READS, _PARSES = 0, 1, 2, 3


def _reads_on(
    parser: ASQLParser,
    index: int,
    count: int,
    step: str,
    stopped: int,
    placed: bool = False,
) -> int:
    """With `step` in place of the `count` words from token `index`, whether
    the parser, which had stopped at token `stopped`, reads the step. The
    query parses, or the word is read as the step it is and the parser
    stops further on, or the step itself says what is wrong where it stands
    (`where` after a bare `group by`). In a slot for a name (`name as
    select age`) the word is not read as a step, wherever the error then
    falls.

    `placed`: the word is the step's without a doubt (another language's
    word for it), so the step read where the word stands, and refusing
    something of its own, is enough, wherever it refuses it: `summarize
    count(*)` is no `group by count(*)` either, and what to write is the
    fix's to say."""
    tokens = parser._tokens
    sql = parser.sql
    start, end = tokens[index].start, tokens[index + count - 1].end + 1
    corrected = sql[:start] + step + sql[end:]
    # The query is read from its start, so with the settings it started
    # with: a `SET` in it has changed the dialect's since.
    dialect = type(parser.dialect).standing_as(parser.dialect)
    dialect.settings.clear()
    dialect.settings.update(parser.settings_at_start)
    again = dialect.parser()
    again.offers_steps = False
    read: list[int] = []
    again.steps_read = read
    try:
        again.parse(dialect.tokenize(corrected), corrected)
    except (ParseError, ASQLError) as error:
        offset = _offset(again, corrected, error)
        # `from` starts the query and is no step of the pipeline. (Of
        # `select distinct` the step's word is the first.)
        if step != _FROM and not any(start <= at < start + len(step) for at in read):
            return _NOT_READ
        if offset is None:
            return _NOT_READ
        coded = getattr(error, "code", None) not in _UNPLACED
        moved = len(step) - (end - start)
        reached = max(tokens[stopped].start, end - 1) + moved
        if not (coded if offset == start else offset > reached or (placed and coded)):
            return _NOT_READ
        if not isinstance(error, ParseError):
            return _READS  # read whole: it is the meaning that is refused
        after = index + count
        at_next = after < len(tokens) and offset == tokens[after].start + moved
        return _NOT_TAKEN if offset == start or at_next else _READS
    # Parsed whole: the word was what was wrong. (`pivot`, `unpivot` and
    # `explode` after a table are read with the table, not as a step of
    # the pipeline, so they are in no record.)
    return _PARSES


def _misspelt(
    parser: ASQLParser, index: int, among: list[str] | None, stopped: int
) -> tuple[int, ASQLSyntaxError] | None:
    """ERR-UNKNOWN-STEP for the word at token `index`, when it is a letter
    or two from a step that is read there, with what writing the step
    comes to."""
    step = nearest_step(parser, index, among)
    if step is None:
        return None
    read = {
        count: _reads_on(parser, index, count, step, stopped)
        for count in _counts(parser, index, step)
    }
    # The words that make a query of it; else the first that are read.
    best = max(read, key=lambda count: (read[count] == _PARSES, read[count] > 0))
    if read[best] == _NOT_READ:
        return None
    return read[best], unknown_step(parser, index, step, best)


def misspelt_step(parser: ASQLParser, error: ParseError) -> ASQLSyntaxError | None:
    """`error` as the error of a misspelt step word, or of another
    language's word for a step, when it is one: the word before the one
    the parser stopped at, which was read as a name, then the word it
    stopped at, then the word the statement starts with in place of
    `from`. The first of them that is one is the error.

    Another language's word may be a name, and the word after it the
    misspelt step (`users top wher a > 1`): it is, where that word's step
    takes what follows it. Where it does not (`filter status = 1`, and
    `stash` for `status`), or an operator follows the word (`filter orders
    > 5`), the word after is the operand it looks like."""
    if getattr(error, "code", None) not in _UNPLACED:
        return None
    stopped = _position(parser, error)
    if stopped is None:
        return None
    tokens = parser._tokens
    start = stopped
    while start > 0 and tokens[start - 1].token_type != TokenType.SEMICOLON:
        start -= 1
    for index in (stopped - 1, stopped):
        # The word after `from` is the table, whatever it is called.
        if index <= start or tokens[index - 1].token_type == TokenType.FROM:
            continue
        if foreign := _foreign_step(parser, index, stopped):
            # `filter orders > 5`: before an operator, the word after is
            # an operand, however near a step word it is.
            operand = index == stopped or _is_operand(parser, stopped)
            after = None if operand else _misspelt(parser, stopped, None, stopped)
            # (`distinct` is a step of ASQL too: what follows it is none
            # of its own.)
            if after and (after[0] != _NOT_TAKEN or _starts_step(parser, index)):
                return after[1]
            return foreign
        if misspelt := _misspelt(parser, index, None, stopped):
            return misspelt[1]
    if start < stopped and (misspelt := _misspelt(parser, start, [_FROM], stopped)):
        return misspelt[1]
    return None
