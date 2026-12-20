"""Joins: `join` / `left join` / ... and their symbols.

from orders
& customers on orders.customer_id = customers.id     -- inner
&? refunds on refunds.order_id = orders.id            -- left
?& b   ?&? c   * d                                    -- right, full, cross
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.dialect.staging import read_by_name
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.diagnostics.joins import JOIN_OUTER_AFTER_WHERE
from asql.stdlib.operands import Joined

if t.TYPE_CHECKING:
    from asql.dialect.lowering import Lowering
    from asql.dialect.parser import ASQLParser


# The join types (`asql.stdlib.operands.JOIN_SYMBOLS`) as SQL's kinds.
_KINDS = {
    "inner": "INNER",
    "left": "LEFT",
    "right": "RIGHT",
    "full": "FULL OUTER",
    "cross": "CROSS",
}


def read(p: ASQLParser, join_type: str) -> Joined:
    """What follows the join word or symbol.

    The condition ends where the next step starts, a following symbolic join
    (`& other on ...`) included; `on user_id` alone is the foreign-key
    shorthand, expanded once the schema is known.
    """
    # `join b pivot ...`: the pivot is the next step, over the joined rows.
    # (Read with the table, as SQL has it, it would pivot `b` alone on some
    # targets and the whole join on others.)
    with p.pivots_as_steps():
        this = p._parse_table()
    if not this:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a table", after=p._prev.text)

    on_condition = None
    if p._match(TokenType.ON):
        if not p._curr or p.starts_join_step(p._index):
            p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after="on")
        on_condition = p.parse_step_expression()
        if on_condition is None:
            p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after="on")
    return Joined(join_type, this, on_condition)


def reads(
    join_type: str, then: tuple[str, ...] = ()
) -> t.Callable[[ASQLParser], t.Any]:
    """The `parse` half of a join of `join_type`, after the optional words
    `then` (`left [outer] join`)."""

    def parse(p: ASQLParser) -> Joined:
        for words in then:
            p._match_text_seq(*words.split())
        return read(p, join_type)

    return parse


def read_qmark(p: ASQLParser) -> Joined:
    """`&?` (left) or `?&` (right): one token type, told by its text."""
    return read(p, "left" if p._prev.text == "&?" else "right")


def join(_: Lowering, query: exp.Select, joined: Joined) -> exp.Select:
    """Write the join onto the SELECT."""
    this, kind = joined.table, _KINDS[joined.join_type]
    if kind in ("RIGHT", "FULL OUTER") and query.args.get("where"):
        if query.args.get("joins"):
            raise ASQLCompilationError.from_code(
                JOIN_OUTER_AFTER_WHERE, node=this, kind=kind.lower()
            )
        # A preceding `where` filters the left side before this join; leaving
        # it in the outer WHERE would also drop the null-extended rows.
        source = query.args["from_"].this
        filtered = exp.select("*").from_(source).where(query.args["where"].this)
        query.set("where", None)
        query.set(
            "from_",
            exp.From(
                this=exp.Subquery(
                    this=filtered,
                    alias=exp.TableAlias(this=read_by_name(source)),
                )
            ),
        )

    if not query.args.get("joins"):
        # Before the first join a bare column can only mean the FROM
        # source; pin it there so a joined table with the same column
        # name does not make the filter, or the order of the rows,
        # ambiguous.
        for clause in ("where", "order"):
            if query.args.get(clause):
                _qualify_with_source(query.args[clause], query.args["from_"].this)

    query.join(exp.Join(this=this, on=joined.on, kind=kind), copy=False)
    return query


def _qualify_with_source(where: exp.Where | exp.Order, source: exp.Expr) -> None:
    """Qualify the unqualified columns of ``where`` with ``source``'s name."""
    if not isinstance(source, (exp.Table, exp.Subquery)):
        return
    if not source.alias_or_name:
        return
    for column in where.find_all(exp.Column):
        if column.table or isinstance(column.this, exp.Star):
            continue
        if column.find_ancestor(exp.Select, exp.Where, exp.Order) is not where:
            continue  # belongs to a nested subquery
        column.set("table", read_by_name(source))
