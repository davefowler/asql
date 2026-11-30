"""ASQL transpile function - the main entry point for ASQL → SQL conversion.

This module provides asql.transpile() which handles the full ASQL pipeline:
1. Parse with ASQL dialect (runs parser-stage transforms)
2. Apply dialect-aware transforms (spine, alias_reuse, column_operators, list_comprehension)
3. Generate SQL for target dialect

For non-ASQL input dialects, this is a passthrough to sqlglot.transpile().
"""

from __future__ import annotations

import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

if t.TYPE_CHECKING:
    from asql.config import CompileSettings
    from asql.schema import Schema


def transpile(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    **kwargs: t.Any,
) -> list[str]:
    """Transpile SQL with full ASQL transform support.

    For ASQL/VisualASQL input: applies dialect-aware transforms between parse and generate.
    For other inputs: passthrough to sqlglot.transpile().

    Args:
        sql: SQL string to transpile
        read: Source dialect (default: "asql")
        write: Target dialect (default: "duckdb")
        pretty: Format output with indentation
        schema: Schema dict or Schema object for column operators, joins, etc.
        **kwargs: Passed to ASQL dialect constructor (e.g., week_start, infer_join_keys)

    Returns:
        List of SQL strings (usually one element)

    Notes:
        - Inline SET statements (e.g., "SET week_start = monday;") only affect
          the current transpile() call, NOT subsequent calls.
        - When passing a pre-built dialect instance, the schema is NOT mutated;
          a copy of settings is made internally if schema is provided separately.
        - Each transpile() call is stateless - no settings persist between calls.

    Example:
        >>> import asql
        >>> asql.transpile("from users where active", write="postgres")[0]
        'SELECT * FROM users WHERE active'

        >>> asql.transpile("from orders spine by month(date) (sum(amount))", write="snowflake")[0]
        'WITH date_spine AS (...) SELECT ...'
    """
    from asql.dialect import ASQL
    from asql.schema import Schema

    # Non-ASQL: passthrough to sqlglot (forward all parameters)
    if not _reads_asql(read):
        return sqlglot.transpile(sql, read=read, write=write, pretty=pretty, **kwargs)

    # Every stage (parser transforms included) expects a Schema, never a dict.
    if isinstance(schema, dict):
        schema = Schema.from_dict(schema)

    # Always a fresh instance: inline SET statements mutate the dialect the
    # parser runs with, and the compile stage reads its settings back. A
    # caller's instance is copied so neither SET nor `schema` leaks into it.
    asql_dialect: Dialect
    if isinstance(read, Dialect):
        settings = dict(read.settings)
        if schema:
            settings["schema"] = schema
        asql_dialect = type(read)(**settings)
    else:
        if schema:
            kwargs["schema"] = schema
        dialect_class = read if isinstance(read, type) else ASQL
        asql_dialect = dialect_class(**kwargs)

    # Parse with ASQL (runs parser-stage transforms)
    asts = sqlglot.parse(sql, dialect=asql_dialect)

    results = []
    write_name = _get_dialect_name(write) or "duckdb"

    # Check if we should strip comments (from kwargs or dialect settings)
    passthrough_comments = True
    if "passthrough_comments" in kwargs:
        passthrough_comments = kwargs.get("passthrough_comments", True)
    elif asql_dialect.settings:
        passthrough_comments = asql_dialect.settings.get("passthrough_comments", True)

    for ast in asts:
        if ast is None:
            continue

        # Apply dialect-aware transforms
        ast = _apply_dialect_transforms(ast, write_name, schema, asql_dialect)

        # Strip comments if passthrough_comments is False
        if not passthrough_comments:
            ast = _strip_comments(ast)

        # Generate output
        results.append(ast.sql(dialect=write, pretty=pretty))

    return results


def transpile_one(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    **kwargs: t.Any,
) -> str:
    """Transpile a single SQL statement. Convenience wrapper around transpile().

    Raises:
        ValueError: If input contains multiple statements
    """
    results = transpile(
        sql, read=read, write=write, pretty=pretty, schema=schema, **kwargs
    )
    if len(results) != 1:
        raise ValueError(f"Expected 1 statement, got {len(results)}")
    return results[0]


def _apply_dialect_transforms(
    ast: exp.Expr,
    dialect: str,
    schema: Schema | None,
    asql_dialect: t.Any,
) -> exp.Expr:
    """Apply transforms that need to know the output dialect.

    These transforms run AFTER parsing but BEFORE SQL generation.
    They need to know the target dialect to emit correct SQL patterns.

    Transform order, and why each edge holds:
    0.5. Concrete ORDER BY for running/rolling window helpers (reads the
         query's own ORDER BY and projection aliases, before any CTE chain
         renames them)
    0.75. Semantic references (metric names, relationship.attribute → joins);
          before fanout so the joins it adds are visible to that pass
    1. Fanout protection (optional many-side pre-aggregation rewrite)
    2. Spine transform (exp.Spine → gap-filling CTEs); needs the GROUP BY
       keys as written, aliases included, so it runs before the alias strip
    2.25. Strip GROUP BY aliases (ASQL syntax cleanup → valid SQL)
    2.5. Dialect spellings of date extraction
    3. Alias reuse (same-row refs → CTE chain for non-DuckDB); after spine,
       whose COUNT rewrite must not look like an alias reference
    4. Column operators (* EXCEPT → explicit columns for unsupported dialects)
    5. List comprehension ([x FOR x] → ARRAY(SELECT) for non-DuckDB)
    """
    from asql.compiler.arg_max import transform_arg_max_min
    from asql.compiler.metrics import (
        check_metric_fanout,
        resolve_semantic_references,
    )
    from asql.config import CompileSettings

    if schema is None:
        schema = _get_setting(asql_dialect, "schema", None)

    settings = CompileSettings(
        schema=schema,
        fanout_protection=_get_setting(asql_dialect, "fanout_protection", True),
        include_transpilation_comments=_get_setting(
            asql_dialect, "include_transpilation_comments", True
        ),
        passthrough_comments=_get_setting(asql_dialect, "passthrough_comments", True),
    )

    # 0.5. Give running/rolling window helpers a concrete ORDER BY
    ast = _resolve_running_window_order(ast)

    # 0.75. Metric names and relationship.attribute from the semantic graph;
    # runs before fanout so the joins it adds are visible to that pass
    ast = resolve_semantic_references(ast, settings)

    # 1. Fanout protection (optional many-side pre-aggregation)
    ast = _transform_fanout(ast, settings)
    check_metric_fanout(ast)

    # 2. Spine transform (process exp.Spine nodes)
    ast = _transform_spine(ast, dialect, settings)

    # 2.25. Strip aliases from GROUP BY (ASQL allows, SQL doesn't)
    ast = _strip_group_by_aliases(ast)

    # 2.5. Dialect spellings of date extraction, and of ARG_MAX/ARG_MIN
    ast = _transform_date_parts(ast, dialect, schema)
    ast = transform_arg_max_min(ast, dialect)

    # 3. Alias reuse (DuckDB supports native, others need CTEs)
    ast = _transform_alias_reuse(ast, dialect)

    # 4. Column operators (expand EXCEPT for unsupported dialects)
    ast = _transform_column_operators(ast, dialect, settings)

    # 5. List comprehension (DuckDB native, others need ARRAY(SELECT))
    ast = _transform_list_comprehension(ast, dialect)

    return ast


def _strip_group_by_aliases(ast: exp.Expr) -> exp.Expr:
    """Convert GROUP BY aliases to alias references.

    ASQL allows: group by month(date) as cohort (count(*))
    SQL standard: GROUP BY cohort (reference the SELECT alias)

    This transform converts GROUP BY Alias(expr, name) to GROUP BY name,
    which is supported by all major SQL dialects.
    """
    for select in ast.find_all(exp.Select):
        group = select.find(exp.Group)
        if not group:
            continue

        # `coalesce(region, 'unknown') as region`: GROUP BY region would bind
        # to the input column on most engines, so such keys keep their
        # expression. Any other column name mentioned in the SELECT counts.
        referenced = {
            column.name
            for expression in select.expressions
            for column in expression.find_all(exp.Column)
        }
        new_exprs = []
        for group_expr in group.expressions:
            if isinstance(group_expr, exp.Alias):
                alias_name = group_expr.alias
                if alias_name in referenced:
                    new_exprs.append(group_expr.this.copy())
                else:
                    # Convert to alias reference: GROUP BY cohort
                    new_exprs.append(exp.Column(this=exp.to_identifier(alias_name)))
            else:
                new_exprs.append(group_expr)

        group.set("expressions", new_exprs)

    return ast


def _is_bare_frame_helper(node: exp.Expr) -> bool:
    """The exact window a running_*/rolling_* helper emits: a ROWS/RANGE frame with
    no ORDER BY and no PARTITION BY (see functions.py).

    Used to spot the inner helper when the parser has wrapped it in an explicit
    ``over (...)``; distinct from _frame_needs_order, which is the broader "any framed
    window still missing its ordering" test applied after that wrapper is merged.
    """
    return _frame_needs_order(node) and not node.args.get("partition_by")


def _frame_needs_order(node: exp.Expr) -> bool:
    """A window carrying a ROWS/RANGE frame but no ORDER BY.

    Such a frame accumulates over the engine's arbitrary physical row order — with or
    without a PARTITION BY — so the value is meaningless until it gets an ordering.
    """
    return (
        isinstance(node, exp.Window)
        and node.args.get("spec") is not None
        and node.args.get("order") is None
    )


def _resolve_running_window_order(ast: exp.Expr) -> exp.Expr:
    """Give running/rolling window helpers a concrete ORDER BY.

    running_avg(x) etc. compile to a frame-only window (ROWS frame, no ORDER BY).
    Two situations are fixed here:

    - Explicit ``over (...)``: the parser wraps the frame window in an OUTER window
      that carries the partition/order, yielding an invalid nested ``OVER``. Merge the
      outer partition/order into the frame window and drop the wrapper.
    - Bare helper: inherit the enclosing query's ``ORDER BY`` so the running value
      accumulates in the same order the query returns rows. With no ``ORDER BY`` a
      running total is undefined, so raise instead of emitting a wrong-but-plausible
      number.
    """
    from asql.errors import ASQLCompilationError

    # Pass 1: collapse `<frame window> OVER (partition/order)` into one window.
    for outer in list(ast.find_all(exp.Window)):
        if outer.args.get("spec") is not None:
            continue
        inner = outer.this
        core = inner.this if isinstance(inner, exp.Coalesce) else inner
        if not _is_bare_frame_helper(core):
            continue
        if outer.args.get("partition_by"):
            core.set("partition_by", [p.copy() for p in outer.args["partition_by"]])
        if outer.args.get("order") is not None:
            core.set("order", outer.args["order"].copy())
        outer.replace(inner)

    # Pass 1.5: prior()/next() are LAG/LEAD, which only exist as window
    # functions; give them the query's ordering (or an explicit `over`).
    for shift in list(ast.find_all(exp.Lag, exp.Lead)):
        if isinstance(shift.parent, exp.Window):
            continue
        select = shift.find_ancestor(exp.Select)
        order = select.args.get("order") if select else None
        if order is None or select is None:
            name = "prior" if isinstance(shift, exp.Lag) else "next"
            raise ASQLCompilationError(
                f"{name}() needs an ordering: add `order by` to the query, or "
                "write an explicit `over (order by ...)`"
            )
        window = exp.Window(this=shift.copy())
        window.set("order", _order_without_aliases(order, select, window))
        shift.replace(window)

    # Pass 2: inherit the query ORDER BY into any framed window still missing one.
    # After Pass 1 merges an explicit `over (partition by ...)`, the frame window may
    # now carry a partition but still no order — it must not slip through here.
    for win in list(ast.find_all(exp.Window)):
        if not _frame_needs_order(win):
            continue
        select = win.find_ancestor(exp.Select)
        order = select.args.get("order") if select else None
        if order is None or select is None:
            raise ASQLCompilationError(
                "a framed window (e.g. running_avg / rolling_avg) needs an ordering — "
                "add `order by` to the query, or write an explicit `over (order by ...)`"
            )
        win.set("order", _order_without_aliases(order, select, win))

    return ast


def _order_without_aliases(
    order: exp.Order, select: exp.Select, window: exp.Window
) -> exp.Order:
    """A copy of the query ORDER BY with projection aliases replaced by their
    expressions: inside OVER (...) an output alias is not yet defined."""
    from asql.errors import ASQLCompilationError

    aliases = {e.alias: e.this for e in select.expressions if isinstance(e, exp.Alias)}
    own = window.find_ancestor(exp.Alias)
    own_name = own.alias if own is not None and own.parent is select else None
    copied = order.copy()
    for column in list(copied.find_all(exp.Column)):
        if column.table or column.name not in aliases:
            continue
        if column.name == own_name:
            raise ASQLCompilationError(
                f"`order by {column.name}` orders the query by the running window "
                f"`{column.name}` itself; order by the column it accumulates over, "
                "or write an explicit `over (order by ...)`"
            )
        column.replace(aliases[column.name].copy())
    return copied


def _transform_spine(
    ast: exp.Expr,
    dialect: str,
    settings: CompileSettings,
) -> exp.Expr:
    """Transform exp.Spine nodes into gap-filling CTEs.

    Finds Spine() expressions in GROUP BY and generates:
    - Date spine CTE with generate_series (for date truncation columns)
    - Categorical spine CTE with DISTINCT (for other columns)
    - LEFT JOIN to ensure all values appear
    """
    from asql.compiler.spine import transform_spine_expressions
    from asql.expressions import Spine

    # Check if there are any Spine expressions
    has_spine = any(isinstance(node, Spine) for node in ast.walk())
    if not has_spine:
        return ast

    return transform_spine_expressions(ast, dialect, settings)


def _transform_date_parts(
    ast: exp.Expr, dialect: str, schema: Schema | None
) -> exp.Expr:
    from asql.compiler.date_parts import (
        transform_bigquery_calendar_intervals,
        transform_bigquery_relative_date_comparisons,
        transform_day_of_year,
        transform_timestamp_literals,
        transform_timezone_source,
    )

    ast = transform_timezone_source(transform_day_of_year(ast, dialect), dialect)
    ast = transform_timestamp_literals(ast, dialect)
    # Relative dates move to CURRENT_DATE first, so their intervals type as DATE.
    ast = transform_bigquery_relative_date_comparisons(ast, dialect, schema)
    return transform_bigquery_calendar_intervals(ast, dialect, schema)


def _transform_fanout(
    ast: exp.Expr,
    settings: CompileSettings,
) -> exp.Expr:
    """Protect supported grouped join queries from additive fanout."""
    from asql.compiler.fanout import protect_fanout_aggregates

    return protect_fanout_aggregates(ast, settings)


def _transform_alias_reuse(
    ast: exp.Expr,
    dialect: str,
) -> exp.Expr:
    """Transform alias reuse into CTE chains for non-DuckDB dialects.

    DuckDB supports native alias reuse: SELECT a+1 AS b, b+1 AS c
    Other dialects need CTE chains to achieve the same effect.
    """
    from asql.compiler.alias_reuse import apply_alias_reuse

    return apply_alias_reuse(ast, dialect=dialect)


def _transform_column_operators(
    ast: exp.Expr,
    dialect: str,
    settings: CompileSettings,
) -> exp.Expr:
    """Transform column operators for unsupported dialects.

    Expands * EXCEPT(col) to explicit column list for dialects
    that don't support the EXCEPT syntax (requires schema).
    """
    from asql.compiler.column_operators import transform_column_operators_for_dialect

    return transform_column_operators_for_dialect(ast, dialect, settings)


def _transform_list_comprehension(
    ast: exp.Expr,
    dialect: str,
) -> exp.Expr:
    """Transform list comprehensions for the target dialect.

    The parser expands `[x FOR x IN arr IF c]` to the portable
    ARRAY(SELECT x FROM UNNEST(arr) AS x WHERE c) and keeps the written
    comprehension in meta; DuckDB, which has the native form, gets it back.
    """
    from asql.functions import COMPREHENSION_META

    if dialect.lower() != "duckdb":
        return ast
    for node in list(ast.find_all(exp.Array)):
        comprehension = node.meta.get(COMPREHENSION_META)
        if comprehension is not None:
            node.set("expressions", [comprehension.copy()])
    return ast


def _strip_comments(ast: exp.Expr) -> exp.Expr:
    """Strip all comments from the AST.

    Used when passthrough_comments=False to remove source comments.
    """
    for node in ast.walk():
        if hasattr(node, "comments") and node.comments:
            node.comments = []
    return ast


_ASQL_NAMES = frozenset({"asql", "visual_asql", "visualasql"})


def _reads_asql(read: str | Dialect | type[Dialect] | None) -> bool:
    """Whether `read` is ASQL: by registered name, or any dialect that parses
    with ASQLParser (so a subclass of ASQL counts whatever it is called)."""
    from asql.dialect.parser import ASQLParser

    if isinstance(read, str):
        return read.lower() in _ASQL_NAMES
    dialect_class = read if isinstance(read, type) else type(read)
    parser_class = getattr(dialect_class, "parser_class", None)
    return isinstance(parser_class, type) and issubclass(parser_class, ASQLParser)


def _get_dialect_name(dialect: str | Dialect | type[Dialect] | None) -> str:
    """Lowercase name of a target dialect given by name, class or instance."""
    if dialect is None:
        return ""
    if isinstance(dialect, str):
        return dialect.lower()
    dialect_class = dialect if isinstance(dialect, type) else type(dialect)
    return dialect_class.__name__.lower()


def _get_setting(dialect: t.Any, key: str, default: t.Any) -> t.Any:
    if hasattr(dialect, "settings") and dialect.settings:
        return dialect.settings.get(key, default)
    return default
