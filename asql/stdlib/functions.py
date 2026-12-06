"""The functions ASQL adds to SQL.

Every entry is a registration on `plugin`; the builders that do the work live
in `asql/functions.py`. A function registered here is available as
`name(args)`, and, when marked, in the paren-free spellings (see
`asql.core.hooks.FunctionDef`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import build_dayofweek_zero_based
from sqlglot.helper import seq_get
from sqlglot.tokens import TokenType

from asql import functions as f
from asql.core import Plugin
from asql.core.provenance import remember_call
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.stdlib import grouping

plugin = Plugin("asql.functions")

# -- date truncation: month(x), week(x), ... ---------------------------------
# `month created_at` and `month_created_at` work too.

for _name, _build in f.DATE_TRUNC_FUNCS.items():
    plugin.builder(_name, _build, natural=True, remember=True)

# -- day_of_week(x): the call form of `day of week x` -------------------------
# 0 is Sunday. sqlglot's own DAY_OF_WEEK builder counts from 1.

plugin.builder("DAY_OF_WEEK", build_dayofweek_zero_based, aliases=["DAYOFWEEK"])

# -- date differences: days_since(x), months_until(x), ... -------------------
# Plural is the name, singular an alias; `days since x` works too.

for _unit in ("day", "week", "month", "year", "hour", "minute", "second"):
    for _direction in ("since", "until"):
        plugin.builder(
            f"{_unit}s_{_direction}".upper(),
            f.build_date_diff(_unit, from_col=_direction == "since"),
            aliases=[f"{_unit}_{_direction}".upper()],
            spoken=True,
            remember=True,
        )

# `datediff(end, start, unit)`, the two-instant form of the same difference.
plugin.builder("DATEDIFF", f.build_two_date_diff, aliases=["DATE_DIFF"])
plugin.builder("DATE_SUB", f.build_date_sub, aliases=["DATESUB"])

# -- running and rolling aggregates ------------------------------------------
# SUM returns 0 for an empty window (COALESCE); the others return NULL.

_WINDOW_AGGREGATES: list[tuple[str, tuple[str, ...], type[exp.AggFunc], bool]] = [
    ("SUM", ("TOTAL",), exp.Sum, True),
    ("AVG", ("AVERAGE",), exp.Avg, False),
    ("COUNT", (), exp.Count, False),
    ("MIN", ("MINIMUM",), exp.Min, False),
    ("MAX", ("MAXIMUM",), exp.Max, False),
]

for _kind, _factory in (
    ("RUNNING", f.build_running_agg),
    ("ROLLING", f.build_rolling_agg),
):
    for _agg, _aliases, _class, _safe in _WINDOW_AGGREGATES:
        plugin.builder(
            f"{_kind}_{_agg}",
            _factory(_class, safe=_safe),
            aliases=[f"{_kind}_{alias}" for alias in _aliases],
            remember=True,
        )

plugin.builder("FILL_FORWARD", f.build_fill_function("forward"), remember=True)
plugin.builder("FILL_BACKWARD", f.build_fill_function("backward"), remember=True)

# -- aggregates --------------------------------------------------------------
# sqlglot parses the call form of these; ASQL adds `sum amount` / `sum_amount`.

for _name, _class in (
    ("SUM", exp.Sum),
    ("AVG", exp.Avg),
    ("COUNT", exp.Count),
    ("MIN", exp.Min),
    ("MAX", exp.Max),
):
    plugin.builder(_name, f.build_natural_agg(_class), natural=True, call=False)
plugin.builder(
    "MINIMUM", f.build_natural_agg(exp.Min), natural=True, call=False, alias_of="MIN"
)
plugin.builder(
    "MAXIMUM", f.build_natural_agg(exp.Max), natural=True, call=False, alias_of="MAX"
)

plugin.builder("TOTAL", exp.Sum.from_arg_list, natural=True, alias_of="SUM")
plugin.builder("AVERAGE", exp.Avg.from_arg_list, natural=True, alias_of="AVG")
# uniq(col) → COUNT(DISTINCT col)
plugin.builder("UNIQ", f.build_count_distinct, natural=True)

# -- neighbours --------------------------------------------------------------


def _offset(node: type[exp.Func]) -> t.Callable[[list[t.Any]], exp.Expr]:
    return lambda args: node(
        this=seq_get(args, 0), offset=seq_get(args, 1) or exp.Literal.number(1)
    )


plugin.builder("PRIOR", _offset(exp.Lag))
plugin.builder("NEXT", _offset(exp.Lead))
plugin.builder("ARGMAX", exp.ArgMax.from_arg_list, remember=True, alias_of="ARG_MAX")
plugin.builder("ARGMIN", exp.ArgMin.from_arg_list, remember=True, alias_of="ARG_MIN")

# -- misc --------------------------------------------------------------------


def _now(args: list[exp.Expr]) -> exp.Expr:
    if args:
        raise ASQLCompilationError("now() takes no arguments")
    return exp.CurrentTimestamp()


def _spine(args: list[t.Any]) -> Spine:
    """`spine(month(date))` marks a GROUP BY key for gap filling."""
    col = seq_get(args, 0)
    # An empty spine() is caught as invalid by the spine pass.
    return Spine(this=col if col is not None else exp.Null())


plugin.builder("NOW", _now)
plugin.builder("SPINE", _spine)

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
        p.raise_error("Expected expression after last(")

    if not p._match(TokenType.ORDER_BY):
        # No ORDER BY form: an ordinary function call.
        args = p._parse_csv(p._parse_expression)
        return exp.Anonymous(this="last", expressions=[value, *args])

    order_expressions = p._parse_csv(p._parse_ordered)
    if not p._curr or p._curr.token_type != TokenType.R_PAREN:
        p.raise_error("Expected ) to close last(...)")

    picked = grouping.ordered_pick(p, value, order_expressions, last=True)
    if picked is not None:
        p._match(TokenType.R_PAREN)
        return t.cast(exp.Expr, picked)

    # FIRST_VALUE over the reversed ordering.
    for ordered in order_expressions:
        ordered.set("desc", not bool(ordered.args.get("desc")))
    return exp.Window(
        this=exp.FirstValue(this=value), order=exp.Order(expressions=order_expressions)
    )


def _arg_extreme(is_max: bool) -> t.Callable[[t.Any], exp.Expr]:
    """arg_max(value, key): `value` on the row where `key` is largest."""
    name = "arg_max" if is_max else "arg_min"

    def parse(p: t.Any) -> exp.Expr:
        args = p._parse_function_args(alias=True)
        value, key = seq_get(args, 0), seq_get(args, 1)
        if not value or not key:
            return exp.Anonymous(this=name, expressions=args)
        if p._in_aggregate_block:
            return (exp.ArgMax if is_max else exp.ArgMin)(this=value, expression=key)
        order = exp.Order(expressions=[exp.Ordered(this=key, desc=is_max)])
        return exp.Window(this=exp.FirstValue(this=value), order=order)

    return parse


plugin.function_parser("BUCKET", _bucket)
plugin.function_parser("KEY", _key)
plugin.function_parser("SLUGIFY", _slugify)
plugin.function_parser("LAST", _last)
plugin.function_parser("ARG_MAX", _arg_extreme(is_max=True))
plugin.function_parser("ARG_MIN", _arg_extreme(is_max=False))
