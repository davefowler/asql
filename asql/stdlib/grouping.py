"""`group by` and its aggregate block.

    from orders group by region (sum(amount) as revenue, # as orders)

The keys are parsed one term at a time, because a parenthesis after the last
key opens the aggregate block and is not a function call. Inside the block
`first(x order by k)` is an aggregate (ARG_MIN), not a window.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError
from sqlglot.tokens import TokenType

from asql.core.pipeline import Pipeline
from asql.dialect import staging
from asql.dialect.lowering import Lowering
from asql.dialect.staging import (
    expression_list,
    has_aggregate,
    unwrap_spine,
)
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.operands import Grouping

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser


def group_by(lowering: Lowering, query: exp.Select, written: Grouping) -> exp.Select:
    """`group by key, ... [( aggregate, ... )]`. Without a block the stage
    is "bare": the next `select` is its projection."""
    query.group_by(*written.dimensions, copy=False)
    return project(lowering, query, written.dimensions, written.aggregates)


def project(
    lowering: Lowering,
    query: exp.Select,
    keys: list[exp.Expr],
    aggregates: list[exp.Expr] | None,
) -> exp.Select:
    """Say what the grouping awaits, and for a block make the projection
    keys + aggregates."""
    lowering.built.group = "bare" if aggregates is None else "block"
    if aggregates is not None:
        # spine(x) marks the GROUP BY key only; the projection selects x.
        # Copies: a key shared by GROUP BY and the projection would only be
        # resolved (week start, ...) in one of them by node.replace().
        projection = [unwrap_spine(key).copy() for key in keys] + aggregates
        query.select(*projection, append=False, copy=False)
    return query


def read_keys_and_block(p: ASQLParser, after: str) -> Grouping:
    """The keys of a grouping step and its aggregate block, if it has one.
    (GROUP BY is one token, so BY is already consumed.)

    The block is found first (see `_block_start`), so the keys before it are
    ordinary expressions read by the ordinary parser: `left(name, 2)`,
    `created_at::date`, `month(d) as cohort`, `bucket(total, [0, 50, 100])`.
    """
    keys, block = _keys_and_block(p, after)
    for key in keys:
        # `(a, b)` is a row of two values, not two keys: SQL's composite
        # key, a STRUCT on DuckDB and an error on Snowflake and BigQuery.
        if isinstance(key, exp.Tuple):
            raise ASQLSyntaxError.at_node(
                dx.MISSING_EXPRESSION,
                key,
                p.sql,
                what="a column or expression (keys are written without "
                "parentheses around the list)",
                after=after,
            )
    return Grouping(keys, block)


def _keys_and_block(
    p: ASQLParser, after: str
) -> tuple[list[exp.Expr], list[exp.Expr] | None]:
    block = _block_start(p)
    if block is None:
        _reject_unclosed(p, after)
        keys = expression_list(p, after)
        _reject_key_or_call(p, keys[-1], after)
        return keys, None

    if block == p._index:
        # One parenthesis is the whole step: a key written in parentheses,
        # `group by (a + b)`. What does not read as one is a block with no
        # keys before it.
        keys = p._try_parse(lambda: expression_list(p, after)) or []
        if not keys:
            p.raise_coded(
                dx.MISSING_EXPRESSION, what="a column or expression", after=after
            )
        return keys, None
    keys = p.parse_within(block, lambda: expression_list(p, after))
    if p._index != block:
        p.unexpected("a comma or the aggregate block")
    p._match(TokenType.L_PAREN)
    if p._curr and p._curr.token_type == TokenType.R_PAREN:
        p.raise_coded(dx.EMPTY_AGGREGATE_BLOCK, after=after)
    aggregates = aggregate_block_items(p)
    if p._prev and p._prev.token_type == TokenType.COMMA:
        staging.trailing_comma(p)
    if not p._match(TokenType.R_PAREN):
        p.raise_coded(
            dx.UNCLOSED, closer=")", opened=f"the aggregate block of `{after}`"
        )
    return keys, aggregates


def _reject_key_or_call(p: ASQLParser, key: exp.Expr, after: str) -> None:
    """`region (nosuch(amount))` was read as a call to `region`. With an
    argument that is a call to another function ASQL does not know, it may
    as well be the key `region` and a block with the database's own
    aggregate: the query has to say which."""
    if not isinstance(key, exp.Anonymous):
        return  # a function ASQL knows, a name under an alias, a qualified call
    inner = next(
        (arg for arg in key.expressions if isinstance(arg, exp.Anonymous)), None
    )
    if inner is not None:
        raise ASQLCompilationError.at_node(
            dx.GROUP_KEY_OR_CALL,
            key,
            p.sql,
            name=key.name,
            inner=inner.name,
            inside=", ".join(arg.sql(dialect=p.dialect) for arg in key.expressions),
            after=after,
        )


def _reject_unclosed(p: ASQLParser, after: str) -> None:
    """A `(` in the step with no `)`: an aggregate block, or a call in the
    keys, left open. sqlglot would say `Expecting )` and no more."""
    end = p.step_end()
    depth = 0
    for token in p._tokens[p._index : end]:
        depth += (token.token_type == TokenType.L_PAREN) - (
            token.token_type == TokenType.R_PAREN
        )
    if depth > 0:
        p.raise_coded(
            dx.UNCLOSED,
            token=p._tokens[end] if end < p._tokens_size else p._tokens[-1],
            closer=")",
            opened=f"the parenthesis opened after `{after}`",
        )


_WORD = (TokenType.VAR, TokenType.IDENTIFIER)


def _qualifier(p: ASQLParser, name: int) -> list[str]:
    """The names before the dotted name at token `name`: `s`, `t` for `s.t.region`."""
    tokens, parts = p._tokens, []
    while name - 2 >= p._index and tokens[name - 1].token_type == TokenType.DOT:
        name -= 2
        parts.append(tokens[name].text.lower())
    return parts


def _block_start(p: ASQLParser) -> int | None:
    """Index of the `(` that opens the step's aggregate block, or None.

    The block is the parenthesized group that ends the step. `name (...)` at
    the end is ambiguous: `month(created_at)` is a key, `region (sum(x) as
    s)` a key and a block. A quoted name, an alias or a column of a source
    of the query (`t.region`) is never a function; otherwise the contents
    decide (`_looks_like_aggregate_block_at`), so `util.clean(region)` is a
    call to a qualified function and `x.region (sum(v))` a key and a block.
    """
    tokens = p._tokens
    end = p.step_end()
    last = end - 1
    if last <= p._index or tokens[last].token_type != TokenType.R_PAREN:
        return None
    depth, start = 0, last
    while start >= p._index:
        kind = tokens[start].token_type
        depth += (kind == TokenType.R_PAREN) - (kind == TokenType.L_PAREN)
        if depth == 0:
            break
        start -= 1
    else:
        return None
    if start == p._index:
        return start  # a block with no keys; the caller reports it
    before = tokens[start - 1]
    if before.token_type == TokenType.COMMA:
        return None  # `a, (b + c)`: a key in parentheses
    word = before.token_type in _WORD or (
        before.text.replace("_", "").isalnum()
        and not before.text[0].isdigit()
        and before.token_type not in (TokenType.STRING, TokenType.NUMBER)
    )
    if not word or before.token_type == TokenType.IDENTIFIER:
        return start
    if start - 2 >= p._index and tokens[start - 2].token_type == TokenType.ALIAS:
        return start  # `... as cohort (`: a name, not a function
    qualifier = _qualifier(p, start - 1)
    if qualifier and not p.sources().isdisjoint(qualifier):
        return start  # `t.region (`: a column of `t`, not a function
    name = before.text.upper()
    # A qualified function is the user's own: none of ours has a dot.
    known_function = not qualifier and (
        name in p.FUNCTION_PARSERS or name in p.FUNCTIONS
    )
    if tokens[start + 1].token_type == TokenType.R_PAREN:
        return None if known_function else start  # `now()` / `region ()`
    if _looks_like_aggregate_block_at(p, start, allow_unaliased=not known_function):
        return start
    if not known_function and _reads_as_aggregates(p, start, last):
        return start
    return None


def _reads_as_aggregates(p: ASQLParser, start: int, last: int) -> bool:
    """Whether the parentheses from `start` to `last` hold aggregates.

    The names registered as aggregates are found without parsing
    (`_looks_like_aggregate_block_at`). This finds the rest by reading the
    items: a function whose builder returns an aggregate (`exp.Sum`, an
    expression of several), a `def` of the query, an aggregate only sqlglot
    knows (`count_if`). The word before the parenthesis is no function ASQL
    knows, so the other reading is a call to the user's own `region(...)`
    with an aggregate for an argument.
    """
    index, error_level = p._index, p.error_level
    p._advance(start + 1 - index)
    p.error_level = ErrorLevel.IMMEDIATE
    try:
        items = aggregate_block_items(p)
        return p._index == last and any(has_aggregate(item) for item in items)
    except (ASQLError, ParseError):
        return False
    finally:
        p._retreat(index)
        p.error_level = error_level


def _metric_names(p: ASQLParser) -> t.Collection[str]:
    from asql.schema import Schema

    schema = p.setting("schema")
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
                    if allow_unaliased and upper in p.AGGREGATE_FUNCTIONS:
                        return True  # Parens form: (sum(amount))
                elif allow_unaliased:
                    if tok.text.lower() in _metric_names(p):
                        return True  # Semantic-graph metric: (volume)
                    # The paren-free spellings of an aggregate.
                    words = p.AGGREGATE_FUNCTIONS & p.NATURAL_FUNCTIONS.keys()
                    if (
                        upper in words
                        and following
                        and following.token_type == TokenType.VAR
                    ):
                        return True  # Space shorthand: (sum amount)
                    if any(upper.startswith(f"{word}_") for word in words):
                        return True  # Underscore shorthand: (sum_amount)

        peek_idx += 1

    return False


def aggregate_block_items(p: ASQLParser) -> list[exp.Expr]:
    with p.aggregate_block():
        return p._parse_csv(p._parse_expression)


def ordered_pick(
    p: ASQLParser,
    value: exp.Expr | None,
    order_expressions: t.Sequence[exp.Expr],
    last: bool,
) -> exp.Expr | None:
    """ARG_MIN/ARG_MAX for a single-key ordering inside an aggregate block."""
    if value is None or not p.in_aggregate_block:
        return None
    if len(order_expressions) != 1:
        fields: dict[str, t.Any] = {
            "function": "last" if last else "first",
            "count": len(order_expressions),
        }
        if len(order_expressions) > 1:
            # At the first key too many.
            raise ASQLSyntaxError.at_node(
                dx.ORDERED_PICK_KEYS, order_expressions[1], p.sql, **fields
            )
        p.raise_coded(dx.ORDERED_PICK_KEYS, **fields)
    ordered = order_expressions[0]
    if not isinstance(ordered, exp.Ordered):
        return None
    descending = bool(ordered.args.get("desc")) != last
    return pick_aggregate("last" if last else "first", value, ordered.this, descending)


# The name a pick was written with (`first`, `arg_max`), on its node.
PICK_META = "asql_pick"


def pick_window(name: str, value: exp.Expr, keys: t.Sequence[exp.Expr]) -> exp.Window:
    """`FIRST_VALUE(value) OVER (ORDER BY keys)`, for `first(x order by k)`,
    `last(...)`, `arg_min(x, k)` and `arg_max(x, k)` written outside an
    aggregate block."""
    window = exp.Window(
        this=exp.FirstValue(this=value), order=exp.Order(expressions=list(keys))
    )
    window.meta[PICK_META] = name
    return window


def pick_aggregate(
    name: str, value: exp.Expr, key: exp.Expr, largest: bool
) -> exp.ArgMax | exp.ArgMin:
    """`value` on the row of the group where `key` is largest or smallest,
    for the pick written as `name`."""
    node = (exp.ArgMax if largest else exp.ArgMin)(this=value, expression=key)
    node.meta[PICK_META] = name
    return node


def pick_text(node: exp.Expr) -> str:
    """The aggregate as its query wrote it: `last(x order by k)`."""
    largest = isinstance(node, exp.ArgMax)
    name = node.meta.get(PICK_META) or ("arg_max" if largest else "arg_min")
    value, key = node.this.sql("asql"), node.expression.sql("asql")
    if name not in ("first", "last"):
        return f"{name}({value}, {key})"
    descending = largest == (name == "first")
    return f"{name}({value} order by {key}{' desc' if descending else ''})"


def settle_picks(statement: exp.Expr) -> exp.Expr:
    """What a pick written outside an aggregate block is, now that the
    query around it is read. Before `over` it is the window, with that
    `over` (the pass that follows merges the two). In the list of a SELECT
    with a GROUP BY (SQL's `select g, arg_max(x, k) from t group by g`) it
    is the aggregate, as in a block. With neither, `first` and `last` are the
    window over every row, as the reference says; `arg_max` and `arg_min`,
    aggregates by name, are refused: a value on every row is one reading
    and one row for the table the other."""
    for window in list(statement.find_all(exp.Window)):
        name = window.meta.get(PICK_META)
        if name is None or isinstance(window.parent, exp.Window):
            continue
        select = window.find_ancestor(exp.Select)
        keys = window.args["order"].expressions
        # In the SELECT list: an `order by` step after `group by` is the
        # same SELECT's ORDER BY, and reads the grouped rows.
        listed: exp.Expr = window
        while listed.parent is not select and listed.parent is not None:
            listed = listed.parent
        if (
            select is not None
            and select.args.get("group")
            and listed.arg_key == "expressions"
        ):
            if len(keys) != 1:
                raise ASQLCompilationError.from_code(
                    dx.ORDERED_PICK_KEYS, node=keys[1], function=name, count=len(keys)
                )
            largest = bool(keys[0].args.get("desc"))
            window.replace(
                pick_aggregate(name, window.this.this, keys[0].this, largest)
            )
        elif name in ("arg_max", "arg_min"):
            call = f"{name}({window.this.this.sql('asql')}, {keys[0].this.sql('asql')})"
            raise ASQLCompilationError.from_code(
                dx.PICK_OUTSIDE_GROUP, node=window, call=call
            )
    return statement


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
    return Lowering(p, Pipeline(query)).close_stage(query)
