"""Builders for the ASQL functions, and the meta keys passes read from nodes.

`asql/stdlib/functions.py` registers these builders under their names; one
registration serves the call (`days_since(col)`), the spoken form
(`days since col`) and the underscore form (`days_since_col`).

Factory pattern:
- Module-level `build_*` functions take the varying part (agg class,
  direction, unit) and return a builder
- The builder takes the parsed `args` list and returns the node
- Follows SQLGlot's `build_extract_json_with_path` pattern
"""

from __future__ import annotations

# mypy: disable-error-code="no-untyped-call"
# sqlglot's exp.DateTrunc defines an unannotated __init__.
import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.helper import seq_get

from asql import date_differences, units
from asql.core.diagnostics import ARGUMENT_COUNT
from asql.errors import ASQLCompilationError

# =============================================================================
# FACTORY FUNCTIONS
# =============================================================================
# These create function builders for families of similar functions.
# Pattern: build_*(parameterized_part) -> callable(args) -> Expression
# =============================================================================


def whole_units(node: exp.DateDiff) -> exp.DateDiff:
    """Mark a difference ASQL's own syntax built: whole elapsed units."""
    return t.cast(exp.DateDiff, date_differences.mark(node, date_differences.WHOLE))


def build_date_diff(unit: str, from_col: bool = True) -> t.Callable[..., t.Any]:
    """Build a date difference function.

    Args:
        unit: The time unit ('day', 'week', 'month', 'year', etc.)
        from_col: If True, calculates time SINCE col (col to now)
                  If False, calculates time UNTIL col (now to col)
    """

    def builder(args: list[t.Any]) -> exp.DateDiff:
        col = seq_get(args, 0)
        if from_col:
            # Time since: DATEDIFF(unit, col, CURRENT_TIMESTAMP)
            return whole_units(
                exp.DateDiff(
                    this=exp.CurrentTimestamp(),
                    expression=col,
                    unit=exp.Literal.string(unit),
                )
            )
        else:
            # Time until: DATEDIFF(unit, CURRENT_TIMESTAMP, col)
            return whole_units(
                exp.DateDiff(
                    this=col,
                    expression=exp.CurrentTimestamp(),
                    unit=exp.Literal.string(unit),
                )
            )

    return builder


DATE_DIFF_UNITS = date_differences.DATE_DIFF_UNITS


def build_between(unit: units.Unit) -> t.Callable[[list[t.Any]], exp.Expr]:
    """`days_between(end, start)`: `datediff(end, start, day)`. The later
    date first, as in `datediff`, `days(end - start)` and SQL's
    MONTHS_BETWEEN."""

    def builder(args: list[t.Any]) -> exp.Expr:
        if len(args) != 2:
            raise ASQLCompilationError.from_code(
                ARGUMENT_COUNT,
                name=f"{unit.plural}_between",
                wanted="2 arguments",
                parameters="end, start",
                count=len(args),
            )
        return _difference(args[0], args[1], unit.key)

    return builder


def build_unit_of_difference(unit: units.Unit) -> t.Callable[[list[t.Any]], exp.Expr]:
    """`days(end - start)`: `datediff(end, start, day)`."""

    def builder(args: list[t.Any]) -> exp.Expr:
        from asql.stdlib.diagnostics.functions import UNIT_OF_DIFFERENCE

        difference = args[0].unnest() if len(args) == 1 else None
        if not isinstance(difference, exp.Sub):
            raise ASQLCompilationError.from_code(
                UNIT_OF_DIFFERENCE,
                node=seq_get(args, 0),
                name=unit.plural,
                unit=unit.name,
                arguments=", ".join(f"`{arg.sql(dialect='asql')}`" for arg in args)
                or "nothing",
            )
        return _difference(difference.this, difference.expression, unit.key)

    return builder


def build_extreme(
    aggregate: type[exp.Func], of_values: type[exp.Func]
) -> t.Callable[[list[t.Any]], exp.Expr]:
    """`max(x)` is the aggregate; `max(a, b)` the largest of its values."""

    def builder(args: list[t.Any]) -> exp.Expr:
        if len(args) > 1:
            largest = of_values(this=args[0], expressions=args[1:], ignore_nulls=True)
            # Named for what was written: `max_a_b`, not `greatest_a_b`.
            largest.meta[ALIAS_FUNC_META] = aggregate.sql_names()[0].lower()
            return largest
        return aggregate(this=seq_get(args, 0))

    return builder


def is_extreme(node: exp.Expr) -> bool:
    """Whether a GREATEST or LEAST was written `max(a, b)` or `min(a, b)`,
    which ignore NULL; one written as GREATEST is the database's."""
    return node.meta.get(ALIAS_FUNC_META) in ("max", "min")


def mark_read_extremes(tree: exp.Expr, read: t.Any) -> exp.Expr:
    """On SQL read from `read`: a GREATEST is that database's own, and is
    printed as one. One the database spells apart as ignoring NULL
    (Snowflake's GREATEST_IGNORE_NULLS) is `max(a, b)`."""
    if not Dialect.get_or_raise(read).LEAST_GREATEST_IGNORES_NULLS:
        for node in tree.find_all(exp.Greatest, exp.Least):
            if node.args.get("ignore_nulls"):
                node.meta[ALIAS_FUNC_META] = (
                    "max" if isinstance(node, exp.Greatest) else "min"
                )
    return tree


def is_matches(node: exp.Expr) -> bool:
    """Whether a RegexpLike was written `text matches pattern`: the operator
    says outright that the match is not of the whole text, which a
    REGEXP_LIKE leaves to the database."""
    return node.args.get("full_match") is False


def _unit_argument(arg: t.Any, last: bool = False) -> tuple[str | None, int]:
    """The unit an argument names (or None), and how surely it is a unit.

    A string names a unit in any spelling sqlglot knows (`'days'`, `'dd'`),
    and is nothing else (3). A bare word may also be a column: it names a unit
    by its full name or plural (`day`, `months`; 2), and by an abbreviation
    (`d`, `hh`; 1) only as the last argument, where ASQL puts the unit.
    """
    if isinstance(arg, exp.Literal):
        unit = date_differences.date_diff_unit(arg.name) if arg.is_string else None
        return unit, 3
    bare = isinstance(arg, exp.Var) or (
        isinstance(arg, exp.Column)
        and not arg.table
        and not (isinstance(arg.this, exp.Identifier) and arg.this.quoted)
    )
    if not bare:
        return None, 0
    unit = date_differences.date_diff_unit(arg.name, abbreviations=False)
    if unit is None and last:
        return date_differences.date_diff_unit(arg.name), 1
    return unit, 2


def _difference(end: t.Any, start: t.Any, unit: str) -> exp.DateDiff:
    """Whole units in a unit ASQL defines; another unit (`quarter`) is the
    target database's own count."""
    node = exp.DateDiff(this=end, expression=start, unit=exp.var(unit))
    if unit in DATE_DIFF_UNITS:
        return whole_units(node)
    return t.cast(exp.DateDiff, date_differences.mark(node, date_differences.TARGET))


def build_two_date_diff(args: list[t.Any]) -> exp.DateDiff | None:
    """`datediff(end, start, unit)`: whole units from start to end.

    Also read: `datediff(end, start)` in days, and the unit first, as DuckDB
    and Snowflake write it (`date_diff('day', start, end)`). Which form a call
    is follows from where the unit stands; when both the first and the last
    argument could be it, the call is refused rather than guessed at.
    """
    if len(args) == 2:
        return whole_units(exp.DateDiff(this=args[0], expression=args[1]))
    if len(args) != 3:
        return None
    first, second, third = args
    first_unit, first_sure = _unit_argument(first)
    third_unit, third_sure = _unit_argument(third, last=True)
    if first_unit is not None and third_unit is not None:
        # The surer one is the unit; two of a kind do not decide.
        if first_sure == third_sure:
            raise ASQLCompilationError(
                f"`datediff({first.sql(dialect='asql')}, "
                f"{second.sql(dialect='asql')}, {third.sql(dialect='asql')})` "
                f"is ambiguous: both `{first.name}` and `{third.name}` name a "
                "unit. Write the unit as a string, last "
                "(`datediff(end, start, 'day')`) or first "
                "(`datediff('day', start, end)`), and qualify a column that "
                "is named like a unit with its table (`t.day`)."
            )
        if first_sure > third_sure:
            third_unit = None
        else:
            first_unit = None
    if third_unit is not None:
        return _difference(first, second, third_unit)
    if first_unit is not None:
        return _difference(third, second, first_unit)
    # Neither names a unit: compiled, the third argument would be dropped or
    # printed where the target expects a date part.
    raise ASQLCompilationError(
        f"`datediff({first.sql(dialect='asql')}, {second.sql(dialect='asql')}, "
        f"{third.sql(dialect='asql')})` names no unit. Write it last "
        "(`datediff(end, start, day)`) or first (`datediff('day', start, "
        "end)`): second, minute, hour, day, week, month or year for the "
        "whole units elapsed; quarter, decade, century, millennium, "
        "millisecond, microsecond and nanosecond are left to the database."
    )


# DuckDB's DATE_SUB agrees with ASQL's rule in these units. In months it
# counts Jan 31 to Feb 29 as one (Feb 29 ends its month), which ASQL does not.
_DATE_SUB_UNITS = frozenset({"SECOND", "MINUTE", "HOUR", "DAY", "WEEK"})


def build_regexp_replace(args: list[t.Any]) -> exp.Expr:
    """`regexp_replace(text, pattern, replacement[, 'flags'])`: every match
    is replaced. A fourth argument that is text is the flags, as DuckDB and
    PostgreSQL read it (sqlglot's default reads a start position there).
    `g`, which those two write for "every match", is what the call means
    already and is not kept: `'g'` reads back as the plain call and `'gi'`
    as `'i'` (their generators add the one `g`). A number is a position."""
    flags = args[3] if len(args) == 4 else None
    if not (isinstance(flags, exp.Literal) and flags.is_string):
        return exp.RegexpReplace.from_arg_list(args)
    replaced = exp.RegexpReplace(this=args[0], expression=args[1], replacement=args[2])
    others = flags.name.replace("g", "")
    if others:
        replaced.set("modifiers", exp.Literal.string(others))
    return replaced


def build_date_sub(args: list[t.Any]) -> exp.Expr:
    """DuckDB's `date_sub('unit', start, end)` is the whole units elapsed,
    which is what ASQL compiles a date difference to there for seconds to
    weeks: read it back as one. In another unit it is kept as written. Any
    other call, `date_sub('2024-03-01', 1, day)` included, is SQL's
    DATE_SUB(date, amount, unit)."""
    if len(args) == 3 and isinstance(args[0], exp.Literal) and args[0].is_string:
        unit = date_differences.date_diff_unit(args[0].name)
        if unit in _DATE_SUB_UNITS:
            return whole_units(
                exp.DateDiff(this=args[2], expression=args[1], unit=exp.var(unit))
            )
        if unit is not None:
            return exp.Anonymous(this="DATE_SUB", expressions=args)
    return exp.DateSub.from_arg_list(args)


# Auto-alias names the node after the ASQL function written (`month(x)` →
# `month_x`), not the SQL it compiles to, so a hand-written DATE_TRUNC keeps
# its `date_trunc_x` alias.
ALIAS_FUNC_META = "asql_alias_func"

# The SELECT a `sample N` / `sample N per col` stage desugared into keeps the
# written form here: {"size": "100", "per": <column expression> | None}.
SAMPLE_META = "asql_sample"

# `running_sum(x) over cohort`: the partition column written after a function
# call (the partition itself lives on the window the call expanded to).
OVER_META = "asql_over"

# The ARRAY(SELECT ...) a list comprehension was expanded to keeps the original
# exp.Comprehension here, so DuckDB gets its native `[x FOR x IN arr]` back.
COMPREHENSION_META = "asql_comprehension"


def _bucket_usage(problem: str, node: exp.Expr | None = None) -> ASQLCompilationError:
    """`bucket` was called without boundaries it can compile; `problem` says how."""
    from asql.stdlib.diagnostics.functions import BUCKET_USAGE

    return ASQLCompilationError.from_code(BUCKET_USAGE, node=node, problem=problem)


_TOO_FEW_BOUNDARIES = "fewer than two numeric boundaries were given ({count})"


def _build_date_trunc(unit: units.Unit) -> t.Callable[..., t.Any]:
    """Build `unit(col)`: truncate to the start of the unit (month → 2025-01-01).

    Sub-day units use TimestampTrunc so BigQuery emits TIMESTAMP_TRUNC, since its
    DATE_TRUNC rejects HOUR and finer.
    """

    def builder(args: list[t.Any]) -> exp.Expr:
        unit_sql = exp.Literal.string(unit.key)
        node: exp.Expr
        if unit.clock:
            node = exp.TimestampTrunc(this=seq_get(args, 0), unit=unit_sql)
        else:
            node = exp.DateTrunc(this=seq_get(args, 0), unit=unit_sql)
        node.meta[ALIAS_FUNC_META] = unit.name
        return node

    return builder


def week_trunc(col: exp.Expr | None, start: str) -> exp.Expr:
    """Truncate to the start of the week, in a form every dialect prints correctly.

    sqlglot only prints Monday-start weeks portably (Sunday on DuckDB and
    BigQuery alone; other dialects warn and fall back to Monday), so Sunday
    weeks shift a day forward, truncate to Monday, and shift back. The result is
    parenthesized so it stays one operand inside larger arithmetic.
    """
    monday = exp.WeekStart(this=exp.var("MONDAY"))
    if start == "monday":
        return exp.DateTrunc(this=col, unit=monday)
    day = exp.Interval(this=exp.Literal.string("1"), unit=exp.var("DAY"))
    shifted = exp.DateTrunc(this=exp.Add(this=col, expression=day), unit=monday)
    return exp.Paren(this=exp.Sub(this=shifted, expression=day.copy()))


def unit_function_arg(node: exp.Expr) -> exp.Expr:
    """The column argument of a node built by a unit function (`month(x)` → x)."""
    return node.this.this.this.this if isinstance(node, exp.Paren) else node.this


def _build_week(start: str | None) -> t.Callable[..., t.Any]:
    """Build `week(x)` / `week_monday(x)` / `week_sunday(x)`.

    A bare `week` stays a placeholder with an empty start day; the parser
    resolves it from the `week_start` setting (see
    asql.stdlib.rewrites.date_units).
    """

    def builder(args: list[t.Any]) -> exp.Expr:
        col = seq_get(args, 0)
        if start:
            node = week_trunc(col, start)
        else:
            node = exp.DateTrunc(this=col, unit=exp.WeekStart(this=None))
        node.meta[ALIAS_FUNC_META] = f"week_{start}" if start else "week"
        return node

    return builder


DATE_TRUNC_FUNCS: dict[str, t.Callable[..., t.Any]] = {
    # A week has a day it starts on, and builders of its own below.
    **{
        unit.key: _build_date_trunc(unit)
        for unit in units.UNITS
        if unit is not units.WEEK
    },
    "WEEK": _build_week(None),
    "WEEK_MONDAY": _build_week("monday"),
    "WEEK_SUNDAY": _build_week("sunday"),
}


def build_running_agg(
    agg_class: type[exp.AggFunc], safe: bool = False
) -> t.Callable[..., t.Any]:
    """Factory for running aggregate window functions (cumulative from start).

    running_sum(col) → SUM(col) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    running_sum_safe(col) → COALESCE(SUM(col) OVER (...), 0)

    Args:
        agg_class: The aggregate function class (exp.Sum, exp.Avg, etc.)
        safe: If True, wrap in COALESCE(..., 0) to return 0 instead of NULL

    Note: this builder emits the frame with no ORDER BY. The ordering is filled in
    later by `resolve_running_window_order`
    (asql/stdlib/rewrites/window_order.py): it inherits the query's
    ORDER BY (or an explicit `over (...)`), and raises if there is none.
    """

    def _builder(args: list[t.Any]) -> exp.Expr | None:
        col = seq_get(args, 0)
        if col is None:
            return None
        spec = exp.WindowSpec(kind="ROWS", start="UNBOUNDED", start_side="PRECEDING")
        window = exp.Window(this=agg_class(this=col), spec=spec)
        if safe:
            return exp.Coalesce(this=window, expressions=[exp.Literal.number(0)])
        return window

    return _builder


def build_rolling_agg(
    agg_class: type[exp.AggFunc], safe: bool = False
) -> t.Callable[..., t.Any]:
    """Factory for rolling window aggregate functions (sliding window).

    rolling_avg(col, 7) → AVG(col) OVER (ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
    rolling_sum_safe(col, 7) → COALESCE(SUM(col) OVER (...), 0)

    Args:
        agg_class: The aggregate function class (exp.Sum, exp.Avg, etc.)
        safe: If True, wrap in COALESCE(..., 0) to return 0 instead of NULL

    The window size is the number of rows to include (current + preceding). Like the
    running aggregates, the ORDER BY is filled in later by
    `resolve_running_window_order` (asql/stdlib/rewrites/window_order.py).
    """

    def _builder(args: list[t.Any]) -> exp.Expr | None:
        col = seq_get(args, 0)
        window_size = seq_get(args, 1)
        if col is None:
            return None

        # The window is the current row and the size - 1 rows before it.
        if not (
            isinstance(window_size, exp.Literal)
            and window_size.is_int
            and int(window_size.this) > 0
        ):
            from asql.stdlib.diagnostics.windows import ROLLING_WINDOW_SIZE

            raise ASQLCompilationError.from_code(
                ROLLING_WINDOW_SIZE,
                node=window_size,
                size=window_size.sql() if window_size is not None else "none",
            )
        start = str(int(window_size.this) - 1)

        spec = exp.WindowSpec(
            kind="ROWS",
            start=start,
            start_side="PRECEDING",
            end="CURRENT ROW",
            end_side="",
        )
        window = exp.Window(this=agg_class(this=col), spec=spec)
        if safe:
            return exp.Coalesce(this=window, expressions=[exp.Literal.number(0)])
        return window

    return _builder


def build_fill_function(direction: str) -> t.Callable[..., t.Any]:
    """Factory for fill_forward/fill_backward functions.

    fill_forward(col) → LAST_VALUE(col) IGNORE NULLS OVER (ROWS UNBOUNDED PRECEDING)
    fill_backward(col) → FIRST_VALUE(col) IGNORE NULLS OVER (ROWS CURRENT ROW TO UNBOUNDED FOLLOWING)

    These propagate the last/next non-null value to fill gaps.
    Note: SQLGlot uses exp.IgnoreNulls wrapper around the function.
    """

    def _builder(args: list[t.Any]) -> exp.Window | None:
        col = seq_get(args, 0)
        if col is None:
            return None

        if direction == "forward":
            # Look backwards for last non-null value
            func = exp.IgnoreNulls(this=exp.LastValue(this=col))
            spec = exp.WindowSpec(
                kind="ROWS", start="UNBOUNDED", start_side="PRECEDING"
            )
        else:  # backward
            # Look forwards for next non-null value
            func = exp.IgnoreNulls(this=exp.FirstValue(this=col))
            spec = exp.WindowSpec(
                kind="ROWS",
                start="CURRENT ROW",
                start_side="",
                end="UNBOUNDED",
                end_side="FOLLOWING",
            )

        return exp.Window(this=func, spec=spec)

    return _builder


def build_natural_agg(agg_class: type[exp.Expr]) -> t.Callable[..., t.Any]:
    """Factory for natural aggregate functions (sum amount → SUM(amount)).

    Used for space notation parsing where function name precedes column.
    """

    def _builder(args: list[t.Any]) -> exp.Expr:
        col = seq_get(args, 0)
        return agg_class(this=col)

    return _builder


def build_count_distinct(args: list[t.Any]) -> exp.Count:
    """Build COUNT(DISTINCT col) for uniq function."""
    if len(args) != 1:
        # COUNT(DISTINCT a, b) means different things in different databases
        # (and nothing in some): a second column is refused, not dropped.
        raise ASQLCompilationError.from_code(
            ARGUMENT_COUNT,
            name="uniq",
            wanted="1 argument",
            parameters="column",
            count=len(args),
        )
    col = seq_get(args, 0)
    return exp.Count(this=exp.Distinct(expressions=[col] if col is not None else []))


# =============================================================================
# BUCKET FUNCTION
# =============================================================================
# The bucket() function for binning/discretization of continuous values.
# Converts to CASE WHEN expressions for portability across all SQL dialects.
#
# Supported forms:
#   bucket(score, [0, 60, 70, 80, 90, 100], ['F', 'D', 'C', 'B', 'A'])
#   bucket(score, [0, 60, 70, 80, 90, 100])  -- auto-labeled as ranges
#   bucket(value, start=0, end=100, width=10)
# =============================================================================


def _extract_literal_value(node: exp.Expr) -> str | float | int | None:
    """Extract the literal value from an expression node."""
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        else:
            # Try to convert to number
            try:
                val = float(node.this)
                if val == int(val):
                    return int(val)
                return val
            except (ValueError, TypeError):
                return node.this
    elif isinstance(node, exp.Neg):
        # Handle negative numbers like -40
        inner = _extract_literal_value(node.this)
        if isinstance(inner, (int, float)):
            return -inner
    return None


def _extract_array_values(arr: exp.Array) -> list[str | float | int]:
    """Extract values from an Array expression."""
    values = []
    for elem in arr.expressions:
        val = _extract_literal_value(elem)
        if val is not None:
            values.append(val)
    return values


def _build_bucket_case(
    input_expr: exp.Expr,
    boundaries: list[float | int | str],
    labels: list[str] | None = None,
) -> exp.Case | exp.Null:
    """Build a CASE WHEN expression from boundaries.

    Boundaries define the edges: [0, 60, 70, 80, 90, 100] creates bins:
    - [0, 60)   -> label[0] or '0-60'
    - [60, 70)  -> label[1] or '60-70'
    - [70, 80)  -> label[2] or '70-80'
    - [80, 90)  -> label[3] or '80-90'
    - [90, 100] -> label[4] or '90-100'

    Left-inclusive by default: [lower, upper)
    Last bucket includes upper bound: [lower, upper]
    """
    if len(boundaries) < 2:
        raise _bucket_usage(
            _TOO_FEW_BOUNDARIES.format(count=len(boundaries)), input_expr
        )

    num_bins = len(boundaries) - 1

    if labels and len(labels) != num_bins:
        from asql.stdlib.diagnostics.functions import BUCKET_LABEL_COUNT

        raise ASQLCompilationError.from_code(
            BUCKET_LABEL_COUNT,
            node=input_expr,
            boundaries=len(boundaries),
            ranges=num_bins,
            labels=len(labels),
        )
    if not labels:
        labels = []
        for i in range(num_bins):
            lower = boundaries[i]
            upper = boundaries[i + 1]
            labels.append(f"{lower}-{upper}")

    # Build CASE WHEN ifs
    ifs = []
    for i in range(num_bins):
        lower = boundaries[i]
        upper = boundaries[i + 1]
        label = labels[i]

        # Build condition: expr >= lower AND expr < upper (or <= for last bucket)
        lower_cond = exp.GTE(
            this=input_expr.copy(), expression=exp.Literal.number(lower)
        )

        upper_cond: exp.Expr
        if i == num_bins - 1:
            # Last bucket: include upper bound [lower, upper]
            upper_cond = exp.LTE(
                this=input_expr.copy(), expression=exp.Literal.number(upper)
            )
        else:
            # Other buckets: left-inclusive, right-exclusive [lower, upper)
            upper_cond = exp.LT(
                this=input_expr.copy(), expression=exp.Literal.number(upper)
            )

        condition = exp.And(this=lower_cond, expression=upper_cond)

        # Create the If expression (WHEN condition THEN label)
        if_expr = exp.If(this=condition, true=exp.Literal.string(label))
        ifs.append(if_expr)

    # Build CASE with all IFs
    case = exp.Case(ifs=ifs, default=exp.Null())
    return case


def build_bucket(args: list[exp.Expr]) -> exp.Expr:
    """Build a bucket CASE expression from function arguments.

    Handles:
    - bucket(expr, [boundaries], [labels])
    - bucket(expr, [boundaries])
    - bucket(expr, start=X, end=Y, width=Z)
    """
    if len(args) < 2:
        # Invalid: need at least expr and boundaries/kwargs
        raise _bucket_usage("no boundaries were given", seq_get(args, 0))

    input_expr = args[0]

    # Check for keyword arguments (EQ expressions)
    kwargs: dict[str, float] = {}
    positional_args: list[exp.Expr] = []

    for arg in args[1:]:
        if isinstance(arg, exp.EQ):
            # Keyword argument: start=0, end=100, width=10
            key = arg.this.name.lower() if hasattr(arg.this, "name") else str(arg.this)
            if key in ("start", "end", "width"):
                val = _extract_literal_value(arg.expression)
                if isinstance(val, str) or val is None:
                    raise _bucket_usage(
                        f"{key} is `{arg.expression.sql()}`, which is not a number",
                        arg.expression,
                    )
                kwargs[key] = float(val)
        else:
            positional_args.append(arg)

    # Handle width-based form: bucket(expr, start=X, end=Y, width=Z)
    if "start" in kwargs and "end" in kwargs and "width" in kwargs:
        start_val = kwargs["start"]
        end_val = kwargs["end"]
        width_val = kwargs["width"]

        if width_val <= 0:
            raise _bucket_usage(
                f"width is {width_val:g}, which is not greater than zero", input_expr
            )
        if end_val < start_val:
            raise _bucket_usage(
                f"end ({end_val:g}) is less than start ({start_val:g})", input_expr
            )

        # Generate boundaries from start, end, width
        boundaries: list[float | int | str] = []
        current = start_val
        while current <= end_val:
            # Format nicely: integer if whole number
            if current == int(current):
                boundaries.append(int(current))
            else:
                boundaries.append(current)
            current += width_val

        # Ensure end is included
        end_int = int(end_val) if end_val == int(end_val) else end_val
        if boundaries[-1] != end_int:
            boundaries.append(end_int)

        return _build_bucket_case(input_expr, boundaries, None)

    # Handle boundary-based forms
    if not positional_args:
        raise _bucket_usage(
            "neither a list of boundaries nor all of start, end and width "
            "were given as numbers",
            input_expr,
        )

    # First positional should be boundaries array
    boundaries_arg = positional_args[0]
    if not isinstance(boundaries_arg, exp.Array):
        raise _bucket_usage(
            f"`{boundaries_arg.sql()}` is not a list of boundaries", boundaries_arg
        )

    boundaries = _extract_array_values(boundaries_arg)
    if len(boundaries) < 2:
        raise _bucket_usage(
            _TOO_FEW_BOUNDARIES.format(count=len(boundaries)), boundaries_arg
        )

    # Check for labels array (second positional)
    labels: list[str] | None = None
    if len(positional_args) >= 2:
        labels_arg = positional_args[1]
        if isinstance(labels_arg, exp.Array):
            labels = [str(v) for v in _extract_array_values(labels_arg)]

    return _build_bucket_case(input_expr, boundaries, labels)
