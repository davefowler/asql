"""Reading the query text: what the parser reports.

A parser method raises these with `p.raise_coded(DEFINITION, **fields)`; the
error is an `ASQLSyntaxError` at the token the parser stands on. `SYNTAX` is
the code of a parse error no site gave a code of its own: `asql.compile()`
re-raises those under it (`coded`).
"""

from __future__ import annotations

import re
from dataclasses import replace

from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import Token, TokenType

from asql.core.diagnostics import span_at
from asql.core.macros import nested_too_deeply, ran_out_of_stack

# The skeleton's own (`asql/dialect/diagnostics.py`), under this module's
# name too: the steps here raise some of them, and a code of this kind is
# looked for here.
from asql.dialect.diagnostics import (
    AGGREGATE_IN_GROUP_BY as AGGREGATE_IN_GROUP_BY,
    CLOSED_STAGE_REFERENCE as CLOSED_STAGE_REFERENCE,
    DEF_KEYWORD_PARAMETER as DEF_KEYWORD_PARAMETER,
    DEF_NAME_TAKEN as DEF_NAME_TAKEN,
    DEF_PARAMETERS as DEF_PARAMETERS,
    DEF_RESERVED_NAME as DEF_RESERVED_NAME,
    DEF_STEP_CYCLE as DEF_STEP_CYCLE,
    MISSING_EXPRESSION as MISSING_EXPRESSION,
    MISSING_KEYWORD as MISSING_KEYWORD,
    MISSING_NAME as MISSING_NAME,
    MISSING_NUMBER as MISSING_NUMBER,
    MISSING_OPEN_PAREN as MISSING_OPEN_PAREN,
    NOT_A_QUERY as NOT_A_QUERY,
    NOT_IMPLEMENTED as NOT_IMPLEMENTED,
    ORDER_NOT_KEPT as ORDER_NOT_KEPT,
    SCHEMA_SET_INLINE as SCHEMA_SET_INLINE,
    SETTING_NOT_INLINE as SETTING_NOT_INLINE,
    SETTING_VALUE as SETTING_VALUE,
    STEP_AFTER_BARE_GROUP as STEP_AFTER_BARE_GROUP,
    STEP_AFTER_LIMIT as STEP_AFTER_LIMIT,
    STEP_WORD_OR_COLUMN as STEP_WORD_OR_COLUMN,
    TRAILING_COMMA as TRAILING_COMMA,
    UNCLOSED as UNCLOSED,
    UNEXPECTED_TOKEN as UNEXPECTED_TOKEN,
    UNKNOWN_SETTING as UNKNOWN_SETTING,
)
from asql.errors import ASQLError, ASQLSyntaxError, ASQLTokenError
from asql.stdlib.diagnostics import plugin

SYNTAX = plugin.diagnostic(
    "ERR-SYNTAX",
    title="The query cannot be read",
    message="{message}",
    fix=(
        "Correct the query at the position given. The usual causes are a "
        "missing comma or operator, an unclosed parenthesis or quote, and a "
        "misspelled step name."
    ),
    doc=(
        "The parser stopped at a token it could not fit into the query, and "
        "no more specific code describes the mistake. The message is the "
        "parser's own; the position is the token it stopped at, and "
        "`error.context` shows the query text around it."
    ),
)


def coded(error: ParseError) -> ASQLError:
    """`error` as an error with a code: itself when it has one, otherwise
    `ERR-SYNTAX` with its message and position. Raise the result `from error`.

    A parser of sqlglot's that ran out of stack (reading SQL: the ASQL parser
    says so itself) is `ERR-NESTED-TOO-DEEPLY`, which is not a syntax error.

    A coded error raised while other text was being parsed (the body of a
    `plugin.macro`, which sqlglot's `parse_into` wraps in a plain
    `ParseError`) keeps its code. Its position was in that other text, not in
    the query, so it is dropped.
    """
    if isinstance(error, ASQLSyntaxError) and error.diagnostic is not None:
        return error
    if ran_out_of_stack(error):
        return nested_too_deeply()
    cause = error.__cause__
    while cause is not None:
        if isinstance(cause, ASQLError) and cause.diagnostic is not None:
            return ASQLSyntaxError(
                cause.message, diagnostic=replace(cause.diagnostic, span=None)
            )
        cause = cause.__cause__
    return ASQLSyntaxError.from_parse_error(SYNTAX, error)


_MISSING_DELIMITER = re.compile(r"Missing (\S+) from \d+:(\d+)")


def coded_token_error(error: TokenError, sql: str) -> ASQLTokenError:
    """A tokenizer error as an error with a code. An unclosed quote is
    `ERR-UNCLOSED-QUOTE`, at the quote that opens it; anything else is
    `ERR-SYNTAX` with the tokenizer's message and no position (sqlglot
    records none)."""
    if isinstance(error, ASQLTokenError):
        return error
    found = _MISSING_DELIMITER.search(str(error.__cause__ or error))
    if found is None or int(found[2]) >= len(sql):
        return ASQLTokenError.from_code(SYNTAX, message=str(error), near="")
    quote, offset = found[1], int(found[2])
    start = span_at(sql, offset)
    token = Token(
        TokenType.STRING, quote, start.line, start.column, start=offset, end=offset
    )
    return ASQLTokenError.at_token(UNCLOSED_QUOTE, token, sql, quote=quote)


# --- something is missing -------------------------------------------------------

ORDER_DIRECTION_TWICE = plugin.diagnostic(
    "ERR-ORDER-DIRECTION-TWICE",
    title="An ordering column has its direction twice",
    message=(
        "`-{column} {word}` gives the direction of the ordering twice: `-` "
        "before the column and `{word}` after it"
    ),
    fix=(
        "Write `-{column}` or `{column} desc` for the largest first, "
        "`{column}` or `{column} asc` for the smallest first."
    ),
    doc=(
        "The ordering of `per ... first by`, `last by`, `rank by`, `number "
        "by`, `dense rank by` and `deduplicate ... order by` takes a "
        "direction as a `-` before the column or as `desc` / `asc` after it. "
        "With both, `-amount desc` could mean descending said twice or the "
        "reverse of descending, so it is not read as either."
    ),
)

UNCLOSED_QUOTE = plugin.diagnostic(
    "ERR-UNCLOSED-QUOTE",
    title="A quote that is never closed",
    message="The {quote} opened here has no closing {quote}",
    fix=(
        "Add the closing {quote}. Inside a string, a single quote is written "
        "twice (`'it''s'`)."
    ),
    doc=(
        "A string, or a quoted name, runs to the end of the query: its "
        "closing quote is missing, or a quote inside it ended it early and "
        "the next one opened another. The position is the quote that was "
        "left open."
    ),
)

# --- something is there that should not be --------------------------------------

EMPTY_AGGREGATE_BLOCK = plugin.diagnostic(
    "ERR-EMPTY-AGGREGATE-BLOCK",
    title="An aggregate block with nothing in it",
    message="Empty aggregate block after `{after}`",
    fix=(
        "Add an aggregate, for example `{after} ... ( # as n )`, or remove "
        "the parentheses to group without aggregating."
    ),
    doc=(
        "`group by region ( sum(amount) as revenue )` computes the "
        "aggregates in the parentheses per group. With `()` there is nothing "
        "to compute. A bare `group by region`, without parentheses, is the "
        "way to list the distinct groups."
    ),
)

HIVE_ORDERING = plugin.diagnostic(
    "ERR-HIVE-ORDERING",
    title="A Hive ordering clause",
    message="`{keyword}` is not ASQL",
    fix="Use `order by` (`order by -col` for descending).",
    doc=(
        "`sort by`, `cluster by` and `distribute by` are Hive clauses. Every "
        "other database's SQL has no place for them, so they would vanish "
        "from the compiled query; ASQL refuses them instead."
    ),
)

# --- one step's own rules -------------------------------------------------------

PER_OPERATION = plugin.diagnostic(
    "ERR-PER-OPERATION",
    title="`per` without an operation",
    message=(
        "Expected `first`, `last`, `number`, `rank` or `dense rank` after the "
        "columns of `per`, found {found}"
    ),
    fix=(
        "Say what to do within each group: `per user_id first by "
        "-created_at` keeps one row, `per user_id number by created_at` "
        "numbers them."
    ),
    doc=(
        "`per <columns>` names the groups and must be followed by what "
        "happens inside each one: `first by` / `last by` keep a single row, "
        "`number by`, `rank by` and `dense rank by` add a column."
    ),
)

COMPARISON_CHAIN = plugin.diagnostic(
    "ERR-COMPARISON-CHAIN",
    title="A comparison whose operand is a comparison",
    message="`{written}` compares the result of a comparison{reading}",
    fix="{remedy}",
    doc=(
        "`1 < x < 10` is `(1 < x) < 10` in SQL: a boolean compared with 10, "
        "which some databases refuse and others answer. `a > 1 & b > 1` is "
        "the same shape, because `&` inside an expression is the bitwise "
        "operator and binds tighter than `>`: `a > (1 & b) > 1`. Conditions "
        "are joined with `and`; a comparison that is meant as a value is "
        "written in parentheses, `(a > 1) = flag`."
    ),
)

GROUP_KEY_OR_CALL = plugin.diagnostic(
    "ERR-GROUP-KEY-OR-CALL",
    title="A name before a parenthesis that reads two ways",
    message=(
        "`{name} ({inside})` after `{after}` reads two ways: the key "
        "`{name}` and an aggregate block, or a call to a function `{name}`; "
        "neither `{name}` nor `{inner}` is a function ASQL knows"
    ),
    fix=(
        "For a key and a block, name the aggregate: `{after} {name} "
        "({inside} as total)`. For a call, name the key: `{after} "
        "{name}({inside}) as key`."
    ),
    doc=(
        "A parenthesis that ends `group by` is the aggregate block unless "
        "the word before it is a function. A function of the database's own "
        "is not known to ASQL, so `group by region (median_of(amount))` can "
        "be the key `region` with the database's aggregate `median_of`, or "
        "the database's function `region` called on `median_of(amount)`. "
        "An alias decides: inside the parentheses it makes them a block, "
        "after them a key."
    ),
)

STASH_NAME_TAKEN = plugin.diagnostic(
    "ERR-STASH-NAME-TAKEN",
    title="Two stashes of one name",
    message="`stash as {name}`: the query already has a CTE named `{name}`",
    fix="Give this stash another name, for example `stash as {name}2`.",
    doc=(
        "`stash as name` names the rows so far as a CTE. Two CTEs of one "
        "query cannot share a name: the database refuses the WITH clause, "
        "or reads one of them where the other was meant."
    ),
)

PICK_OUTSIDE_GROUP = plugin.diagnostic(
    "ERR-PICK-OUTSIDE-GROUP",
    title="arg_max / arg_min with no group and no `over`",
    message=(
        "`{call}` is outside an aggregate block and has no `over`: it is "
        "one value for a group of rows, and the query does not say which rows"
    ),
    fix=(
        "For one value a group, write it in an aggregate block: `group by "
        "<key> ({call} as <name>)`. For that value on every row, say over "
        "which rows: `{call} over (partition by <key>)`."
    ),
    doc=(
        "`arg_max(x, k)` is `x` on the row where `k` is largest, among a "
        "group of rows. In an aggregate block the group is the block's; "
        "before `over (...)` it is the window's. A bare call in a `select` "
        "was compiled as a window over every row, which returns the same "
        "value on each: neither the one row an aggregate gives nor a value "
        "per group."
    ),
)

ORDERED_PICK_KEYS = plugin.diagnostic(
    "ERR-ORDERED-PICK-KEYS",
    title="first/last in an aggregate block with several ordering keys",
    message=(
        "{function}(x order by ...) in an aggregate block takes one ordering "
        "key, and this one has {count}"
    ),
    fix=(
        "Order by a single key, or deduplicate before grouping: `per <keys> "
        "{function} by <key>`."
    ),
    doc=(
        "Inside an aggregate block `first(x order by d)` compiles to "
        "ARG_MIN(x, d) and `last` to ARG_MAX, which compare one value. "
        "Ordering by several keys needs a row-per-group step, which `per ... "
        "first by` is."
    ),
)

WHEN_BARE_VALUE = plugin.diagnostic(
    "ERR-WHEN-BARE-VALUE",
    title="A value where a `when` branch needs a test",
    message=(
        "`{found}` in a `when` branch joins the value `{value}` with `and`, "
        "`or` or `not`, which tests nothing; write {instead}"
    ),
    fix=(
        "Write {instead}. For one of several values write `in`, as in `in (2, 3) then`."
    ),
    doc=(
        "A branch of `when` is one value, compared with the left side of the "
        "first branch (`when n is 1 then 'one', 2 then 'two'`), or a "
        "condition. In a condition every side of `and`, `or` and `not` is a "
        "test: a comparison, or a column or call that is a boolean. A "
        "number or string there is not compared with anything, and `2 or 3` "
        "is true for every row, so it is refused."
    ),
)

INVALID_DATE_LITERAL = plugin.diagnostic(
    "ERR-INVALID-DATE-LITERAL",
    title="A date literal that is not a date",
    message="@{literal} is not {kind}",
    fix=(
        "Write a calendar date as @YYYY-MM-DD and a time after it as "
        "THH:MM:SS, for example @2025-01-31T09:30."
    ),
    doc=(
        "`@2025-01-10` is a date and `@2025-01-10T09:30` a timestamp. The "
        "month, day, hour, minute and second are checked when the query is "
        "read, so `@2025-02-30` is refused here and not by the database."
    ),
)

EMPTY_QUERY = plugin.diagnostic(
    "ERR-EMPTY-QUERY",
    title="There is no query",
    message="The query is empty: there is no statement in it",
    fix="Write a query, starting with `from`: `from orders limit 10`.",
    doc=(
        "The text held no statement: it was empty, or only comments. The "
        "`asql` command says the same of `SET` and `def` lines with no "
        "statement after them: they change how a statement compiles and "
        "produce no SQL of their own."
    ),
)

# --- staging --------------------------------------------------------------------

HAVING_WITHOUT_GROUP = plugin.diagnostic(
    "ERR-HAVING-WITHOUT-GROUP",
    title="A `having` with no `group by` to filter",
    message="`having` filters the groups of the `group by` it follows, and {found}",
    fix="Write `where`: it filters the rows of the step before it, grouped or not.",
    doc=(
        "`having` belongs to the `group by` (or `spine by`) before it and "
        "is applied to that query's groups. Written before the `group by`, "
        "after a step that closes the grouped query (`limit`, another "
        "`select`), or with no grouping at all, it has no groups to filter; "
        "it used to be printed as a HAVING all the same, which the database "
        "refused or applied to a `group by` written after it. `where` after "
        "a `group by` does what `having` does."
    ),
)
