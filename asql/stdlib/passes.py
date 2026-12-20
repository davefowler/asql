"""The AST passes ASQL ships with, and the order they run in.

Each pass is implemented in `asql/stdlib/rewrites/` or, when it exists for
one target dialect, `asql/stdlib/targets/`; this module is the single place that says
which run, when, and for which targets. Within a stage, passes run in the
order written here unless an `after=` says otherwise; the `after=` edges
record the dependencies that are real: the registry sorts on them, so moving
a registration here cannot break one. An edge that names an unknown pass, or
a cycle, fails when the registry is built.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core import Context, Plugin, macros
from asql.core.passes import NO_TARGET
from asql.core.targets import expand_for_target, targets_with
from asql.errors import ASQLCompilationError
from asql.stdlib import grouping
from asql.stdlib.diagnostics.syntax import NOT_A_QUERY
from asql.stdlib.rewrites import (
    carried_order,
    comprehension,
    group_aliases,
    group_keys,
    window_order,
)
from asql.stdlib.rewrites.alias_reuse import apply_alias_reuse
from asql.stdlib.rewrites.auto_alias import apply_auto_aliasing
from asql.stdlib.rewrites.auto_qualify import auto_qualify_columns
from asql.stdlib.rewrites.column_operators import transform_column_operators_for_dialect
from asql.stdlib.rewrites.count_entity import resolve_count_entities
from asql.stdlib.rewrites.date_units import (
    fill_default_week_start,
    parenthesize_relative_dates,
    reject_numeric_comparisons,
)
from asql.stdlib.rewrites.fanout import protect_fanout_aggregates
from asql.stdlib.rewrites.join_fk_shorthand import transform_fk_shorthand
from asql.stdlib.rewrites.metrics import (
    check_metric_fanout,
    resolve_semantic_references,
)
from asql.stdlib.rewrites.over_shorthand import apply_over_shorthand
from asql.stdlib.rewrites.pivot_group_by import apply_pivot_group_by
from asql.stdlib.rewrites.spine import transform_spine_expressions
from asql.stdlib.rewrites.underscore_shorthands import (
    apply_implicit_function_aliases,
    apply_since_until_underscore_shorthands,
)
from asql.stdlib.targets import (
    casts,
    date_diff,
    date_parts,
    distinct_on,
    qualify,
    regexp_flags,
    row_number_helper,
    scalars,
    text_match,
    unnest,
)
from asql.stdlib.targets.arg_max import transform_arg_max_min
from asql.stdlib.targets.snowflake_try_cast import transform_snowflake_try_cast

plugin = Plugin("asql.passes")

Pass = t.Callable[[exp.Expr, Context], exp.Expr | None]


def _parse(name: str, fn: Pass, **order: t.Any) -> None:
    plugin.rewrite(name, stage="parse", **order)(fn)


def _compile(name: str, fn: Pass, **order: t.Any) -> None:
    plugin.rewrite(name, stage="compile", **order)(fn)


def _write(name: str, fn: Pass, **order: t.Any) -> None:
    """A compile pass that writes one of ASQL's forms as the target's SQL.
    ASQL written out has no target: the form stays, and nothing is refused
    for one."""
    _compile(
        name,
        lambda ast, ctx: None if ctx.state.get(NO_TARGET) else fn(ast, ctx),
        **order,
    )


# =============================================================================
# Parse stage: no target dialect. SQL → ASQL and the visual editor see these.
# =============================================================================

# First, on the keys and the columns as they were written.
_parse(
    "group_keys_selected",
    lambda ast, ctx: group_keys.warn_of_group_keys_not_selected(ast, ctx),
)
# `from big_orders(100)`: a definition used as a source takes its name as alias.
_parse("definition_sources", lambda ast, ctx: macros.name_sources(ast))
_parse("pivot_group_by", lambda ast, ctx: apply_pivot_group_by(ast))
# Before `over_shorthand`, which makes a pick and the `over` after it one
# window: here the two are still apart, and a pick with no `over` is known.
_parse("picks", lambda ast, ctx: grouping.settle_picks(ast), before=["over_shorthand"])
_parse("over_shorthand", lambda ast, ctx: apply_over_shorthand(ast))
_parse("relative_date_operands", lambda ast, ctx: parenthesize_relative_dates(ast))
_parse("reject_numeric_comparisons", lambda ast, ctx: reject_numeric_comparisons(ast))
# `days_since_created_at` → the function call, before anything names columns.
_parse(
    "underscore_shorthands",
    lambda ast, ctx: apply_since_until_underscore_shorthands(
        ast, ctx.compile, ctx.registry
    ),
)
_parse("count_entities", lambda ast, ctx: resolve_count_entities(ast, ctx.compile))
# It predicts the names `auto_alias` will give an earlier stage's columns, so
# it sees the same calls: after `# users` is resolved to its key.
_parse(
    "implicit_function_aliases",
    lambda ast, ctx: apply_implicit_function_aliases(ast, ctx.compile, ctx.registry),
    after=["underscore_shorthands", "count_entities"],
)
# After the shorthands, which also write `week(...)` calls.
_parse(
    "week_start",
    lambda ast, ctx: fill_default_week_start(ast, ctx.compile.week_start),
    after=["underscore_shorthands", "implicit_function_aliases"],
)
# Names every unaliased call, so it follows the passes that create calls.
_parse(
    "auto_alias",
    lambda ast, ctx: apply_auto_aliasing(ast, ctx.compile),
    after=["week_start", "count_entities", "implicit_function_aliases"],
)
# Expands `on user_id` to a full condition and infers a missing ON clause.
_parse("join_inference", lambda ast, ctx: transform_fk_shorthand(ast, ctx.compile))
# Expands `*` to one `table.*` per joined table, with the joins as resolved.
_parse(
    "auto_qualify",
    lambda ast, ctx: auto_qualify_columns(ast),
    after=["join_inference"],
)
_parse("comprehensions", lambda ast, ctx: comprehension.expand_comprehensions(ast))


# =============================================================================
# Compile stage: the target dialect is known (`ctx.target`).
# =============================================================================

# The expansion a function or operator registered for this target
# (`targets=`), in place of the one it built in the parser. First, so every
# other pass sees the query as it will be.
_compile("function_targets", expand_for_target)
# The ordering of a stage's rows, written on the SELECT that reads them (the
# parser only marks it: `close_stage`). On the finished tree, after every
# parse pass (join inference, `*` per table, the names of calls), so the
# keys are read against the projections the stages end up with. Before
# `window_order`, whose running windows inherit the ordering of the SELECT
# they are in, and before any pass that rewrites a SELECT into a chain of
# CTEs (`alias_reuse`, `spine`), after which it no longer reads the stage.
_compile(
    "carried_order",
    lambda ast, ctx: carried_order.give_carried_orders(ast, ctx),
    after=["function_targets"],
    before=["window_order", "spine", "alias_reuse", "fanout"],
)
# Reads the query's own ORDER BY and projection aliases, so it runs before
# any pass that wraps the query in CTEs.
_compile(
    "window_order",
    lambda ast, ctx: window_order.resolve_running_window_order(ast, ctx),
    before=["spine", "alias_reuse"],
)
# Metric names and `relationship.attribute`; the joins it adds must be
# visible to fanout protection.
_compile(
    "semantic_references",
    lambda ast, ctx: resolve_semantic_references(ast, ctx.compile),
)
# What ASQL spells itself, in the target's SQL: `contains`, `starts with`
# and `ends with`, `max(a, b)`, `matches`, slices. After the metrics are in
# the query, so that one written in a metric is written the same way.
_write(
    "text_matches",
    lambda ast, ctx: text_match.write_text_matches(ast, ctx.target or "", ctx.schema),
    after=["semantic_references"],
)
_write(
    "extremes",
    lambda ast, ctx: scalars.write_extremes(ast, ctx.target or ""),
    after=["semantic_references"],
)
_compile(
    "round_decimals",
    lambda ast, ctx: scalars.write_round_decimals(ast),
    targets=["tsql", "fabric"],
)
_write(
    "left_and_right",
    lambda ast, ctx: scalars.write_first_and_last_characters(ast, ctx.target or ""),
    after=["extremes"],
)
_write(
    "regular_expression_search",
    lambda ast, ctx: scalars.search_with_regular_expressions(ast, ctx.target or ""),
    after=["semantic_references"],
)
_compile(
    "fanout",
    lambda ast, ctx: protect_fanout_aggregates(ast, ctx.compile, ctx),
    after=["semantic_references"],
)
_compile(
    "metric_fanout_check",
    lambda ast, ctx: check_metric_fanout(ast),
    after=["fanout"],
)
# Needs the GROUP BY keys as written, aliases included.
_compile(
    "spine",
    lambda ast, ctx: transform_spine_expressions(ast, ctx.target or "", ctx.compile),
    after=["fanout"],
    before=["group_by_aliases"],
)
_compile(
    "group_by_aliases",
    lambda ast, ctx: group_aliases.strip_group_by_aliases(ast),
)
_compile(
    "unnest_column_alias",
    lambda ast, ctx: unnest.transform_unnest_column_alias(ast),
    targets=["bigquery"],
)
# Date parts, truncations and time zones, as each target writes them.
_write(
    "date_parts",
    lambda ast, ctx: date_parts.write_date_parts(ast, ctx.target or ""),
    after=["semantic_references"],
)
_compile(
    "timezone_source",
    lambda ast, ctx: date_parts.transform_timezone_source(ast),
    targets=["mysql"],
)
_compile(
    "timestamp_literals",
    lambda ast, ctx: date_parts.transform_timestamp_literals(ast),
    targets=["postgres", "redshift"],
)
# Relative dates move to CURRENT_DATE first, so their intervals type as DATE.
_compile(
    "relative_date_comparisons",
    lambda ast, ctx: date_parts.transform_bigquery_relative_date_comparisons(
        ast, ctx.schema, ctx
    ),
    targets=["bigquery"],
)
_compile(
    "calendar_intervals",
    lambda ast, ctx: date_parts.transform_bigquery_calendar_intervals(ast, ctx.schema),
    targets=["bigquery"],
    after=["relative_date_comparisons"],
)
# `days_since`, `months_until`, `datediff(end, start, unit)`: the whole units
# elapsed, in each target's own SQL (see the module).
_write(
    "whole_unit_differences",
    lambda ast, ctx: date_diff.transform_whole_unit_differences(ast, ctx.target or ""),
    after=["semantic_references"],
)
# Snowflake's TRY_CAST takes text only; sqlglot would print a plain CAST.
_compile(
    "snowflake_try_cast",
    lambda ast, ctx: transform_snowflake_try_cast(ast),
    targets=["snowflake"],
)
_compile("arg_max", lambda ast, ctx: transform_arg_max_min(ast, ctx.target or ""))
_compile(
    "try_cast",
    lambda ast, ctx: casts.reject_try_cast(ast, ctx.target or ""),
    targets=targets_with("no_try_cast"),
)
# Flags as REGEXP_REPLACE's fourth argument are DuckDB's and PostgreSQL's.
_compile(
    "regexp_flags",
    lambda ast, ctx: regexp_flags.reject_regexp_flags(ast, ctx.target or ""),
    skip_targets=targets_with("regexp_flags"),
)
# After spine, whose COUNT rewrite must not look like an alias reference.
_compile(
    "alias_reuse",
    lambda ast, ctx: apply_alias_reuse(ast, dialect=ctx.target),
    after=["spine", "group_by_aliases"],
)
# The columns a stage was given only to be sorted by, left out of what each
# SELECT returns: after alias reuse, whose chain of CTEs passes them through
# its `*`s to the SELECT the statement returns; before `column_operators`,
# which lists the columns of a `* EXCLUDE` for a target without one, and
# before the target rewrites that wrap a SELECT (`qualify_paging`).
_compile(
    "carried_order_helpers",
    lambda ast, ctx: carried_order.hide_carried_helpers(ast, ctx),
    after=["carried_order", "alias_reuse", "arg_max", "spine"],
    before=["column_operators", "qualify_paging"],
)
_compile(
    "column_operators",
    lambda ast, ctx: transform_column_operators_for_dialect(
        ast, ctx.target, ctx.compile
    ),
)
# Each target's own spelling of a list comprehension, or an error; after
# the passes that rewrite expressions, which also apply inside one.
_compile(
    "native_comprehensions",
    lambda ast, ctx: comprehension.compile_comprehensions(ast, ctx.target or ""),
)


# For a target without QUALIFY or DISTINCT ON and without `* EXCLUDE`: the
# columns of a `*` beside the row number the target filters on, listed, so
# the number is not returned with them. After the pass that lists the columns
# of a `* EXCLUDE`; before the one that wraps a QUALIFY, which reads them.
_compile(
    "row_number_helper",
    lambda ast, ctx: row_number_helper.list_columns_beside_row_number(
        ast, ctx.target or "", ctx.schema
    ),
    after=["carried_order_helpers", "column_operators", "alias_reuse", "spine"],
    before=["qualify_paging"],
)


# For a target without QUALIFY: what follows a `per ... first by` (order,
# limit, offset) applies to the rows it kept. After every pass that may
# write a QUALIFY or move one into a CTE.
_compile(
    "qualify_paging",
    lambda ast, ctx: qualify.lift_paging_out_of_qualify(
        ast, ctx.target or "", ctx.schema
    ),
    after=["alias_reuse", "column_operators", "arg_max", "spine"],
)


# PostgreSQL wants the DISTINCT ON expressions first in the ORDER BY. After
# every pass that writes an ORDER BY (the carried ones included) or lists
# the columns of a `*`.
_compile(
    "distinct_on_order",
    lambda ast, ctx: distinct_on.order_distinct_on(ast, ctx.schema, ctx.target),
    targets=["postgres"],
    after=["carried_order_helpers", "column_operators", "qualify_paging"],
)


def _reject_expression(ast: exp.Expr, ctx: Context) -> exp.Expr | None:
    """A whole statement that is an expression (`month(d)`, `stash as x`
    with no query before it): sqlglot reads one, and no database runs one.
    Checked where a query is compiled; `sqlglot.parse_one(text, read="asql")`
    still reads an expression."""
    if isinstance(ast, (exp.Condition, exp.Alias, exp.Star)):
        raise ASQLCompilationError.from_code(
            NOT_A_QUERY, node=ast, written=ast.sql(dialect="asql")
        )
    return None


_compile("statement", _reject_expression)


def _strip_comments(ast: exp.Expr, ctx: Context) -> exp.Expr | None:
    if ctx.compile.passthrough_comments:
        return None
    for node in ast.walk():
        if node.comments:
            node.comments = []
    return ast


# Last: earlier passes add comments of their own (transpilation notes).
_compile("strip_comments", _strip_comments)
