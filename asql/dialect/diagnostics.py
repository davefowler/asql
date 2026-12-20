"""What the skeleton itself reports: the parser of `asql/dialect/parser.py`
and `staging.py`, and the writer (`generator.py`).

Declared here because this package raises them and imports nothing of the
standard library. The standard library lists them with its own
(`asql/stdlib/diagnostics/skeleton.py`), so they are in its registry and in
the reference generated from it; the steps of the standard library that
raise one of them too read it from `asql.stdlib.diagnostics.syntax` or
`.reverse`, where every code of that kind has a name.

A parser method raises one with `p.raise_coded(DEFINITION, **fields)`; the
generator raises an `ASQLCompilationError.from_code(...)`.
"""

import typing as t

from asql.core import Plugin

# Where each code is explained, for this package's codes and the standard
# library's (`asql.stdlib.diagnostics.plugin`).
DOCS_URL = "https://analyticsql.com/reference/{level}s.html#{code}"

# The declarations of this module. Not a plugin of its own in any registry:
# `asql.stdlib.diagnostics` adds them to its plugin.
skeleton = Plugin("asql.dialect", docs_url=DOCS_URL)

# =============================================================================
# Reading the query text
# =============================================================================

MISSING_EXPRESSION = skeleton.diagnostic(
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

MISSING_NUMBER = skeleton.diagnostic(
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

MISSING_NAME = skeleton.diagnostic(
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

MISSING_KEYWORD = skeleton.diagnostic(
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

ORDER_NOT_KEPT = skeleton.diagnostic(
    "ERR-ORDER-NOT-KEPT",
    title="The rows cannot be read back in the order they were sorted in",
    message=(
        "`order by {key}` sorts rows that {reader} in that order, but past "
        "`{step}` they cannot be sorted by it: {why}"
    ),
    # Built from the query: each thing it says to write was written and
    # compiled (`asql.dialect.remedies`); the queries are in `fields["fixed"]`.
    fix="{remedy}",
    doc=(
        "An `order by` gives the rows of a pipeline an order, and the steps "
        "after it keep it (a filter, a `select`, a join, a `limit`, a "
        "window) or end it (a grouping, another `order by`, a set "
        "operation, a `distinct` of rows without the keys). A step that "
        "cannot be merged into the query so far (a `where` after a `limit` "
        "or after a `select`, a window step after a `select`) reads its rows "
        "as a table, and a table has no order: the ordering is written again "
        "on the query that reads it, by the names of the columns those rows "
        "have: a key's own name, the one a `select` gave it, or the name of "
        "the column computed as the same expression. When the rows do not "
        "have a key the order is lost, and the query is refused where the "
        "rows are read in it: the statement returns them, or a `limit`, an "
        "`offset`, a `distinct on` or a window that takes the query's order "
        "reads them. `from orders order by created_at select id where id > "
        "5` is refused: the rows the `where` reads have no `created_at`. "
        "The fix is the query with the key kept (`select id, created_at`), "
        "and it compiled before it was offered. A later `order by` sorts "
        "the rows again and a grouping ends the order, so the same query "
        "with either after it is not refused. Nothing is added to the rows "
        "to sort by. A plugin's step keeps the order when it reads the rows "
        "it was given from its FROM."
    ),
)

SELECT_MIXES_AGGREGATE = skeleton.diagnostic(
    "ERR-SELECT-MIXES-AGGREGATE",
    title="A `group by` after a `select` that already folds the rows",
    message=(
        "The `select` before this `group by` has an aggregate "
        "(`{aggregate}`), which folds the rows it reads into one, and "
        "`{column}`, which is a value of each of them"
    ),
    fix=(
        "Group by the column and put the aggregate in the block: `group "
        "by {column} ({aggregate} as ...)`. A `group by` goes before the "
        "`select` that reads its groups, not after it."
    ),
    doc=(
        "Steps run in the order they are written. A `select` with an "
        "aggregate and no `group by` before it returns one row for all the "
        "rows it reads, so a plain column beside the aggregate has no one "
        "value: `from orders select region, sum(amount) as total group by "
        "region` is SQL's clause order, where ASQL writes `from orders "
        "group by region (sum(amount) as total)`."
    ),
)

ORDER_NAMES_OUTPUT = skeleton.diagnostic(
    "ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT",
    title="An `order by` names a column that a later step defines",
    message=(
        "`order by {key}` is written before the step that defines `{key}`, "
        "and the rows it orders have no column `{key}`"
    ),
    fix=(
        "Move the `order by` after the `select` (or the step that names "
        "`{key}`): `... select ..., ... as {key} order by {key}`."
    ),
    doc=(
        "Steps run in the order they are written, so an `order by` orders "
        "the rows of the steps before it and its names are their columns. "
        "`from orders order by -total select region, amount * 2 as total` "
        "asks for an ordering by `total` before `total` exists. With a "
        "schema ASQL knows the table has no such column and says so."
    ),
)

ORDER_KEY_NEEDS_TABLE = skeleton.diagnostic(
    "ERR-ORDER-KEY-NEEDS-TABLE",
    title="An `order by` before a `select` names a column of one of several tables",
    message=(
        "`order by {key}` is written before a step that names an output "
        "`{key}`, and the query reads {tables}: which table's `{key}` it "
        "orders by cannot be told"
    ),
    fix=(
        "Write the table before the column (`order by <table>.{key}`) to "
        "order by that table's column, or move the `order by` after the "
        "`select` to order by the output named `{key}`."
    ),
    doc=(
        "An `order by` written before a `select` orders by a column of the "
        "rows read, also when the select gives that name to another column. "
        "To keep the two apart in SQL the column is written with its table. "
        "With a join and no schema that says which table has the column, or "
        "with the column in more than one table, ASQL asks for the table."
    ),
)

# Where the order of a pipeline's rows ends: the steps that make other
# rows, and the ways the rows are read as a table. The warning's page and
# the spec list these (`tests/execution/test_order_without_effect.py`).
ORDER_ENDS: t.Final = (
    "`group by`",
    "`spine`",
    "a `select` with an aggregate",
    "`sample`",
    "`pivot`",
    "`unpivot`",
    "a `distinct` of rows without the keys",
    "a set operation",
    "a query in parentheses",
    "a `stash as` that a later `from` reads",
)

ORDER_HAS_NO_EFFECT = skeleton.diagnostic(
    "WARN-ORDER-HAS-NO-EFFECT",
    title="An `order by` sorts rows that are read in no order",
    message=(
        "`order by {key}` has no effect: {ender}, and no step between the "
        "`order by` and {after} reads the rows in that order"
    ),
    fix="Write the `order by` after {after}, or take it out.",
    doc=(
        "An `order by` lasts through the steps after it until the order ends: "
        + ", ".join(ORDER_ENDS)
        + ". "
        "Those rows have no order, so the `ORDER BY` is not written in the "
        "SQL; when no `limit`, `distinct on` or window in between read the "
        "rows in it, the `order by` did nothing, and the compiler says so. "
        "`from orders order by amount group by status (# as n)` warns; "
        "`from orders order by amount limit 10 group by status (# as n)` "
        "does not, since the `limit` keeps the first ten. A second `order "
        "by` takes the place of the first without a warning: that is what "
        "writing it means."
    ),
)

ORDER_READS_INPUT_COLUMN = skeleton.diagnostic(
    "WARN-ORDER-READS-INPUT-COLUMN",
    title="An `order by` before a `select` reads the input column, not the output of that name",
    message=(
        "`order by {key}` is written before the step that names an output "
        "`{key}`: the ordering reads the input column `{key}`, not the "
        "output named `{key}`"
    ),
    fix=(
        "Move the `order by` after the `select` to order by the output "
        "named `{key}`; leave it where it is to order by the input column."
    ),
    doc=(
        "`from orders order by created_at select id, amount as created_at` "
        "has two columns called `created_at`: the one the table has and the "
        "one the select makes. Steps run in the order written, so the "
        "ordering is by the table's. Without a schema ASQL cannot check that "
        "the table has such a column, and tells you which one it took."
    ),
)

STEP_WORD_OR_COLUMN = skeleton.diagnostic(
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

MISSING_OPEN_PAREN = skeleton.diagnostic(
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

UNCLOSED = skeleton.diagnostic(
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

UNEXPECTED_TOKEN = skeleton.diagnostic(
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

UNKNOWN_STEP = skeleton.diagnostic(
    "ERR-UNKNOWN-STEP",
    title="A word where a pipeline step was expected",
    message="`{word}` is not a pipeline step; `{step}` is",
    fix="Write `{step}` in place of `{word}`.",
    doc=(
        "A query is `from` and a list of steps, each starting with its "
        "word: `where`, `select`, `group by`, `order by`, `limit`. A word "
        "that is none of them is read as a name where a name can stand "
        "(`from users wher` names the table `wher`), and the query stops "
        "making sense at the next token (`age`, in `from users wher age > "
        "30`). Where such a word is one or two letters from a step word, "
        "the error is at the word and names that step. The step words are "
        "those of the language as it is loaded, a plugin's included."
    ),
)

FOREIGN_STEP = skeleton.diagnostic(
    "ERR-FOREIGN-STEP",
    title="Another language's word for a pipeline step",
    message="`{word}` is another language's word for this step; ASQL's is `{step}`",
    # `{step}` in place of `{word}`, or what the step says of the word
    # (`Foreign.fix`) where that is not the whole of it.
    fix="{fix}",
    doc=(
        "The word is how PRQL, dplyr, pandas, polars or a SQL dialect starts "
        "the step, and ASQL has one word for each step: `where` for "
        "`filter`; `extend` for `derive`, `mutate` and `with_columns`; "
        "`limit` for `take`, `head` and `top`; `order by` for `sort` and "
        "`arrange`; `group by keys ( aggregates )` for `aggregate`, "
        "`summarize` and `summarise`; `select distinct` or `deduplicate by` "
        "for a `distinct` with columns. The words are not reserved: a table "
        "or a column called `filter` or `top` is read as that name. The "
        "error is given where the word stands in a step's place, which is "
        "where the query with ASQL's step written there reads on, and "
        "never for the table after `from`. A plugin's steps name such "
        "words of their own, and a word a plugin names is its step's."
    ),
)

TRAILING_COMMA = skeleton.diagnostic(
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

STEP_AFTER_LIMIT = skeleton.diagnostic(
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

AGGREGATE_IN_GROUP_BY = skeleton.diagnostic(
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

SETTING_VALUE = skeleton.diagnostic(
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

UNKNOWN_SETTING = skeleton.diagnostic(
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

SCHEMA_SET_INLINE = skeleton.diagnostic(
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

SETTING_NOT_INLINE = skeleton.diagnostic(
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

DEF_KEYWORD_PARAMETER = skeleton.diagnostic(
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

DEF_RESERVED_NAME = skeleton.diagnostic(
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

DEF_NAME_TAKEN = skeleton.diagnostic(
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

DEF_PARAMETERS = skeleton.diagnostic(
    "ERR-DEF-PARAMETERS",
    title="A definition's parameter list is not usable",
    message="def {problem}",
    fix="Give each parameter its own name, made of letters, digits and underscores.",
    doc=(
        "The parameters of a definition are replaced by name in its body, so "
        "each needs a distinct, plain name: `def ratio(a, b) = a / b`."
    ),
)

DEF_STEP_CYCLE = skeleton.diagnostic(
    "ERR-DEF-STEP-CYCLE",
    title="Step definitions that call each other in a circle",
    message="Step definitions call each other in a circle: {chain}",
    fix="Remove one of the calls in {chain}: a step's body cannot lead back to itself.",
    doc=(
        "A step made with `def` is expanded in place where it is used. Two "
        "steps that use each other would expand without end."
    ),
)

STEP_AFTER_BARE_GROUP = skeleton.diagnostic(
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

CLOSED_STAGE_REFERENCE = skeleton.diagnostic(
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

NOT_A_QUERY = skeleton.diagnostic(
    "ERR-NOT-A-QUERY",
    title="A statement that is an expression, not a query",
    message="`{written}` is an expression, not a query: it reads no table",
    fix=(
        "Start the statement with `from <table>`; an expression belongs in "
        "one of the steps after it."
    ),
    doc=(
        "A statement is a pipeline (`from orders ...`), a SQL statement, a "
        "`SET` or a `def`. Text that reads as a column, a call or an "
        "operator on its own (`month(created_at)`, `stash as x` with no "
        "query before it, `a + b`) would be handed to the database as it "
        "is, where it is not a statement."
    ),
)

NOT_IMPLEMENTED = skeleton.diagnostic(
    "ERR-NOT-IMPLEMENTED",
    title="A spelling the compiler does not implement",
    message="{what} is not implemented",
    fix="{instead}",
    doc=(
        "The language reference describes some features as planned: "
        "`rollup(...)` and `cube(...)` as grouping keys, `guarantee(...)` in "
        "a spine, a `pivot` that finds its own values, `SET dialect`, a "
        "`stash` read by a later statement. Each was once read as something "
        "else (a column and its aliases, an unknown function, a clause the "
        "database refuses) and emitted. They are refused until they exist, "
        "and the fix names what gives the same rows today."
    ),
)

STASH_NAME_TAKEN = skeleton.diagnostic(
    "ERR-STASH-NAME-TAKEN",
    title="A stash named as a CTE the query has",
    message="`stash as {name}`: the query already has a CTE named `{name}`",
    fix="Give this stash another name, for example `stash as {name}2`.",
    doc=(
        "`stash as name` names the rows so far as a CTE. Two CTEs of one "
        "query cannot share a name: the database refuses the WITH clause, "
        "or reads one of them where the other was meant."
    ),
)

# =============================================================================
# SQL → ASQL: what the generator has no way to write
# =============================================================================

NO_SPELLING_MESSAGE = (
    "Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}"
)

NO_ASQL_SPELLING = skeleton.diagnostic(
    "ERR-NO-ASQL-SPELLING",
    title="SQL that ASQL cannot spell",
    message=NO_SPELLING_MESSAGE,
    fix="{advice}",
    doc=(
        "Converting SQL to ASQL met a clause ASQL has no syntax for: a "
        "locking clause, `ORDER SIBLINGS BY`, `ORDER BY ... WITH FILL`, the "
        "SEARCH or CYCLE clause of a recursive CTE, a join option. Dropping "
        "it would change what the query returns, so the conversion stops. "
        "Where ASQL has another way to get the same rows the fix names it; "
        "otherwise the query stays in SQL, which ASQL also reads."
    ),
)

SQL_JOIN_USING = skeleton.diagnostic(
    "ERR-SQL-JOIN-USING",
    title="JOIN ... USING that ASQL cannot write as ON",
    message=NO_SPELLING_MESSAGE,
    fix="{advice}",
    doc=(
        "ASQL joins are written with ON. `a JOIN b USING (id)` is rewritten "
        "to `on a.id = b.id` when it is the first join of a SELECT. After "
        "another join, USING does not say which earlier table the column "
        "comes from, and under FULL JOIN the merged column is neither "
        "side's, so the rewrite would be a guess. `SELECT *` over USING "
        "returns the merged column once and over ON once per table, so "
        "that too is refused: list the columns."
    ),
)

SQL_SAFE_FUNCTION = skeleton.diagnostic(
    "ERR-SQL-SAFE-FUNCTION",
    title="A TRY_ or SAFE function",
    message=NO_SPELLING_MESSAGE,
    fix="{advice}",
    doc=(
        "`TRY_TO_NUMBER(x)` and BigQuery's `SAFE.` prefix return NULL where "
        "the plain function raises. ASQL would print the plain function, "
        "and the converted query would fail on the rows the original "
        "tolerated. `TRY_CAST` is the one such form ASQL writes."
    ),
)

STEP_PRINT_HOOK = skeleton.diagnostic(
    "ERR-STEP-PRINT-HOOK",
    title="A step's print hook that does not write the step",
    message="Cannot write the query back with the step `{step}`: {why}",
    fix="In the plugin: make the `print` hook of `{step}` return the step as text.",
    doc=(
        "A step is written back, as ASQL or from the visual JSON, by the "
        "`print` of its registration: a function of the step's operands that "
        "returns its text (a `str`, or a list of them for several lines). "
        "Here it returned no text, a line that is empty, or something that "
        "is not a `str`: the query would be written without the step, so "
        "the conversion stops."
    ),
)
