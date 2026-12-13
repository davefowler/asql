"""Functions called with arguments they cannot take, and alias reuse."""

from asql.stdlib.diagnostics import plugin

BUCKET_USAGE = plugin.diagnostic(
    "ERR-BUCKET-USAGE",
    title="`bucket` called without usable boundaries",
    message=("bucket takes a value and its boundaries, and {problem}"),
    fix=(
        "Write bucket(amount, [0, 100, 1000]), optionally with one label per "
        "range, or bucket(amount, start=0, end=100, width=10)."
    ),
    doc=(
        "`bucket` compiles to a CASE with one branch per range, so the ranges "
        "have to be known when the query is compiled: a literal list of at "
        "least two boundaries, or `start`, `end` and a positive `width` to "
        "generate them from."
    ),
)

BUCKET_LABEL_COUNT = plugin.diagnostic(
    "ERR-BUCKET-LABEL-COUNT",
    title="`bucket` has a different number of labels than ranges",
    message=(
        "bucket: {boundaries} boundaries make {ranges} ranges, but {labels} "
        "labels were given"
    ),
    fix="Give {ranges} labels, one per range, or leave the labels out.",
    doc=(
        "The boundaries `[0, 60, 100]` make two ranges, 0 to 60 and 60 to 100, "
        "and each label names one of them in order. With more or fewer labels "
        "ASQL cannot tell which range a label is for."
    ),
)

NOW_ARGUMENTS = plugin.diagnostic(
    "ERR-NOW-ARGUMENTS",
    title="`now()` called with arguments",
    message="now() takes no arguments, and was given {arguments}",
    fix="Write `now()`; for a moment in the past write `7 days ago`.",
    doc=(
        "`now()` is the current timestamp. Some databases accept a precision "
        "or a time zone as an argument; ASQL has one spelling that compiles "
        "the same way for every target."
    ),
)

DATE_UNIT_COMPARED_WITH_NUMBER = plugin.diagnostic(
    "ERR-DATE-UNIT-COMPARED-WITH-NUMBER",
    title="A date truncation compared with a number",
    message=(
        "{unit}({column}) truncates to the start of the {unit} (a date), so it "
        "cannot be compared with the number {number}"
    ),
    fix=(
        "Use extract({unit} from {column}) for the {unit} number, or compare "
        "{column} against a date range."
    ),
    doc=(
        "In ASQL `month(created_at)` is the first day of the month, not the "
        "number 1 to 12, so that grouping by it keeps the year. Comparing it "
        "with a number is a type error in some databases and silently false in "
        "others."
    ),
)

ALIAS_NOT_REUSABLE = plugin.diagnostic(
    "ERR-ALIAS-NOT-REUSABLE",
    title="An alias is reused where its expression cannot be repeated",
    message="Cannot reuse the alias '{alias}' in `{expression}`: {reason}",
    fix=(
        "Move the expressions that use '{alias}' into a following stage, for "
        "example `select *, <expression> as <name>`."
    ),
    doc=(
        "ASQL lets a select refer to an alias defined earlier in the same "
        "select, and compiles the reference by repeating the aliased "
        "expression. That is not possible when repeating it changes the "
        "result, as for `random()`, or is not valid SQL, as for a window "
        "function inside another window function or an aggregate."
    ),
)

UNIT_OF_DIFFERENCE = plugin.diagnostic(
    "ERR-UNIT-OF-DIFFERENCE",
    title="`days(...)` of something that is not a difference of two dates",
    message=(
        "{name}() counts the whole {unit}s between two dates, written as "
        "their difference, and was given {arguments}"
    ),
    fix=(
        "Write `{name}(end - start)`, or the same as `datediff(end, start, "
        "{unit})` or `{name}_between(end, start)`. To truncate a date to its "
        "{unit}, the function is `{unit}(d)`."
    ),
    doc=(
        "`days(shipped_at - ordered_at)` is the whole days elapsed from "
        "`ordered_at` to `shipped_at`: the same count as `datediff(shipped_at, "
        "ordered_at, day)`, on every database. Databases disagree on what a "
        "subtraction of two dates is (a number of days, an interval, an "
        "error), so ASQL reads the two dates out of the subtraction and "
        "never asks the database for the difference itself. For that it has "
        "to see them: the argument is one subtraction, not a column that "
        "holds an interval."
    ),
)
