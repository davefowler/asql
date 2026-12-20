"""The functions ASQL adds to SQL.

Every entry is a registration on `plugin`; the builders that do the work live
in `asql/functions.py`. A function registered here is available as
`name(args)`, and, when marked, in the paren-free spellings (see
`asql.core.hooks.FunctionDef`).
"""

from __future__ import annotations

import functools
import typing as t

from sqlglot import exp
from sqlglot.helper import seq_get
from sqlglot.tokens import TokenType

from asql import expressions as own, functions as f, units
from asql.core import Plugin
from asql.core.provenance import remember_call
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.stdlib import grouping
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.diagnostics.dates import DATEDIFF_NO_UNIT, DATEDIFF_TWO_UNITS
from asql.stdlib.diagnostics.functions import NOW_ARGUMENTS

plugin = Plugin("asql.functions")

# -- date truncation: month(x), week(x), ... ---------------------------------
# `month created_at` and `month_created_at` work too.

_WEEK_DOCS = {
    "WEEK": "Truncate a date to the start of its week (the `week_start` setting "
    "says Monday or Sunday).",
    "WEEK_MONDAY": "Truncate a date to the Monday that starts its week.",
    "WEEK_SUNDAY": "Truncate a date to the Sunday that starts its week.",
}

_WEEK_LABELS = {
    "WEEK_MONDAY": "week (Monday start)",
    "WEEK_SUNDAY": "week (Sunday start)",
}
# The units finer than a day take and give a timestamp.
_CLOCK_UNITS = tuple(unit.name for unit in units.UNITS if unit.clock)

for _name, _build in f.DATE_TRUNC_FUNCS.items():
    _type = "timestamp" if _name.lower() in _CLOCK_UNITS else "date"
    plugin.builder(
        _name,
        _build,
        natural=True,
        remember=True,
        category="date",
        label=_WEEK_LABELS.get(_name, ""),
        args=[_type],
        returns=_type,
        doc=_WEEK_DOCS.get(
            _name,
            f"Truncate a date or timestamp to the start of its {_name.lower()}.",
        ),
        example=f"from orders group by {_name.lower()}(created_at) "
        "(sum(amount) as revenue)",
    )

# -- day_of_week(x): the call form of `day of week x` -------------------------
# 0 is Sunday. sqlglot's own DAY_OF_WEEK builder counts from 1.

plugin.builder(
    "DAY_OF_WEEK",
    lambda args: own.DayOfWeek(this=seq_get(args, 0)),
    aliases=["DAYOFWEEK"],
    category="date",
    args=["date"],
    returns="integer",
    doc="The day of the week of a date, as a number: 0 is Sunday, 6 Saturday.",
    example="from orders select id, day_of_week(created_at) as weekday",
)

# -- date differences: days_since(x), months_until(x), ... -------------------
# Plural is the name, singular an alias; `days since x` works too.

for _unit in (unit.name for unit in units.UNITS):
    for _direction in ("since", "until"):
        plugin.builder(
            f"{_unit}s_{_direction}".upper(),
            f.build_date_diff(_unit, from_col=_direction == "since"),
            aliases=[f"{_unit}_{_direction}".upper()],
            spoken=True,
            remember=True,
            category="date",
            args=["timestamp" if _unit in _CLOCK_UNITS else "date"],
            returns="integer",
            doc=(
                f"The number of {_unit}s from a date to now."
                if _direction == "since"
                else f"The number of {_unit}s from now to a date."
            ),
            example=(
                f"from users where {_unit}s_since(last_login) > 30"
                if _direction == "since"
                else f"from orders select id, {_unit}s_until(estimated_delivery) "
                f"as {_unit}s_left"
            ),
        )

    # The same difference between two values: `days_between(end, start)` and
    # `days(end - start)`.
    plugin.builder(
        f"{_unit}s_between".upper(),
        f.build_between(units.BY_WORD[_unit]),
        aliases=[f"{_unit}_between".upper()],
        remember=True,
        category="date",
        args=["end", "start"],
        returns="integer",
        doc=f"The whole {_unit}s elapsed from `start` to `end`, the later date "
        f"first: `datediff(end, start, {_unit})`.",
        example=f"from orders select id, {_unit}s_between(delivered_date, order_date) "
        f"as {_unit}s_to_deliver",
    )
    plugin.builder(
        f"{_unit}s".upper(),
        f.build_unit_of_difference(units.BY_WORD[_unit]),
        remember=True,
        category="date",
        args=["end - start"],
        returns="integer",
        doc=f"The whole {_unit}s elapsed between two dates, written as their "
        f"difference: `{_unit}s(end - start)` is `datediff(end, start, {_unit})`.",
        example=f"from orders select id, {_unit}s(delivered_date - order_date) "
        f"as {_unit}s_to_deliver",
    )

# `datediff(end, start, unit)`, the two-instant form of the same difference.
plugin.builder(
    "DATEDIFF",
    functools.partial(
        f.build_two_date_diff, two_units=DATEDIFF_TWO_UNITS, no_unit=DATEDIFF_NO_UNIT
    ),
    aliases=["DATE_DIFF"],
    category="date",
    label="date diff",
    args=["end", "start", "unit"],
    returns="integer",
    doc="The whole units elapsed from `start` to `end`: `datediff(end, start, unit)`.",
    example="from orders select id, "
    "datediff(delivered_date, order_date, day) as days_to_deliver",
)
# DuckDB's `date_sub('unit', start, end)` reads back as the same difference.
plugin.builder(
    "DATE_SUB",
    f.build_date_sub,
    aliases=["DATESUB"],
    category="date",
    args=["unit", "start", "end"],
    returns="integer",
    doc="DuckDB's `date_sub('unit', start, end)`: the whole units elapsed, "
    "as `datediff(end, start, unit)`.",
    example="from orders select id, "
    "date_sub('day', order_date, delivered_date) as days_to_deliver",
)

# -- SQL's aggregates ---------------------------------------------------------


class _Aggregate(t.NamedTuple):
    """One of the aggregates SQL has, as ASQL registers it: the call and its
    paren-free spellings, a second name, the running and rolling forms."""

    name: str
    second_name: str | None
    node: type[exp.AggFunc]
    word: str
    doc: str
    # The type of what it folds and of what it gives, for an editor.
    takes: str
    gives: str
    # What a running or rolling window of no rows gives: 0, else NULL.
    zero_when_empty: bool = False


_AGGREGATES = [
    _Aggregate(
        "SUM", "TOTAL", exp.Sum, "sum", "Sum of a column", "number", "number", True
    ),
    _Aggregate(
        "AVG", "AVERAGE", exp.Avg, "average", "Average of a column", "number", "number"
    ),
    _Aggregate(
        "COUNT",
        None,
        exp.Count,
        "count",
        "Number of rows with a value (`#` counts every row)",
        "any",
        "integer",
    ),
    _Aggregate(
        "MIN", "MINIMUM", exp.Min, "minimum", "Smallest value of a column", "any", "any"
    ),
    _Aggregate(
        "MAX", "MAXIMUM", exp.Max, "maximum", "Largest value of a column", "any", "any"
    ),
]

# -- running and rolling aggregates ------------------------------------------

for _kind, _factory in (
    ("RUNNING", f.build_running_agg),
    ("ROLLING", f.build_rolling_agg),
):
    for _aggregate in _AGGREGATES:
        _written = f"{_kind}_{_aggregate.name}".lower()
        plugin.builder(
            f"{_kind}_{_aggregate.name}",
            _factory(_aggregate.node, safe=_aggregate.zero_when_empty),
            aliases=(
                [f"{_kind}_{_aggregate.second_name}"] if _aggregate.second_name else []
            ),
            remember=True,
            category="window",
            args=["column"] if _kind == "RUNNING" else ["column", "window_size"],
            returns=_aggregate.gives,
            doc=(
                f"Cumulative {_aggregate.word} from the first row to the "
                "current one, in `order by` order."
                if _kind == "RUNNING"
                else f"Moving {_aggregate.word} over the current row and "
                f"the N - 1 rows before it, in `order by` order: `{_written}(col, N)`."
            ),
            example=(
                "from orders order by created_at "
                f"select created_at, {_written}(amount) as so_far"
                if _kind == "RUNNING"
                else "from orders order by created_at "
                f"select created_at, {_written}(amount, 7) as last_7"
            ),
        )

plugin.builder(
    "FILL_FORWARD",
    f.build_fill_function("forward"),
    remember=True,
    category="window",
    args=["column"],
    returns="any",
    doc="Replace a null with the last non-null value before it, in `order by` order.",
    example="from products order by updated_at "
    "select name, fill_forward(price) as price",
)
plugin.builder(
    "FILL_BACKWARD",
    f.build_fill_function("backward"),
    remember=True,
    category="window",
    args=["column"],
    returns="any",
    doc="Replace a null with the next non-null value after it, in `order by` order.",
    example="from products order by updated_at "
    "select name, fill_backward(price) as price",
)

# -- aggregates --------------------------------------------------------------
# sqlglot parses the call form of these; ASQL adds `sum amount` / `sum_amount`.
# `max(a, b)` and `min(a, b)`: the largest and smallest of the values in a
# row, which SQL calls GREATEST and LEAST. One argument is the aggregate.
_OF_VALUES: dict[type[exp.AggFunc], type[exp.Func]] = {
    exp.Max: own.Largest,
    exp.Min: own.Smallest,
}

for _aggregate in _AGGREGATES:
    _written = _aggregate.name.lower()
    _values = _OF_VALUES.get(_aggregate.node)
    _build = (
        f.build_extreme(_aggregate.node, _values)
        if _values
        else f.build_natural_agg(_aggregate.node)
    )
    plugin.builder(
        _aggregate.name,
        _build,
        natural=True,
        call=_values is not None,
        aggregate=True,
        category="aggregate",
        args=[_aggregate.takes],
        returns=_aggregate.gives,
        doc=f"{_aggregate.doc}; also written `{_written} amount`, and "
        f"`{_written}_amount` in a `group by`."
        + (
            f" With several arguments, `{_written}(a, b)`, the "
            f"{'largest' if _aggregate.node is exp.Max else 'smallest'} of them "
            "in each row, nulls ignored."
            if _values
            else ""
        ),
        example=f"from orders group by region ({_written}(amount) as amount)",
    )
    if _aggregate.second_name:
        # sqlglot does not know this name, so its call form is registered too.
        plugin.builder(
            _aggregate.second_name,
            _build if _values else _aggregate.node.from_arg_list,
            natural=True,
            aggregate=True,
            alias_of=_aggregate.name,
            doc=f"Another name for `{_written}`.",
            example="from orders group by region "
            f"({_aggregate.second_name.lower()}(amount) as amount)",
        )

# uniq(col) → COUNT(DISTINCT col)
plugin.builder(
    "UNIQ",
    f.build_count_distinct,
    natural=True,
    aggregate=True,
    category="aggregate",
    args=["any"],
    returns="integer",
    doc="Number of distinct values: `count(distinct col)`.",
    example="from orders group by region (uniq(customer_id) as customers)",
)

# -- neighbours --------------------------------------------------------------


def _offset(node: type[exp.Func]) -> t.Callable[[list[t.Any]], exp.Expr]:
    return lambda args: node(
        this=seq_get(args, 0), offset=seq_get(args, 1) or exp.Literal.number(1)
    )


plugin.builder(
    "PRIOR",
    _offset(exp.Lag),
    category="window",
    args=["column", "offset?"],
    returns="any",
    doc="The value on the previous row, or N rows back with `prior(col, N)`, in "
    "`order by` order (SQL `LAG`).",
    example="from orders order by created_at select amount, prior(amount) as previous",
)
plugin.builder(
    "NEXT",
    _offset(exp.Lead),
    category="window",
    args=["column", "offset?"],
    returns="any",
    doc="The value on the next row, or N rows ahead with `next(col, N)`, in "
    "`order by` order (SQL `LEAD`).",
    example="from orders order by created_at select amount, next(amount) as following",
)
plugin.builder(
    "ARGMAX",
    exp.ArgMax.from_arg_list,
    remember=True,
    alias_of="ARG_MAX",
    doc="Another name for `arg_max`.",
    example="from orders group by customer_id (argmax(status, created_at) as latest)",
)
plugin.builder(
    "ARGMIN",
    exp.ArgMin.from_arg_list,
    remember=True,
    alias_of="ARG_MIN",
    doc="Another name for `arg_min`.",
    example="from orders group by customer_id (argmin(status, created_at) as first)",
)

# -- misc --------------------------------------------------------------------


def _now(args: list[exp.Expr]) -> exp.Expr:
    if args:
        raise ASQLCompilationError.from_code(
            NOW_ARGUMENTS,
            node=args[0],
            arguments=", ".join(f"`{arg.sql()}`" for arg in args),
        )
    return exp.CurrentTimestamp()


def _spine(args: list[t.Any]) -> Spine:
    """`spine(month(date))` marks a GROUP BY key for gap filling."""
    col = seq_get(args, 0)
    # An empty spine() is caught as invalid by the spine pass.
    return Spine(this=col if col is not None else exp.Null())


plugin.builder(
    "NOW",
    _now,
    category="date",
    returns="timestamp",
    doc="The current timestamp.",
    example="from orders where estimated_delivery > now()",
)
plugin.builder(
    "SPINE",
    _spine,
    category="special",
    args=["group_key"],
    returns="any",
    doc="Inside `group by`, mark a key for gap filling: every value in its range "
    "gets a row, with or without data.",
    example="from orders group by spine(month(created_at)), region "
    "(sum(amount) as revenue)",
)

# =============================================================================
# Functions that parse their own arguments
# =============================================================================
# sqlglot validates the argument count of a built node, so a function that is
# variadic, takes keyword arguments, or has clause-like arguments parses them
# itself. `p` is the parser, positioned just after the opening parenthesis.


def _bucket(p: t.Any) -> exp.Expr:
    """bucket(x, [edges], [labels]) / bucket(x, start=, end=, width=) → CASE."""
    return f.build_bucket(p._parse_function_args(alias=True))


def _key(p: t.Any) -> exp.Expr:
    """key(col1, col2, ...) → a stable surrogate key, MD5 of the joined parts."""
    args = p._parse_function_args(alias=True)
    if not args:
        return exp.Anonymous(this="key", expressions=args)

    parts: list[exp.Expr] = []
    for i, arg in enumerate(args):
        if i:
            parts.append(exp.Literal.string("||"))
        text = exp.Cast(this=arg, to=exp.DataType.build("VARCHAR", dialect=p.dialect))
        parts.append(exp.Coalesce(this=text, expressions=[exp.Literal.string("")]))
    return exp.MD5(this=exp.Concat(expressions=parts))


def _slugify(p: t.Any) -> exp.Expr:
    """slugify(x) → lowercase, runs of non-alphanumerics collapsed to `-`."""
    args = p._parse_function_args(alias=True)
    if len(args) != 1:
        return exp.Anonymous(this="slugify", expressions=args)
    replaced = exp.RegexpReplace(
        this=exp.Lower(this=args[0]),
        expression=exp.Literal.string("[^a-z0-9]+"),
        replacement=exp.Literal.string("-"),
    )
    trimmed = exp.Trim(
        this=replaced, expression=exp.Literal.string("-"), position="BOTH"
    )
    return remember_call("slugify", args, trimmed)


def _last(p: t.Any) -> exp.Expr:
    """last(value order by x) → the value on the last row by that ordering."""
    value = p._parse_expression()
    if not value:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after="last(")

    if not p._match(TokenType.ORDER_BY):
        # No ORDER BY form: an ordinary function call.
        args = p._parse_csv(p._parse_expression)
        return exp.Anonymous(this="last", expressions=[value, *args])

    order_expressions = p._parse_csv(p._parse_ordered)
    if not p._curr or p._curr.token_type != TokenType.R_PAREN:
        p.raise_coded(dx.UNCLOSED, closer=")", opened="`last(`")

    picked = grouping.ordered_pick(p, value, order_expressions, last=True)
    if picked is not None:
        p._match(TokenType.R_PAREN)
        return t.cast(exp.Expr, picked)

    # FIRST_VALUE over the reversed ordering.
    for ordered in order_expressions:
        ordered.set("desc", not bool(ordered.args.get("desc")))
    return grouping.pick_window("last", value, order_expressions)


def _arg_extreme(is_max: bool) -> t.Callable[[t.Any], exp.Expr]:
    """arg_max(value, key): `value` on the row where `key` is largest."""
    name = "arg_max" if is_max else "arg_min"

    def parse(p: t.Any) -> exp.Expr:
        args = p._parse_function_args(alias=True)
        value, key = seq_get(args, 0), seq_get(args, 1)
        if not value or not key:
            return exp.Anonymous(this=name, expressions=args)
        if p.in_aggregate_block:
            return grouping.pick_aggregate(name, value, key, is_max)
        # Outside a block it is a window until the whole query is read
        # (`settle_picks`): what it is depends on the `over` or the GROUP
        # BY that may follow.
        window = grouping.pick_window(name, value, [exp.Ordered(this=key, desc=is_max)])
        return remember_call(name, args, window)

    return parse


plugin.function_parser(
    "BUCKET",
    _bucket,
    category="special",
    args=["value", "boundaries", "labels?"],
    returns="string",
    doc="Bin a number into labeled ranges: `bucket(x, [edges], [labels])` or "
    "`bucket(x, start=, end=, width=)`; out of range is null.",
    example="from leads select name, "
    "bucket(score, [0, 60, 80, 100], ['low', 'mid', 'high']) as band",
)
plugin.function_parser(
    "KEY",
    _key,
    category="special",
    args=["column", "..."],
    returns="string",
    doc="A stable surrogate key from one or more columns (MD5 of the values, "
    "nulls as empty text).",
    example="from events select key(user_id, event_type) as event_key",
)
plugin.builder(
    "REGEXP_REPLACE",
    f.build_regexp_replace,
    category="string",
    args=["text", "pattern", "replacement", "flags?"],
    returns="string",
    doc="Replace every match of a regular expression. A fourth argument of "
    "text is flags (`'i'`: ignoring case) on DuckDB and PostgreSQL only; "
    "elsewhere spell the cases out in the pattern (`'[A-Za-z]+'`), or put "
    "the flag in it (`'(?i)[a-z]+'`) where the engine documents that.",
    example="from users select regexp_replace(phone, '[^0-9]+', '') as digits",
)
plugin.function_parser(
    "SLUGIFY",
    _slugify,
    category="string",
    args=["text"],
    returns="string",
    doc="A URL slug: lowercase, each run of other characters replaced by `-`.",
    example="from posts select slugify(title) as slug",
)
plugin.function_parser(
    "LAST",
    _last,
    category="aggregate",
    args=["any"],
    returns="any",
    doc="`last(value order by x)`: the value on the last row by that ordering "
    "(`first(value order by x)` for the first).",
    example="from orders group by customer_id "
    "(last(status order by created_at) as latest_status)",
)
plugin.function_parser(
    "ARG_MAX",
    _arg_extreme(is_max=True),
    category="special",
    args=["value_column", "max_column"],
    returns="any",
    doc="`arg_max(value, key)`: `value` on the row where `key` is largest.",
    example="from orders group by customer_id "
    "(arg_max(status, created_at) as latest_status)",
)
plugin.function_parser(
    "ARG_MIN",
    _arg_extreme(is_max=False),
    category="special",
    args=["value_column", "min_column"],
    returns="any",
    doc="`arg_min(value, key)`: `value` on the row where `key` is smallest.",
    example="from orders group by customer_id "
    "(arg_min(status, created_at) as first_status)",
)
