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

    The block is found first (see `_is_block`), so the keys before it are
    ordinary expressions read by the ordinary parser: `left(name, 2)`,
    `created_at::date`, `month(d) as cohort`, `bucket(total, [0, 50, 100])`.
    """
    block = next((group for group in _groups(p) if _is_block(p, query, *group)), None)
    if block is None:
        _reject_unclosed(p, after)
        return expression_list(p, after), None

    start, last = block
    if start == p._index:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column or expression", after=after)
    keys = p.parse_within(start, lambda: expression_list(p, after))
    p._match(TokenType.L_PAREN)
    if p._curr and p._curr.token_type == TokenType.R_PAREN:
        p.raise_coded(dx.EMPTY_AGGREGATE_BLOCK, after=after)
    aggregates = p.parse_within(last, lambda: aggregate_block_items(p))
    if p._prev and p._prev.token_type == TokenType.COMMA:
        staging.trailing_comma(p)
    if p._index != last:
        p.unexpected("a comma or the end of the aggregate block")
    p._match(TokenType.R_PAREN)
    if not (
        p.parenthesis_ends_step(start)
        or (p._index < p._tokens_size and p.starts_join_step(p._index))
    ):
        # `status (sum(amount) as total) wher total > 5`: the step does not
        # end at its block, and the mistake is the token after it.
        stray = p._tokens[p._index]
        p.raise_coded(
            dx.UNEXPECTED_TOKEN,
            token=stray,
            found=repr(stray.text),
            expected="the next pipeline step after the aggregate block",
        )
    return keys, aggregates


_OPENS = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE)
_CLOSES = (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE)


def _groups(p: ASQLParser) -> t.Iterator[tuple[int, int]]:
    """The parenthesized groups ahead that are inside no other, as the
    indexes of each `(` and its `)`, up to the end of the statement or of
    the parentheses the pipeline is in. Where the step ends is not known
    here: `_is_block` asks whether what is before a group reads as keys."""
    opened: list[int] = []
    for index in range(p._index, p._tokens_size):
        kind = p._tokens[index].token_type
        if kind in _OPENS:
            opened.append(index)
        elif kind in _CLOSES:
            if not opened:
                return
            start = opened.pop()
            if not opened and kind == TokenType.R_PAREN:
                yield start, index
        elif kind == TokenType.SEMICOLON and not opened:
            return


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


_T = t.TypeVar("_T")


def _read(p: ASQLParser, start: int, end: int, parse: t.Callable[[], _T]) -> _T | None:
    """What `parse` makes of the tokens from `start` up to `end`, or None when
    it fails on them or leaves some unread. The parser is left where it was."""
    index, error_level = p._index, p.error_level
    p._advance(start - index)
    p.error_level = ErrorLevel.IMMEDIATE
    try:
        result = p.parse_within(end, parse)
        return result if p._index == end else None
    except (ASQLError, ParseError):
        return None
    finally:
        p._retreat(index)
        p.error_level = error_level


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


def _is_block(p: ASQLParser, query: exp.Select, start: int, last: int) -> bool:
    """Whether the parentheses from `start` to `last` are the aggregate block.

    The one decision, made by reading and not by the look of the tokens. A
    block comes after the keys, so what is before it reads as a list of keys,
    so `(a + b)`, `(flags) & mask`, `b * (c)` and `a, (count(*) > 1) as y`
    are keys: nothing that reads as keys is before the parenthesis.

    `name (...)` reads two ways: `month(created_at)` is a key, `region
    (sum(x) as s)` a key and a block. It is a block only if it holds
    aggregates or named expressions (`sum(x)`, `#`, `sum_amount`, a metric,
    `x as y`), which the list of `a in (1, 2)` does not. Where it also reads
    as a call:

    - a function ASQL knows is called: `cast(a as int)`, and `date (sum(x))`
      too, which is then refused as an aggregate in a key;
    - any other name (the user's own function, or a column) is a key and a
      block, unless a comma follows: a block ends the keys, so `a,
      myfn(sum(x)), b` is three keys.

    It does not read as a call when an argument would be named (`as`), or
    when the name is quoted, an alias, or a column of a source of the query.
    A parenthesis after the keys that does not read as a call is the block
    even where its items do not read, so the error is the one in them.
    """
    tokens = p._tokens
    known, call_from = _callable_name(p, query, start)

    def after_keys() -> bool:
        keys = _read(p, p._index, start, lambda: expression_list(p, "group by"))
        return keys is not None

    if tokens[start + 1].token_type == TokenType.R_PAREN:
        # `region ()` is an empty block, `now()` a call, `()` neither.
        return call_from is not None and not known and after_keys()
    items = _read(p, start + 1, last, lambda: aggregate_block_items(p))
    named = any(isinstance(item, exp.Alias) for item in items or ())
    if start == p._index:
        # No keys: a block if something in it is named, which nothing in a
        # parenthesized key is. `keys_and_block` says the keys are missing.
        return named
    if items is not None and call_from is not None:
        if not named and not any(_is_aggregate(p, item) for item in items):
            return False
    if not after_keys():
        return False
    if call_from is None:
        return True
    if items is not None and tokens[call_from - 1].token_type == TokenType.DCOLON:
        return True  # `d::date (sum(x))`: a type has no aggregate for a parameter
    call = _read(p, call_from, last + 1, p._parse_expression)
    if call is None or any(
        isinstance(argument, exp.Alias) for argument in call.iter_expressions()
    ):
        # Not a call, so the block: where its items do not read either, the
        # error is the one in them.
        return True
    if items is None:
        return False
    if known:
        return False
    return not (
        last + 1 < p._tokens_size and tokens[last + 1].token_type == TokenType.COMMA
    )


def _callable_name(
    p: ASQLParser, query: exp.Select, start: int
) -> tuple[bool, int | None]:
    """For the `(` at `start`: whether the name before it is a function ASQL
    knows, and the index its call would start at, None when what is before
    it cannot be called (`"Region" (`, `... as cohort (`, `t.region (` for a
    source `t`, `) (`, or nothing)."""
    tokens = p._tokens
    if start == p._index:
        return False, None
    before = tokens[start - 1]
    word = before.token_type == TokenType.VAR or (
        before.text.replace("_", "").isalnum()
        and not before.text[0].isdigit()
        and before.token_type
        not in (TokenType.STRING, TokenType.NUMBER, TokenType.IDENTIFIER)
    )
    if not word:
        return False, None
    if start - 2 >= p._index and tokens[start - 2].token_type == TokenType.ALIAS:
        return False, None
    qualifier = _qualifier(p, start - 1)
    if qualifier and not _source_names(query).isdisjoint(qualifier):
        return False, None
    name = before.text.upper()
    # A qualified function is the user's own: none of ours has a dot.
    known = not qualifier and (name in p.FUNCTION_PARSERS or name in p.FUNCTIONS)
    return known, start - 1 - 2 * len(qualifier)


def _metric_names(p: ASQLParser) -> t.Collection[str]:
    from asql.schema import Schema

    schema = p.setting("schema")
    if isinstance(schema, Schema) and schema.graph is not None:
        return schema.graph.metrics.keys()
    return ()


def _is_aggregate(p: ASQLParser, item: exp.Expr) -> bool:
    """Whether an item read in a block is an aggregate: one in so many words
    (`sum(x)`, `#`, `sum amount`, a `def` of the query), or a name that
    becomes one: `sum_amount`, a metric of the schema's graph."""
    if has_aggregate(item):
        return True
    if not isinstance(item, exp.Column) or item.table:
        return False
    name = item.name.lower()
    words = p.AGGREGATE_FUNCTIONS & p.NATURAL_FUNCTIONS.keys()
    return name in _metric_names(p) or any(
        name.startswith(f"{word.lower()}_") for word in words
    )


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
