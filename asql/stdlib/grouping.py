"""`group by` and its aggregate block.

    from orders group by region (sum(amount) as revenue, # as orders)

The keys are parsed one term at a time, because a parenthesis after the last
key opens the aggregate block and is not a function call. Inside the block
`first(x order by k)` is an aggregate (ARG_MIN), not a window.
"""

from __future__ import annotations

import typing as t
import weakref

from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError
from sqlglot.tokens import Token, TokenType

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
    keys = _Keys(p)
    block = None
    for group in keys.groups:
        if _is_block(p, query, keys, *group):
            block = group
            break
        _refuse_grouping_sets(p, group[0], after)
        if keys.ended:
            break  # no parenthesis further on comes after keys
    if block is None:
        _reject_unclosed(p, after)
        return expression_list(p, after), None

    start, last = block
    if start == p._index:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column or expression", after=after)
    # What the decision read is what the step is: each stretch is read once.
    read_keys = keys.before(start)
    assert read_keys is not None
    items = _read(p, "items", start + 1, last, lambda: aggregate_block_items(p))
    p._advance(start - p._index)
    p._match(TokenType.L_PAREN)
    if p._curr and p._curr.token_type == TokenType.R_PAREN:
        p.raise_coded(dx.EMPTY_AGGREGATE_BLOCK, after=after)
    if items is not None and p._tokens[last - 1].token_type != TokenType.COMMA:
        aggregates = [item.copy() for item in items]
        p._advance(last - p._index)
    else:
        # They do not read: read where the parser reports it, for the error.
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
    return [key.copy() for key in read_keys], aggregates


def _refuse_grouping_sets(p: ASQLParser, start: int, after: str) -> None:
    """`group by rollup(a, b)`: SQL's grouping at several levels, which a
    list of keys is not. It read as a key named `rollup` with `(a, b)` for
    a name, and compiled to that. `start` is a `(` that opens no block."""
    tokens = p._tokens
    words = [token.text.upper() for token in tokens[max(p._index, start - 2) : start]]
    if words[-2:] == ["GROUPING", "SETS"]:
        first = start - 2
    elif words[-1:] in (["ROLLUP"], ["CUBE"], ["GROUPING SETS"]):
        first = start - 1
    else:
        return
    if first == p._index or tokens[first - 1].token_type == TokenType.COMMA:
        p.raise_coded(
            dx.GROUPING_SETS,
            token=tokens[first],
            written=" ".join(token.text.lower() for token in tokens[first:start]),
            after=after,
        )


_OPENS = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE)
_CLOSES = (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE)


class _Keys:
    """The key list ahead of the parser, as far as it has been read.

    `groups` are the parenthesized groups that are inside no other, as the
    indexes of each `(` and its `)`, up to the end of the statement or of
    the parentheses the pipeline is in. Where the step ends is not known
    here: `before` says whether what is before a group reads as keys. A
    key between two commas is read once, whichever group asks.
    """

    def __init__(self, p: ASQLParser) -> None:
        self.p = p
        self.groups: list[tuple[int, int]] = []
        self.ended = False
        self.last_from = p._index  # where the key `before` read last starts
        self._commas: list[int] = []
        self._read: list[exp.Expr] = []  # the keys before `_commas[len - 1]`
        opened: list[int] = []
        for index in range(p._index, p._tokens_size):
            kind = p._tokens[index].token_type
            if kind in _OPENS:
                opened.append(index)
            elif kind in _CLOSES:
                if not opened:
                    break
                start = opened.pop()
                if not opened and kind == TokenType.R_PAREN:
                    self.groups.append((start, index))
            elif not opened and kind == TokenType.SEMICOLON:
                break
            elif not opened and kind == TokenType.COMMA:
                self._commas.append(index)

    def before(self, start: int) -> list[exp.Expr] | None:
        """The keys the tokens up to `start` read as, or None. Once a key
        stops short of where it was asked to end, `ended` is set: it stops
        there for every group further on as well."""
        if self.ended:
            return None
        while len(self._read) < len(self._commas):
            comma = self._commas[len(self._read)]
            if comma > start:
                break
            key = self._key(self._from(), comma)
            if key is None:
                self.ended = True  # a whole key that does not read
                return None
            # `region,  -- by sales region`: the comment after a key is on
            # its comma, as it is for the parser's own list.
            key.add_comments(self.p._tokens[comma].comments)
        self.last_from = self._from()
        key = self._key(self.last_from, start, keep=False)
        return [*self._read, key] if key is not None else None

    def _from(self) -> int:
        return self._commas[len(self._read) - 1] + 1 if self._read else self.p._index

    def _key(self, start: int, end: int, keep: bool = True) -> exp.Expr | None:
        key, stopped = _reading(self.p, "key", start, end, self.p._parse_expression)
        if key is None and stopped + 1 < end:
            self.ended = True
        if key is not None and keep:
            self._read.append(key)
        return key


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


# A name no query has, read where an operand may be missing.
_OPERAND = "_asql_operand"

# What each parser has read ahead of itself, by the tokens it read them of:
# (what, from, to, in a block) to the result and where the reading stopped.
_READ: weakref.WeakKeyDictionary[
    t.Any, tuple[list[t.Any], dict[tuple[str, int, int, bool], tuple[t.Any, int]]]
] = weakref.WeakKeyDictionary()


def _reading(
    p: ASQLParser, what: str, start: int, end: int, parse: t.Callable[[], t.Any]
) -> tuple[t.Any, int]:
    """What `parse` makes of the tokens from `start` up to `end` (None when
    it fails on them or leaves some unread) and where it stopped. The parser
    is left where it was. The same stretch is read once: a block inside a
    block would be read again by each one around it. Who puts the result in
    a query copies it."""
    held = _READ.get(p)
    if held is None or held[0] is not p._tokens:
        held = _READ[p] = (p._tokens, {})
    key = (what, start, end, p.in_aggregate_block)
    if key not in held[1]:
        index, error_level = p._index, p.error_level
        p._advance(start - index)
        p.error_level = ErrorLevel.IMMEDIATE
        result = None
        try:
            result = p.parse_within(end, parse)
        except (ASQLError, ParseError):
            result = None
        finally:
            stopped = p._index
            p._retreat(index)
            p.error_level = error_level
        held[1][key] = (result if stopped == end else None, stopped)
    return held[1][key]


def _read(
    p: ASQLParser, what: str, start: int, end: int, parse: t.Callable[[], t.Any]
) -> t.Any:
    return _reading(p, what, start, end, parse)[0]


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


def _is_block(
    p: ASQLParser, query: exp.Select, keys: _Keys, start: int, last: int
) -> bool:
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

    A word of the grammar before it (`in`, `over`, `filter`; the tokenizer's
    keyword table says which) may take the parenthesis itself: `a in (from u
    select id)` is a key, and `a in` alone never is one.

    It does not read as a call when an argument would be named (`as`), or
    when the name is quoted, an alias, or a column of a source of the query.
    A parenthesis after the keys that does not read as a call is the block
    even where its items do not read, so the error is the one in them.
    """
    tokens = p._tokens
    known, call_from = _callable_name(p, query, start)

    def after_keys() -> bool:
        return keys.before(start) is not None

    if tokens[start + 1].token_type == TokenType.R_PAREN:
        # `region ()` is an empty block, `now()` a call, `()` neither.
        return call_from is not None and not known and after_keys()
    items = _read(p, "items", start + 1, last, lambda: aggregate_block_items(p))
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
    if _is_keyword(p, tokens[start - 1]):
        # A word of the grammar (`in`, `over`, `filter`) is no name the
        # user chose, so the parenthesis may be what the word takes.
        if _awaits_operand(p, keys.last_from, start):
            return False  # `a in (sum(x) as s)`: `a in` was never a key
        alone = _read(p, "call", call_from, last + 1, p._parse_expression)
        # Without a name after it: sqlglot takes `x (a, b)` for a list of
        # names given to `x`.
        if alone is None and _read(
            p, "unnamed key", keys.last_from, last + 1, p._parse_assignment
        ):
            # `a in (from u select id)`, `count(*) filter (where x)`: the
            # key reads through the parenthesis, and not as a call of the
            # word (`date (...)`, `number (...)`), which is read as a name's.
            return False
    comma = last + 1 < p._tokens_size and tokens[last + 1].token_type == TokenType.COMMA
    if items is not None and not known and not comma:
        return True  # whether it reads as a call or not
    call = _read(p, "call", call_from, last + 1, p._parse_expression)
    if call is None or any(
        isinstance(argument, exp.Alias) for argument in call.iter_expressions()
    ):
        # Not a call, so the block: where its items do not read either, the
        # error is the one in them.
        return True
    return items is not None and not known and not comma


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


def _awaits_operand(p: ASQLParser, key_from: int, start: int) -> bool:
    """Whether the key read from `key_from` up to the `(` at `start` reads
    only because sqlglot lets an operand be missing (`a in`, `f() over`):
    with a name in place of the parenthesis, the name is taken for the
    operand. After a key that is whole, a name is the key's alias, or is
    not read at all."""
    tokens = p._tokens
    opening = tokens[start]
    tokens[start] = Token(
        TokenType.VAR,
        _OPERAND,
        opening.line,
        opening.col,
        opening.start,
        opening.end,
    )
    try:
        read = _read(p, "key and operand", key_from, start + 1, p._parse_expression)
    finally:
        tokens[start] = opening
    return read is not None and not (
        isinstance(read, exp.Alias) and read.alias == _OPERAND
    )


def _is_keyword(p: ASQLParser, token: t.Any) -> bool:
    """Whether `token` is a word the tokenizer has in its keyword table
    (`in`, `over`, `date`), and so not a name the user chose."""
    return (
        token.token_type != TokenType.VAR
        and token.text.upper() in p.dialect.tokenizer_class.KEYWORDS
    )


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
