"""`group by` and its aggregate block.

    from orders group by region (sum(amount) as revenue, # as orders)

The keys are parsed one term at a time, because a parenthesis after the last
key opens the aggregate block and is not a function call. Inside the block
`first(x order by k)` is an aggregate (ARG_MIN), not a window.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import Token, TokenType

from asql.dialect.staging import GROUP_STAGE, unwrap_spine

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser


def group_by(p: ASQLParser, query: exp.Select) -> exp.Select:
    """Parse GROUP BY with optional aggregate block: group by X (agg1, agg2).

    Note: GROUP BY is tokenized as a single token, so BY is already consumed.

    Syntax options:
    1. group by col1, col2              - standard GROUP BY
    2. group by col1 (agg1, agg2)       - GROUP BY with aggregate block
    3. group by col1, col2 (agg1, agg2) - multiple cols with aggregates

    The tricky part: `group by region (sum(amount))` - the ( starts an aggregate
    block, not a function call. We use _parse_group_by_term() which handles this.
    """
    expressions: list[exp.Expr] = []

    while True:
        # Check if this is start of aggregate block
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            break

        # Parse group-by term: can be column or function like month(date)
        expr = group_by_term(p)
        if not expr:
            break

        # Check if expression looks like it consumed the aggregate block
        if isinstance(expr, exp.Anonymous) and expr.expressions:
            has_alias = any(isinstance(arg, exp.Alias) for arg in expr.expressions)
            if has_alias:
                group_col = exp.Column(this=exp.to_identifier(expr.name))
                expressions.append(group_col)
                query.group_by(*expressions, copy=False)
                query.meta[GROUP_STAGE] = "block"
                select_exprs = list(expressions) + list(expr.expressions)
                query.select(*select_exprs, append=False, copy=False)
                return query

        expressions.append(expr)

        # After parsing expression, check for aggregate block
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            break

        if not p._match(TokenType.COMMA):
            break

    if not expressions:
        p.raise_error("Expected a column or expression after `group by`")

    query.group_by(*expressions, copy=False)
    query.meta[GROUP_STAGE] = "bare"

    # Check for aggregate block: group by X (agg1, agg2)
    if p._match(TokenType.L_PAREN):
        query.meta[GROUP_STAGE] = "block"
        aggregates = aggregate_block_items(p)
        if not p._match(TokenType.R_PAREN):
            p.raise_error("Expected ) to close aggregate block")

        # Replace SELECT * with grouping cols + aggregates. spine(x) marks the
        # GROUP BY key only; the projection selects x itself.
        # Copies: a key shared by GROUP BY and the projection would only be
        # resolved (week start, ...) in one of them by node.replace().
        select_exprs = [unwrap_spine(e).copy() for e in expressions] + list(aggregates)
        query.select(*select_exprs, append=False, copy=False)

    return query


def group_by_term(p: ASQLParser) -> exp.Expr | None:
    """Parse a single GROUP BY term, handling the aggregate block ambiguity.

    This handles:
    - Simple columns: region, category
    - Qualified columns: customers.id, orders.total
    - Function calls: month(date), year(created_at), slugify(name)
    - Aliased expressions: month(date) as cohort, region as reg
    - But stops at standalone ( that starts an aggregate block

    The key insight: aggregate blocks always contain aliased expressions.
    So we parse a "simple term" (column or function) and stop before any
    standalone ( that looks like an aggregate block.
    """
    if not p._curr:
        return None

    expr: exp.Expr | None = None

    if p._curr.token_type in (TokenType.VAR, TokenType.IDENTIFIER):
        name = p._curr.text
        name_ident = _identifier_from_token(p._curr)
        is_quoted = p._curr.token_type == TokenType.IDENTIFIER
        next_tok = p._next

        # Check for qualified column: table.column
        if next_tok and next_tok.token_type == TokenType.DOT:
            # This is table.column - parse the full qualified name
            p._advance()  # consume table name
            p._advance()  # consume .

            if p._curr and p._curr.token_type in (
                TokenType.VAR,
                TokenType.IDENTIFIER,
            ):
                col_ident = _identifier_from_token(p._curr)
                p._advance()  # consume column name
                expr = exp.Column(this=col_ident, table=name_ident)
            else:
                # Malformed, just return the table as column
                expr = exp.Column(this=name_ident)

        elif next_tok and next_tok.token_type == TokenType.L_PAREN and is_quoted:
            # A backticked name is never a function call, so the ( after
            # `my col` can only open the aggregate block.
            p._advance()  # consume identifier
            expr = exp.Column(this=name_ident)

        elif next_tok and next_tok.token_type == TokenType.L_PAREN:
            # Check if this looks like an aggregate block. Unaliased block
            # contents only count when the identifier is not a known
            # function — `coalesce(sum_amount)` stays a function call,
            # `region (sum_amount)` is a key + block.
            upper_name = name.upper()
            known_function = (
                upper_name in p.FUNCTION_PARSERS or upper_name in p.FUNCTIONS
            )
            if _looks_like_aggregate_block_at(
                p, p._index + 1, allow_unaliased=not known_function
            ):
                # This is: identifier (aggregate_block)
                p._advance()  # consume identifier
                expr = exp.Column(this=exp.to_identifier(name))
            else:
                # Otherwise, this is a function call like month(date) or slugify(name)
                # Check if it's a custom function with special parsing (like SLUGIFY)
                if upper_name in p.FUNCTION_PARSERS:
                    # Use the custom function parser
                    p._advance()  # consume function name
                    expr = p.FUNCTION_PARSERS[upper_name](p)
                else:
                    # Otherwise, parse as a standard function
                    p._advance()  # consume identifier
                    p._advance()  # consume (

                    # Parse function arguments
                    args = p._parse_csv(p._parse_expression)

                    if not p._match(TokenType.R_PAREN):
                        p.raise_error("Expected ) after function arguments")

                    # Build function expression using FUNCTIONS registry if available
                    func_class = p.FUNCTIONS.get(upper_name)
                    if func_class:
                        expr = func_class(args)
                    else:
                        expr = exp.Anonymous(this=name, expressions=args)
        else:
            # Simple column
            p._advance()
            expr = exp.Column(this=name_ident)
    else:
        # For other cases (literals, etc.), use standard parsing
        expr = p._parse_primary()

    # Check for optional alias: "AS alias" or just "alias"
    # But don't consume ( which starts aggregate block
    if expr and p._curr:
        if p._match(TokenType.ALIAS):
            # Explicit AS keyword
            if p._curr and p._curr.token_type in (
                TokenType.VAR,
                TokenType.IDENTIFIER,
            ):
                alias_ident = _identifier_from_token(p._curr)
                p._advance()
                expr = exp.Alias(this=expr, alias=alias_ident)

    return expr


def _metric_names(p: ASQLParser) -> t.Collection[str]:
    from asql.schema import Schema

    schema = p._get_setting("schema")
    if isinstance(schema, Schema) and schema.graph is not None:
        return schema.graph.metrics.keys()
    return ()


def _looks_like_aggregate_block_at(
    p: ASQLParser, paren_idx: int, allow_unaliased: bool = False
) -> bool:
    """Check if ( at given index starts an aggregate block vs a function call.

    Aggregate blocks contain aggregate functions with aliases:
    - (sum(amount) as revenue)   - explicit alias
    - (count(*) num)             - implicit alias (func followed by VAR)

    With allow_unaliased (the identifier before the paren is not a known
    function, so a function-call reading would be garbage), unaliased
    aggregate contents also count:
    - (sum(amount))              - parens form, auto-aliased later
    - (sum_amount, avg_price)    - underscore shorthand
    - (sum amount)               - space shorthand
    - (#)                        - count shorthand
    - (volume)                   - a metric declared in the schema's graph

    Regular function calls don't have this structure:
    - month(event_date)
    """
    peek_idx = paren_idx + 1  # Start after the (

    if peek_idx >= p._tokens_size:
        return False

    # Look for pattern: func(...) VAR  or  func(...) AS VAR
    depth = 1
    found_inner_func = False

    while peek_idx < p._tokens_size and depth > 0:
        tok = p._tokens[peek_idx]

        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 1 and found_inner_func:
                # Just closed an inner function, check what follows
                next_idx = peek_idx + 1
                if next_idx < p._tokens_size:
                    next_tok = p._tokens[next_idx]
                    # Check for explicit alias: ) AS
                    if next_tok.token_type == TokenType.ALIAS:
                        return True
                    # Check for implicit alias: ) VAR (not followed by ()
                    if next_tok.token_type == TokenType.VAR:
                        # Make sure it's not another function call
                        after_var_idx = next_idx + 1
                        if after_var_idx >= p._tokens_size:
                            return True  # VAR at end
                        after_var = p._tokens[after_var_idx]
                        if after_var.token_type != TokenType.L_PAREN:
                            return True  # VAR not followed by (
        elif depth == 1:
            # At top level of the block
            if tok.token_type == TokenType.ALIAS:
                return True  # Found AS at top level
            if allow_unaliased and tok.token_type == TokenType.HASH:
                return True  # Count shorthand: (#)
            if tok.token_type == TokenType.VAR:
                upper = tok.text.upper()
                # Check if this is a function call
                next_idx = peek_idx + 1
                following = p._tokens[next_idx] if next_idx < p._tokens_size else None
                if following and following.token_type == TokenType.L_PAREN:
                    found_inner_func = True
                    if allow_unaliased and upper in p._AGG_BLOCK_FUNCS:
                        return True  # Parens form: (sum(amount))
                elif allow_unaliased:
                    if tok.text.lower() in _metric_names(p):
                        return True  # Semantic-graph metric: (volume)
                    if (
                        upper in p._AGG_BLOCK_FUNCS
                        and following
                        and following.token_type == TokenType.VAR
                    ):
                        return True  # Space shorthand: (sum amount)
                    if any(upper.startswith(f"{agg}_") for agg in p._AGG_BLOCK_FUNCS):
                        return True  # Underscore shorthand: (sum_amount)

        peek_idx += 1

    return False


def aggregate_block_items(p: ASQLParser) -> list[exp.Expr]:
    p._in_aggregate_block = True
    try:
        return p._parse_csv(p._parse_expression)
    finally:
        p._in_aggregate_block = False


def ordered_pick(
    p: ASQLParser,
    value: exp.Expr | None,
    order_expressions: t.Sequence[exp.Expr],
    last: bool,
) -> exp.Expr | None:
    """ARG_MIN/ARG_MAX for a single-key ordering inside an aggregate block."""
    if value is None or not p._in_aggregate_block or len(order_expressions) != 1:
        return None
    ordered = order_expressions[0]
    if not isinstance(ordered, exp.Ordered):
        return None
    descending = bool(ordered.args.get("desc")) != last
    picker = exp.ArgMax if descending else exp.ArgMin
    return picker(this=value, expression=ordered.this)


def pipe_group_by(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse GROUP BY in pipe syntax: |> GROUP BY col.

    This is called by PIPE_SYNTAX_TRANSFORM_PARSERS and handles proper
    CTE wrapping for pipeline semantics.

    After a GROUP BY, subsequent WHERE clauses should filter on aggregated
    results, which requires CTE wrapping.
    """
    # Parse the group by clause
    group_by = p._parse_group()
    if group_by:
        query.set("group", group_by)

    # Wrap in CTE so subsequent WHERE operates on grouped results
    return p._build_pipe_cte(query=query, expressions=[exp.Star()])


def _identifier_from_token(token: Token) -> exp.Identifier:
    """Identifier for a name token; backticked (IDENTIFIER) tokens stay quoted."""
    if token.token_type == TokenType.IDENTIFIER:
        return exp.Identifier(this=token.text, quoted=True)
    return exp.to_identifier(token.text)
