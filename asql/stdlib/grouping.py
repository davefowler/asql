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

from asql.dialect import staging
from asql.dialect.staging import (
    GROUP_STAGE,
    expression_list,
    has_aggregate,
    unwrap_spine,
)
from asql.errors import ASQLError, ASQLSyntaxError
from asql.stdlib.diagnostics import syntax as dx

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser


def group_by(p: ASQLParser, query: exp.Select) -> exp.Select:
    """`group by key, ... [( aggregate, ... )]`.

    GROUP BY is one token, so BY is already consumed. Without a block the
    stage is "bare": the next `select` is its projection.
    """
    keys, aggregates = keys_and_block(p, "group by", query)
    query.group_by(*keys, copy=False)
    return _project(query, keys, aggregates)


def _project(
    query: exp.Select, keys: list[exp.Expr], aggregates: list[exp.Expr] | None
) -> exp.Select:
    """Record the stage, and for a block make the projection keys + aggregates."""
    query.meta[GROUP_STAGE] = "bare" if aggregates is None else "block"
    if aggregates is not None:
        # spine(x) marks the GROUP BY key only; the projection selects x.
        # Copies: a key shared by GROUP BY and the projection would only be
        # resolved (week start, ...) in one of them by node.replace().
        projection = [unwrap_spine(key).copy() for key in keys] + aggregates
        query.select(*projection, append=False, copy=False)
    return query


def keys_and_block(
    p: ASQLParser, after: str, query: exp.Select
) -> tuple[list[exp.Expr], list[exp.Expr] | None]:
    """The keys of a grouping step and its aggregate block, if it has one.

    The block is found first (see `_block_start`), so the keys before it are
    ordinary expressions read by the ordinary parser: `left(name, 2)`,
    `created_at::date`, `month(d) as cohort`, `bucket(total, [0, 50, 100])`.
    """
    block = _block_start(p, query)
    if block is None:
        _reject_after_block(p, query)
        _reject_unclosed(p, after)
        keys = expression_list(p, after)
        return keys, None

    keys = (
        p.parse_within(block, lambda: expression_list(p, after))
        if block > p._index
        else []
    )
    if not keys:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column or expression", after=after)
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
# What a key can end with, other than a word.
_ENDS_KEY = (
    TokenType.R_PAREN,
    TokenType.R_BRACKET,
    TokenType.NUMBER,
    TokenType.STRING,
)


def _source_names(query: exp.Select) -> set[str]:
    """What a column of `query` can be qualified with: the names and aliases
    of the tables it reads, those of its earlier steps included."""
    names: set[str] = set()
    for table in query.find_all(exp.Table):
        names.update(part.name.lower() for part in table.parts)
        names.add(table.alias_or_name.lower())
    for aliased in query.find_all(exp.Subquery, exp.CTE):
        names.add(aliased.alias_or_name.lower())
    return names


def _qualifier(p: ASQLParser, name: int) -> list[str]:
    """The names before the dotted name at token `name`: `s`, `t` for `s.t.region`."""
    tokens, parts = p._tokens, []
    while name - 2 >= p._index and tokens[name - 1].token_type == TokenType.DOT:
        name -= 2
        parts.append(tokens[name].text.lower())
    return parts


def _block_start(p: ASQLParser, query: exp.Select) -> int | None:
    """Index of the `(` that opens the step's aggregate block, or None.

    The block is the parenthesized group that ends the step, where the step
    ends at the next step word or, after a `)`, at a join operator (`... (
    sum(x) as s ) & regions`). `_opens_block` says whether the group is a
    block or the arguments of a call.
    """
    tokens = p._tokens
    for end in dict.fromkeys((p.step_end(), p.step_end(stop_at_join=True))):
        last = end - 1
        if last <= p._index or tokens[last].token_type != TokenType.R_PAREN:
            continue
        start = _opening(p, last)
        if start is not None and _opens_block(p, query, start, last):
            return start
        return None
    return None


def _opening(p: ASQLParser, last: int) -> int | None:
    """The index of the `(` the `)` at `last` closes, within the step."""
    depth, start = 0, last
    while start >= p._index:
        kind = p._tokens[start].token_type
        depth += (kind == TokenType.R_PAREN) - (kind == TokenType.L_PAREN)
        if depth == 0:
            return start
        start -= 1
    return None


def _opens_block(
    p: ASQLParser, query: exp.Select, start: int, last: int, strict: bool = False
) -> bool:
    """Whether the parentheses from `start` to `last` are an aggregate block.

    `name (...)` is ambiguous: `month(created_at)` is a key, `region (sum(x)
    as s)` a key and a block. A quoted name, an alias or a column of a
    source of the query (`t.region`) is never a function; otherwise the
    contents decide, so `util.clean(region)` is a call to a qualified
    function and `x.region (sum(v))` a key and a block. A function with
    argument syntax of its own (`cast(a as int)`) has an `as` that names
    nothing, so there the contents are read and not scanned.

    `strict` is for parentheses that do not end the step: a block only if
    their contents read as aggregates, which no call's arguments do.
    """
    tokens = p._tokens
    if start == p._index:
        return not strict  # a block with no keys; the caller reports it
    if strict and not _reads_as_aggregates(p, start, last):
        return False
    before = tokens[start - 1]
    word = before.token_type in _WORD or (
        before.text.replace("_", "").isalnum()
        and not before.text[0].isdigit()
        and before.token_type not in (TokenType.STRING, TokenType.NUMBER)
    )
    if strict and not word and before.token_type not in _ENDS_KEY:
        return False  # `a, (count(*) > 1) as y`: a key in parentheses
    if not word or before.token_type == TokenType.IDENTIFIER:
        return True
    if start - 2 >= p._index and tokens[start - 2].token_type == TokenType.ALIAS:
        return True  # `... as cohort (`: a name, not a function
    qualifier = _qualifier(p, start - 1)
    if qualifier and not _source_names(query).isdisjoint(qualifier):
        return True  # `t.region (`: a column of `t`, not a function
    name = before.text.upper()
    # A qualified function is the user's own: none of ours has a dot.
    known_function = not qualifier and (
        name in p.FUNCTION_PARSERS or name in p.FUNCTIONS
    )
    if tokens[start + 1].token_type == TokenType.R_PAREN:
        return not known_function  # `now()` / `region ()`
    if not qualifier and name in p.FUNCTION_PARSERS:
        return _reads_as_aggregates(p, start, last)
    if _looks_like_aggregate_block_at(p, start, allow_unaliased=not known_function):
        return True
    return not known_function and _reads_as_aggregates(p, start, last)


def _reject_after_block(p: ASQLParser, query: exp.Select) -> None:
    """An aggregate block with something after it that starts no step:
    `status (sum(amount) as total) wher total > 5`. The step does not end
    at the block, which would so be read as a call to its last key, and the
    error would be about the block. It is the token after it."""
    tokens, end = p._tokens, p.step_end()
    index = p._index
    while index < end:
        if tokens[index].token_type == TokenType.L_PAREN:
            depth, last = 0, index
            while last < end:
                kind = tokens[last].token_type
                depth += (kind == TokenType.L_PAREN) - (kind == TokenType.R_PAREN)
                if depth == 0:
                    break
                last += 1
            else:
                return  # never closed: `_reject_unclosed` says so
            if last + 1 < end and _opens_block(p, query, index, last, strict=True):
                stray = tokens[last + 1]
                p.raise_coded(
                    dx.UNEXPECTED_TOKEN,
                    token=stray,
                    found=repr(stray.text),
                    expected="the next pipeline step after the aggregate block",
                )
            index = last
        index += 1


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
    return p.close_stage(query)
