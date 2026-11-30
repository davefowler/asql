"""Pipeline steps that are sugar over SQL: `extend`, `per`, `sample`, ...

Each step is a function `(p, query) -> query`: `p` is the parser, positioned
just after the step's keyword, and `query` is the SELECT built so far. The
registrations at the bottom say how each step is staged (see
`asql.core.hooks.StepDef`); the clauses SQL itself has (`where`, `group by`,
joins, ...) are registered in `asql/stdlib/pipeline.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Plugin
from asql.dialect.staging import (
    GROUP_STAGE,
    except_columns,
    is_plain_star_projection,
    unwrap_spine,
)
from asql.expressions import Spine
from asql.functions import SAMPLE_META
from asql.stdlib import grouping

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.steps")


# PER clause: qualify operations (FIRST/LAST) - maps to (reverse_order,)
# FIRST: keep order as-is, LAST: reverse the order
_PER_QUALIFY_OPS: dict[tuple[str, ...], bool] = {
    ("FIRST",): False,  # Don't reverse order
    ("LAST",): True,  # Reverse order for "last"
}


# PER clause: window function operations - maps to (expr_class, default_alias)
_PER_WINDOW_OPS: dict[tuple[str, ...], tuple[type[exp.Func], str]] = {
    ("NUMBER",): (exp.RowNumber, "row_num"),
    ("RANK",): (exp.Rank, "rank"),
    ("DENSE", "RANK"): (exp.DenseRank, "dense_rank"),
    ("DENSE_RANK",): (exp.DenseRank, "dense_rank"),
}


def extend(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse EXTEND clause: extend expr as alias."""
    expressions = p._parse_csv(p._parse_expression)
    if not expressions:
        return query

    # EXTEND adds columns: SELECT *, new_col
    all_exprs = [exp.Star()] + list(expressions)
    return p._build_pipe_cte(
        query=query.select(*all_exprs, append=False, copy=False),
        expressions=[exp.Star()],
    )


def explode(p: ASQLParser, query: exp.Select) -> exp.Select:
    """Parse EXPLODE clause: explode array_expr as alias.

    We parse into a CROSS JOIN UNNEST(...) AS alias. Dialect-specific differences
    (e.g. Snowflake FLATTEN) are handled in the compiler stage.
    """
    array_expr = p._parse_unary()
    if not array_expr:
        p.raise_error("Expected expression after 'explode'")
        return query

    if not p._match(TokenType.ALIAS):  # AS
        p.raise_error("Expected 'as' after explode expression")

    alias = p._parse_id_var()
    if alias is None:
        p.raise_error("Expected alias name after 'explode ... as'")
        return query

    unnest = exp.Unnest(
        expressions=[array_expr],
        alias=exp.TableAlias(this=exp.to_identifier(alias.name)),
    )

    return query.join(unnest, join_type="CROSS", copy=False)


def per(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse PER command for window operations.

    Syntax:
    - per <partition_cols> first by <order_expr>  → QUALIFY ROW_NUMBER()=1
    - per <partition_cols> last by <order_expr>   → QUALIFY ROW_NUMBER()=1 (reversed order)
    - per <partition_cols> number by <order_expr> [as alias] → add ROW_NUMBER() to SELECT
    - per <partition_cols> rank by <order_expr> [as alias]   → add RANK() to SELECT
    - per <partition_cols> dense rank by <order_expr> [as alias] → add DENSE_RANK() to SELECT
    """
    # Parse partition columns (comma-separated)
    partition_cols: list[exp.Expr] = []
    while True:
        col = p._parse_column()
        if col:
            partition_cols.append(col)
        if not p._match(TokenType.COMMA):
            break

    if not partition_cols:
        p.raise_error("Expected partition columns after PER")
        return query

    # Check for operation type: first/last/number/rank/dense rank
    # Use dict lookups instead of elif chains (SQLGlot idiomatic pattern)

    # Check FIRST token type first (it has a dedicated TokenType)
    if p._match(TokenType.FIRST):
        return _per_qualify(
            p, t.cast(exp.Select, query), partition_cols, reverse_order=False
        )

    # Check qualify operations (FIRST, LAST)
    for tokens, reverse_order in _PER_QUALIFY_OPS.items():
        if p._match_text_seq(*tokens):
            return _per_qualify(
                p, t.cast(exp.Select, query), partition_cols, reverse_order
            )

    # Check window operations (NUMBER, RANK, DENSE RANK)
    for tokens, (expr_class, default_alias) in _PER_WINDOW_OPS.items():
        if p._match_text_seq(*tokens):
            return _per_window(p, query, partition_cols, expr_class, default_alias)

    p.raise_error(
        "Expected FIRST, LAST, NUMBER, RANK, or DENSE RANK after partition columns"
    )
    return query


def _per_qualify(
    p: ASQLParser,
    query: exp.Select,
    partition_cols: list[exp.Expr],
    reverse_order: bool,
) -> exp.Query:
    """Handle PER ... FIRST/LAST BY ... → QUALIFY ROW_NUMBER() = 1."""
    if not p._match_text_seq("BY"):
        p.raise_error("Expected BY after FIRST/LAST")
        return query
    order_expr, order_desc = _order_column(p)
    if reverse_order:
        order_desc = not order_desc
    return _keep_first_row(p, query, partition_cols, order_expr, order_desc)


def _per_window(
    p: ASQLParser,
    query: exp.Query,
    partition_cols: list[exp.Expr],
    expr_class: type[exp.Func],
    default_alias: str,
) -> exp.Query:
    """Handle PER ... NUMBER/RANK/DENSE RANK BY ... → add window function to SELECT."""
    if not p._match_text_seq("BY"):
        p.raise_error(f"Expected BY after {default_alias.upper()}")
        return query
    order_expr, order_desc = _order_column(p)
    alias = _alias_after_as(p)
    return _add_window(
        p,
        query,
        expr_class,
        partition_cols,
        order_expr,
        order_desc,
        alias or default_alias,
    )


def _order_column(p: ASQLParser) -> tuple[exp.Expr, bool]:
    """Parse order column with optional - prefix for DESC."""
    order_desc = False
    if p._match(TokenType.DASH):
        order_desc = True
    order_expr = p._parse_column() or exp.Null()
    return order_expr, order_desc


def _alias_after_as(p: ASQLParser) -> str | None:
    """Parse optional AS alias."""
    if p._match(TokenType.ALIAS):
        alias_expr = p._parse_id_var()
        return alias_expr.this if alias_expr else None
    return None


def _keep_first_row(
    p: ASQLParser,
    query: exp.Query,
    partition_cols: list[exp.Expr],
    order_expr: exp.Expr,
    order_desc: bool,
) -> exp.Query:
    """Add QUALIFY ROW_NUMBER() OVER (...) = 1 to query."""
    # Build window: ROW_NUMBER() OVER (PARTITION BY ... ORDER BY ...)
    order = exp.Ordered(this=order_expr, desc=order_desc)
    row_num = exp.Window(
        this=exp.RowNumber(),
        partition_by=partition_cols,
        order=exp.Order(expressions=[order]),
    )

    # QUALIFY ROW_NUMBER() = 1
    qualify_cond = exp.EQ(this=row_num, expression=exp.Literal.number(1))

    assert isinstance(query, exp.Select)
    return query.qualify(qualify_cond, copy=False)


def _add_window(
    p: ASQLParser,
    query: exp.Query,
    window_func: type[exp.Func],
    partition_cols: list[exp.Expr],
    order_expr: exp.Expr,
    order_desc: bool,
    alias: str,
) -> exp.Query:
    """Add a window function to the SELECT list."""
    # Build window: func() OVER (PARTITION BY ... ORDER BY ...)
    order = exp.Ordered(this=order_expr, desc=order_desc)
    window = exp.Window(
        this=window_func(),
        partition_by=partition_cols,
        order=exp.Order(expressions=[order]),
    )

    # Add as aliased column to SELECT
    aliased = exp.Alias(this=window, alias=exp.to_identifier(alias))

    return query.select(aliased, append=True, copy=False)


def _rank_step(
    p: ASQLParser, query: exp.Query, window_func: type[exp.Func], default_alias: str
) -> exp.Query | None:
    """Parse standalone ranking: number by <col> [as alias] or rank by <col> [as alias].

    Only triggers if followed by BY. Otherwise returns None to fall through
    to standard function parsing (e.g., rank() over (...)).
    """
    if not p._match_text_seq("BY"):
        return None

    order_expr, order_desc = _order_column(p)
    alias = _alias_after_as(p)

    # Build window: func() OVER (ORDER BY ...)
    order = exp.Ordered(this=order_expr, desc=order_desc)
    window = exp.Window(this=window_func(), order=exp.Order(expressions=[order]))

    # Add as aliased column to SELECT
    aliased = exp.Alias(this=window, alias=exp.to_identifier(alias or default_alias))

    return query.select(aliased, append=True, copy=False)


def dense_rank(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse dense rank by <col> [as alias] (handles the space in 'dense rank')."""
    if not p._match_text_seq("RANK"):
        p.raise_error("Expected RANK after DENSE")
        return query
    result = _rank_step(p, query, exp.DenseRank, "dense_rank")
    return result if result is not None else query


def deduplicate(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse deduplicate by <cols> order by <col>.

    This is syntactic sugar for: per <cols> first by <col>
    """
    if not p._match_text_seq("BY"):
        p.raise_error("Expected BY after DEDUPLICATE")
        return query

    # Parse partition columns
    partition_cols: list[exp.Expr] = []
    while True:
        col = p._parse_column()
        if col:
            partition_cols.append(col)
        if not p._match(TokenType.COMMA):
            break

    if not partition_cols:
        p.raise_error("Expected columns after DEDUPLICATE BY")
        return query

    # Expect ORDER BY
    if not p._match(TokenType.ORDER_BY) and not p._match_text_seq("ORDER", "BY"):
        p.raise_error("DEDUPLICATE BY requires ORDER BY clause")
        return query

    # Parse order expression with optional - prefix
    order_expr, order_desc = _order_column(p)

    # Same as: per <cols> first by <order_col>
    return _keep_first_row(p, query, partition_cols, order_expr, order_desc)


def spine_by(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse spine by <columns> (aggregations).

    Syntax:
        spine by month(created_at) (sum(amount))
        spine by month(date), year(date) (sum(amount), count(*))

    This is like GROUP BY but wraps each column in Spine() to mark it
    for gap-filling transformation.

    Returns a query with GROUP BY containing Spine-wrapped columns.
    """
    if not p._match_text_seq("BY"):
        p.raise_error("Expected BY after SPINE")
        return query

    # Parse comma-separated columns (each will be wrapped in Spine)
    # Use same logic as _parse_asql_group_by but wrap in Spine
    columns: list[exp.Expr] = []

    while True:
        # Check if this is start of aggregate block
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            break

        # Parse spine term (like group-by term)
        expr = grouping.group_by_term(p)
        if not expr:
            break

        # Wrap in Spine; `quarter(d) as quarter` keeps the alias outside the
        # Spine so every later stage (and the visual form) sees a normal
        # aliased key.
        if isinstance(expr, exp.Alias):
            columns.append(
                exp.Alias(this=Spine(this=expr.this), alias=expr.args["alias"])
            )
        else:
            columns.append(Spine(this=expr))

        # After parsing expression, check for aggregate block
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            break

        # Check for comma vs end
        if not p._match(TokenType.COMMA):
            break

    if not columns:
        p.raise_error("Expected column expression after SPINE BY")
        return query

    # Set GROUP BY with Spine-wrapped columns
    query.set("group", exp.Group(expressions=columns))
    query.meta[GROUP_STAGE] = "bare"

    # Parse optional aggregations in parens: (sum(amount), count(*))
    if p._match(TokenType.L_PAREN):
        query.meta[GROUP_STAGE] = "block"
        aggs = grouping.aggregate_block_items(p)
        if not p._match(TokenType.R_PAREN):
            p.raise_error("Expected ) to close aggregate block")

        # Replace SELECT * with spine columns + aggs; the projection selects
        # the key itself (aliased as written), spine() only marks GROUP BY.
        new_select = [unwrap_spine(spine_col).copy() for spine_col in columns]
        new_select.extend(aggs)
        query.select(*new_select, append=False, copy=False)

    return query


def except_(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse EXCEPT column operator."""
    # EXCEPT col1, col2 - exclude columns
    columns = p._parse_csv(p._parse_column)
    if not columns:
        p.raise_error("Expected one or more column names after `except`")

    # In maintainer-style dialects, prefer mutating the query projection in-place
    # rather than wrapping in synthetic CTEs unless semantics require it.
    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    existing_names = {
        (c.table, c.name) for c in existing if isinstance(c, exp.Column) and c.name
    }
    new_names = {
        (c.table, c.name) for c in columns if isinstance(c, exp.Column) and c.name
    }
    star.set("except_", except_columns(existing_names | new_names))

    query.set("expressions", expressions)
    return query


def rename(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse RENAME column operator."""
    # Syntax:
    #   rename old as new
    #   rename old as new, old2 as new2
    rename_pairs: list[tuple[exp.Column, exp.Expr]] = []

    while True:
        old = p._parse_column()
        if not old or not isinstance(old, exp.Column):
            p.raise_error("Expected column name after RENAME")
            return query

        if not p._match(TokenType.ALIAS) and not p._match_text_seq("AS"):
            p.raise_error("Expected AS in RENAME mapping")
            return query

        new = p._parse_id_var()
        if not new:
            p.raise_error("Expected new column name after AS in RENAME mapping")
            return query

        rename_pairs.append((old, new))

        if not p._match(TokenType.COMMA):
            break

    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    existing_names = {
        (c.table, c.name) for c in existing if isinstance(c, exp.Column) and c.name
    }

    # Renames must exclude the original columns to avoid duplicates
    rename_old_names = {(old.table, old.name) for old, _ in rename_pairs}
    star.set("except_", except_columns(existing_names | rename_old_names))

    expressions.extend(
        exp.Alias(this=old.copy(), alias=new) for old, new in rename_pairs
    )
    query.set("expressions", expressions)
    return query


def replace(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse REPLACE column operator."""
    # Syntax:
    #   replace col with expr
    #   replace col with expr, col2 with expr2
    replace_pairs: list[tuple[exp.Column, exp.Expr]] = []

    while True:
        col = p._parse_column()
        if not col or not isinstance(col, exp.Column):
            p.raise_error("Expected column name after REPLACE")
            return query

        if not p._match_text_seq("WITH"):
            p.raise_error("Expected WITH in REPLACE clause")
            return query

        expr = p._parse_assignment()
        if not expr:
            p.raise_error("Expected expression after WITH in REPLACE clause")
            return query

        replace_pairs.append((col, expr))

        if not p._match(TokenType.COMMA):
            break

    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    existing_names = {
        (c.table, c.name) for c in existing if isinstance(c, exp.Column) and c.name
    }

    exclude_names = {(col.table, col.name) for col, _ in replace_pairs}
    star.set("except_", except_columns(existing_names | exclude_names))

    expressions.extend(
        exp.Alias(this=expr, alias=exp.to_identifier(col.name))
        for col, expr in replace_pairs
    )
    query.set("expressions", expressions)
    return query


# What a sample must not be merged into: it samples the rows these produce.
_SAMPLE_READS = ("group", "order", "qualify", "distinct", "limit", "offset")


def sample(p: ASQLParser, query: exp.Select) -> exp.Query:
    """Sample the rows of the query so far.

    - `sample N`: N random rows (ORDER BY RANDOM() LIMIT N)
    - `sample N%`: each row with that probability (TABLESAMPLE BERNOULLI)
    - `sample N per col`: N random rows of each `col`
    """
    if not p._match(TokenType.NUMBER):
        p.raise_error("Expected number after SAMPLE")

    assert p._prev is not None  # _match(NUMBER) returned True: token consumed
    n = exp.Literal.number(p._prev.text)
    percent = p._match(TokenType.MOD)

    # `order by a sample 2` samples the ordered rows: on the same SELECT the
    # random order would be appended to the ORDER BY, and a percentage would
    # sample the table before the grouping or the join.
    if (
        any(query.args.get(clause) for clause in _SAMPLE_READS)
        or not is_plain_star_projection(query)
        or (percent and query.args.get("joins"))
    ):
        query = t.cast(exp.Select, p._build_pipe_cte(query, [exp.Star()]))

    if percent:
        # A filter and a per-row sample commute, so the table is sampled in
        # place when the query is only `from t [where ...]`.
        query.args["from_"].this.set(
            "sample", exp.TableSample(method="BERNOULLI", percent=n)
        )
        return query

    # sample N per col (stratified)
    if p._match_text_seq("PER"):
        partition_col = p._parse_column()
        if not partition_col:
            p.raise_error("Expected column after SAMPLE <n> PER")
            return query

        rand = exp.Rand()
        window = exp.Window(
            this=exp.RowNumber(),
            partition_by=exp.Partition(expressions=[partition_col]),
            order=exp.Order(expressions=[exp.Ordered(this=rand)]),
        )
        condition = exp.LTE(this=window, expression=n)
        sampled_query = query.qualify(condition, copy=False)
        sampled_query.meta[SAMPLE_META] = {
            "size": n.this,
            "per": partition_col.copy(),
        }
        return p._build_pipe_cte(query=sampled_query, expressions=[exp.Star()])

    # sample N
    rand = exp.Rand()
    sampled_query = query.order_by(
        exp.Order(expressions=[exp.Ordered(this=rand)]), copy=False
    ).limit(n, copy=False)
    sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": None}
    return p._build_pipe_cte(query=sampled_query, expressions=[exp.Star()])


def recurse(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse recurse(fk_column [, max_depth]) for recursive CTEs.

    Syntax:
        from employees where id = 1 recurse(manager_id)
        from employees where id = 1 recurse(manager_id, 5)

    Generates a WITH RECURSIVE CTE for hierarchical traversal.
    """
    # Expect ( after RECURSE
    if not p._match(TokenType.L_PAREN):
        p.raise_error("Expected ( after RECURSE")
        return query

    # Parse FK column
    fk_column = p._parse_column()
    if not fk_column:
        p.raise_error("Expected FK column name in RECURSE")
        return query

    fk_col_name = fk_column.name

    # Optional max depth
    max_depth = 100  # Default
    if p._match(TokenType.COMMA):
        if p._match(TokenType.NUMBER, advance=False):
            assert (
                p._curr is not None
            )  # _match(advance=False) matched: _curr is the token
            max_depth = int(p._curr.text)
            p._advance()

    if not p._match(TokenType.R_PAREN):
        p.raise_error("Expected ) after RECURSE arguments")
        return query

    # Extract table name and WHERE condition from the query
    from_clause = query.find(exp.From)
    if not from_clause:
        p.raise_error("RECURSE requires a FROM clause")
        return query

    table_expr = from_clause.this
    if isinstance(table_expr, exp.Table):
        table_name = table_expr.name
    else:
        p.raise_error("RECURSE requires a simple table name")
        return query

    # Get the WHERE condition (anchor) - use AST directly
    where_clause = query.find(exp.Where)
    anchor_condition = (
        where_clause.this.copy()
        if where_clause
        else exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1))
    )

    cte_name = f"_recurse_{table_name}"
    table_alias = table_name[0].lower()

    # Build anchor query using AST: SELECT *, 1 AS _level FROM table WHERE ...
    anchor_query = (
        exp.select(exp.Star(), exp.Alias(this=exp.Literal.number(1), alias="_level"))
        .from_(table_name, copy=False)
        .where(anchor_condition, copy=False)
    )

    # Build recursive query using AST
    recursive_query = (
        exp.select(
            exp.Column(this=exp.Star(), table=table_alias),
            exp.Add(
                this=exp.Column(this=exp.to_identifier("_level"), table=cte_name),
                expression=exp.Literal.number(1),
            ),
        )
        .from_(
            exp.Table(
                this=exp.to_identifier(table_name),
                alias=exp.TableAlias(this=exp.to_identifier(table_alias)),
            ),
            copy=False,
        )
        .join(
            cte_name,
            on=exp.EQ(
                this=exp.Column(this=exp.to_identifier(fk_col_name), table=table_alias),
                expression=exp.Column(this=exp.to_identifier("id"), table=cte_name),
            ),
            copy=False,
        )
        .where(
            exp.LT(
                this=exp.Column(this=exp.to_identifier("_level"), table=cte_name),
                expression=exp.Literal.number(max_depth),
            ),
            copy=False,
        )
    )

    # Combine with UNION ALL
    cte_body = exp.Union(this=anchor_query, expression=recursive_query, distinct=False)
    cte_expr = exp.CTE(
        this=cte_body, alias=exp.TableAlias(this=exp.to_identifier(cte_name))
    )

    # Final query: SELECT * FROM cte_name
    new_query = exp.select("*").from_(cte_name, copy=False)
    new_query.set("with_", exp.With(expressions=[cte_expr], recursive=True))

    return new_query


# =============================================================================
# Registrations
# =============================================================================

plugin.step("EXTEND")(extend)
plugin.step("EXPLODE")(explode)

# Column operators adjust the projection in place, so they may follow a limit
# and may trail a SELECT-first query.
plugin.step("EXCEPT", token=TokenType.EXCEPT, after_limit=True, trailing=True)(except_)
plugin.step("RENAME", after_limit=True, trailing=True)(rename)
plugin.step("REPLACE", after_limit=True, trailing=True)(replace)

plugin.step("SAMPLE", reads_output=False)(sample)

plugin.step("PER")(per)
plugin.step("NUMBER")(lambda p, query: _rank_step(p, query, exp.RowNumber, "row_num"))
plugin.step("RANK")(lambda p, query: _rank_step(p, query, exp.Rank, "rank"))
plugin.step("DENSE")(dense_rank)
plugin.step("DEDUPLICATE")(deduplicate)

plugin.step("RECURSE", reads_output=False)(recurse)
# spine by month(date) ( aggregates ): group by, with gaps filled
plugin.step("SPINE")(spine_by)
