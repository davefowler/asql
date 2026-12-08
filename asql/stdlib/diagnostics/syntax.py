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


def coded(error: ParseError) -> ASQLSyntaxError:
    """`error` as an error with a code: itself when it has one, otherwise
    `ERR-SYNTAX` with its message and position. Raise the result `from error`.

    A coded error raised while other text was being parsed (the body of a
    `plugin.macro`, which sqlglot's `parse_into` wraps in a plain
    `ParseError`) keeps its code. Its position was in that other text, not in
    the query, so it is dropped.
    """
    if isinstance(error, ASQLSyntaxError) and error.diagnostic is not None:
        return error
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

MISSING_EXPRESSION = plugin.diagnostic(
    "ERR-MISSING-EXPRESSION",
    title="An expression is missing",
    message="Expected {what} after `{after}`",
    fix="Write {what} after `{after}`, or remove `{after}`.",
    doc=(
        "A step or an operator that takes a value was written without one: "
        "`where` with no condition, `select` with no columns, `a ??` with "
        "nothing to fall back to, `on` followed directly by the next step. "
        "The position is where the value should have started."
    ),
)

MISSING_NAME = plugin.diagnostic(
    "ERR-MISSING-NAME",
    title="A name is missing",
    message="Expected {what} after `{after}`",
    fix="Write {what} after `{after}`.",
    doc=(
        "A place that takes a name has none, or has something that cannot be "
        "one: `total as` at the end of a step, `stash as` with no name for "
        "the CTE, `rename` with no column, a `def` whose parameter list holds "
        "something other than names."
    ),
)

MISSING_KEYWORD = plugin.diagnostic(
    "ERR-MISSING-KEYWORD",
    title="A word the step needs is missing",
    message="Expected `{keyword}` after {after}",
    fix="Write `{keyword}` after {after}.",
    doc=(
        "Several steps are written with a fixed word between their parts: "
        "`explode tags as tag`, `per user_id first by created_at`, "
        "`rename a as b`, `replace a with upper(a)`, `unpivot a, b into "
        "name, value`, `deduplicate by id order by updated_at`. The step was "
        "started and that word did not follow."
    ),
)

MISSING_NUMBER = plugin.diagnostic(
    "ERR-MISSING-NUMBER",
    title="A number is missing",
    message="Expected a number after `{after}`",
    fix="Write a number after `{after}`, for example `{after} 10`.",
    doc=(
        "`limit`, `offset` and `sample` take a literal number. They were "
        "followed by something else, or by nothing. The depth in "
        "`recurse(column, depth)` is a whole number."
    ),
)

ORDER_NOT_KEPT = plugin.diagnostic(
    "ERR-ORDER-NOT-KEPT",
    title="The rows cannot be read back in the order they were sorted in",
    message=(
        "This `{step}` reads the rows so far, in their order, and they "
        "cannot be read in the order of `{key}`: {why}"
    ),
    # What to write differs with the reason: the refusal says which.
    fix="{remedy}",
    doc=(
        "A step that cannot be merged into the query so far (a `where` or a "
        "second `limit` after a `limit`, a window step after a `select`) "
        "reads its rows as a table, and a table has no order: the ordering "
        "is given again on the query that reads it. A key the rows hold is "
        "read there by name, and a key they do not hold is carried along in "
        "a column that is not returned. That cannot be done for a left-out "
        "key when the rows are `distinct` (`select distinct status order by "
        "created_at limit 5 where ...`: another column would change which "
        "rows are equal), for a key that reads a column the select leaves "
        "out together with an alias of a window function, an aggregate or "
        "another alias, for a position (`order by 2`) under a `*` whose "
        "columns are not known when a step gives the rows other columns "
        "(name the column, or pass a `schema=`), nor after a plugin's step "
        "that reads the rows it was given in a way that loses their order "
        "(beside other rows, or `distinct` rows without the key). A plugin "
        "step that returns rows it did not read at all has no order to keep."
    ),
)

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

STEP_WORD_OR_COLUMN = plugin.diagnostic(
    "ERR-STEP-WORD-OR-COLUMN",
    title="A word reads as a function's column or as the next step",
    message=(
        "`{function} {word} as ...` reads two ways: `{function}({word})` "
        "under an alias, or the column `{function}` and then a `{word}` step"
    ),
    fix=(
        "Write `{function}({word})` to call the function on the column "
        "`{word}`, or `{function} | {word} as ...` to start the step."
    ),
    doc=(
        "A function may be written without parentheses (`max amount`), and a "
        "column may have the name of a step. A step word after such a "
        "function is its column wherever a step does not start: `max sample` "
        "is `max(sample)`, and `order by month` followed by `sample 10` is "
        "the column `month` and a step. `stash as name` is the one step that "
        "starts the way an aliased column ends, so ASQL asks which was meant."
    ),
)

MISSING_OPEN_PAREN = plugin.diagnostic(
    "ERR-MISSING-OPEN-PAREN",
    title="An opening parenthesis is missing",
    message="Expected `(` after `{after}`",
    fix="Write the arguments in parentheses: `{after}(...)`.",
    doc=(
        "`recurse` and a step made with `def` are called with their "
        "arguments in parentheses, like a function. The name was not "
        "followed by `(`."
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

UNCLOSED = plugin.diagnostic(
    "ERR-UNCLOSED",
    title="A parenthesis or bracket is not closed",
    message="Expected `{closer}` to close {opened}",
    fix="Add `{closer}` where {opened} ends.",
    doc=(
        "An aggregate block, a call or a list comprehension was opened and "
        "the parser reached something that cannot be inside it before the "
        "closing `)` or `]`. The position is the first token that does not "
        "belong; the missing closer goes before it."
    ),
)

# --- something is there that should not be --------------------------------------

UNEXPECTED_TOKEN = plugin.diagnostic(
    "ERR-UNEXPECTED-TOKEN",
    title="A token that does not belong where it is",
    message="Unexpected {found}: expected {expected}",
    fix="Remove {found}, or write {expected} before it.",
    doc=(
        "A step's expressions were read and something was left before the "
        "next step: `where x = 1 foo`, `select a b c`, `select a, , b`. ASQL "
        "does not skip what it cannot place, since that would turn a typo "
        "into a different query."
    ),
)

TRAILING_COMMA = plugin.diagnostic(
    "ERR-TRAILING-COMMA",
    title="A list ends with a comma",
    message="Trailing comma: expected another expression after the `,` before {before}",
    fix="Remove the comma, or write the expression that should follow it.",
    doc=(
        "A list of columns or expressions ends in a comma with nothing "
        "after it, as in `select a, b,` or `group by region, ( # )`. A "
        "trailing comma is usually what is left of a deleted item, or a "
        "sign that one is missing, so ASQL asks instead of ignoring it."
    ),
)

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

STEP_AFTER_LIMIT = plugin.diagnostic(
    "ERR-STEP-AFTER-LIMIT",
    title="A step after the limit of a set operation",
    message="`{clause}` comes after the limit of a set operation",
    fix=(
        "Put the set operation in parentheses and continue after it (`from "
        "(... union all ...) limit 2 {clause} ...`), or move `{clause}` "
        "before the limit if it belongs to the last query."
    ),
    doc=(
        "In `from a union all from b limit 2 where x`, SQL gives the limit to "
        "the whole union, while the `where` reads as part of the last query: "
        "the two readings disagree about which rows are filtered. ASQL does "
        "not choose one. Parentheses say which is meant."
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

AGGREGATE_IN_GROUP_BY = plugin.diagnostic(
    "ERR-AGGREGATE-IN-GROUP-BY",
    title="An aggregate inside GROUP BY",
    message="{aggregate} is an aggregate inside GROUP BY: {reading}",
    fix="{remedy}",
    doc=(
        "No database accepts an aggregate as a grouping key. After a query "
        "that starts with SELECT, `group by region ( sum(amount) as rev )` "
        "is read by SQL's rules, as a call to a function named `region`, "
        "where the aggregate block was almost certainly meant: start the "
        "query with `from`. In a query that starts with `from`, the "
        "aggregate was written among the keys, or the parenthesis after the "
        "last key was read as the arguments of a function of that name "
        "(`group by year ( sum(amount) )`): name the aggregate with `as`, "
        "which only an aggregate block allows."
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

# --- SET ------------------------------------------------------------------------

SETTING_VALUE = plugin.diagnostic(
    "ERR-SETTING-VALUE",
    title="SET gives a setting a value it does not take",
    message="{problem}",
    fix="Give the setting a value it takes; the message says which.",
    doc=(
        "A setting takes a number, `true` or `false`, or one of a few words, "
        "according to its declaration: `SET week_start = 'tuesday'` is "
        "refused because `week_start` is 'monday' or 'sunday'. "
        "`ignore_diagnostics` takes the codes of declared warnings only."
    ),
)

UNKNOWN_SETTING = plugin.diagnostic(
    "ERR-UNKNOWN-SETTING",
    title="SET names a setting ASQL does not have",
    message="Unknown setting '{setting}'",
    fix=(
        "Use the name of an ASQL setting (see the settings reference). `SET` "
        "changes how ASQL compiles the statements after it; a database "
        "session setting belongs in the session, not in the query."
    ),
    doc=(
        "`SET name = value;` before a query sets a compiler option for the "
        "statements that follow. It is not passed to the database, so a name "
        "ASQL does not declare would do nothing; it is reported instead."
    ),
)

SCHEMA_SET_INLINE = plugin.diagnostic(
    "ERR-SCHEMA-SET-INLINE",
    title="The schema set with SET",
    message="The schema cannot be set inline with `SET {setting}`",
    fix="Pass the schema to the call: `asql.transpile(query, schema=...)`.",
    doc=(
        "The schema is an object (tables, columns, relationships), not a "
        "value a `SET` statement can spell. It is given to `asql.compile()` "
        "or `asql.transpile()` as the `schema` argument."
    ),
)

SETTING_NOT_INLINE = plugin.diagnostic(
    "ERR-SETTING-NOT-INLINE",
    title="A setting only the caller can set",
    message="`{setting}` cannot be set inline with `SET {setting}`",
    fix="Pass it to the call: `asql.transpile(query, {setting}=...)`.",
    doc=(
        "Some settings are limits the program that compiles the query puts "
        "on it, such as how much its definitions may expand to. A query "
        "that could `SET` one could lift its own limit, so these are given "
        "to `asql.compile()` or `asql.transpile()` as arguments only."
    ),
)

# --- def ------------------------------------------------------------------------

DEF_KEYWORD_PARAMETER = plugin.diagnostic(
    "ERR-DEF-KEYWORD-PARAMETER",
    title="A keyword as a parameter name",
    message="def {name}: `{parameter}` is a keyword and cannot name a parameter",
    fix="Choose another name for the parameter, for example `{parameter}_value`.",
    doc=(
        "A definition's body is ASQL text in which each parameter name is "
        "replaced by its argument. A parameter called `limit`, `left` or "
        "`date` would be read in the body as that keyword, not as the "
        "parameter."
    ),
)

DEF_RESERVED_NAME = plugin.diagnostic(
    "ERR-DEF-RESERVED-NAME",
    title="A definition named after SQL syntax",
    message="def {name}: `{name}` has its own syntax in SQL and cannot be redefined",
    fix="Choose another name for the definition.",
    doc=(
        "Calls such as `trim(...)`, `cast(...)` and `extract(...)` are read "
        "with a grammar of their own (`cast(x as int)`), before any function "
        "by that name is looked up, so a definition with the name could "
        "never be called."
    ),
)

DEF_NAME_TAKEN = plugin.diagnostic(
    "ERR-DEF-NAME-TAKEN",
    title="A definition whose name is in use",
    message="def {name}: `{name}` is already {taken}",
    fix="Choose another name for the definition.",
    doc=(
        "A `def` may stand in for a plain SQL function, but not for one of "
        "ASQL's own functions or steps, for one a loaded plugin registers "
        "or defines, nor for an earlier definition: the meaning of a name "
        "does not change part-way through a file. The message says which of "
        "these has the name."
    ),
)

DEF_PARAMETERS = plugin.diagnostic(
    "ERR-DEF-PARAMETERS",
    title="A definition's parameter list is not usable",
    message="def {problem}",
    fix="Give each parameter its own name, made of letters, digits and underscores.",
    doc=(
        "The parameters of a definition are replaced by name in its body, so "
        "each needs a distinct, plain name: `def ratio(a, b) = a / b`."
    ),
)

DEF_STEP_CYCLE = plugin.diagnostic(
    "ERR-DEF-STEP-CYCLE",
    title="Step definitions that call each other in a circle",
    message="Step definitions call each other in a circle: {chain}",
    fix="Remove one of the calls in {chain}: a step's body cannot lead back to itself.",
    doc=(
        "A step made with `def` is expanded in place where it is used. Two "
        "steps that use each other would expand without end."
    ),
)

# --- staging --------------------------------------------------------------------

STEP_AFTER_BARE_GROUP = plugin.diagnostic(
    "ERR-STEP-AFTER-BARE-GROUP",
    title="A step that reads the output of a bare `group by`",
    message="`{step}` after a bare `group by` has nothing to read",
    fix="Add an aggregate block or a select before `{step}`.",
    doc=(
        "`group by region` without an aggregate block does not yet say which "
        "columns the grouped query has. A step that works on those columns "
        "has to come after something that names them."
    ),
)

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

CLOSED_STAGE_REFERENCE = plugin.diagnostic(
    "ERR-CLOSED-STAGE-REFERENCE",
    title="A name from before a stage boundary",
    message=(
        "`{written}` cannot be read here: the steps before it were closed "
        "into a stage, {why}"
    ),
    # The advice depends on what the stage outputs; see `staging._refuse`.
    fix="{advice}",
    doc=(
        "A step that reads the result of the steps before it (a `where` "
        "after a `limit`, a second `group by`) makes ASQL close those steps "
        "into a CTE. After that point the original tables are out of reach: "
        "only the columns the stage outputs can be named."
    ),
)
