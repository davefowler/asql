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

from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.diagnostics.joins import JOIN_OUTER_AFTER_WHERE

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser


def join(p: ASQLParser, query: exp.Select, kind: str = "INNER") -> exp.Select:
    """`<join> table [as alias] [on condition]`, the join word or symbol
    already consumed.

    The condition ends where the next step starts, a following symbolic join
    (`& other on ...`) included; `on user_id` alone is the foreign-key
    shorthand, expanded once the schema is known.
    """
    this = p._parse_table()
    if not this:
        return query

    on_condition = None
    if p._match(TokenType.ON):
        if not p._curr or p.starts_join_step(p._index):
            p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after="on")
        on_condition = p.parse_step_expression()
        if on_condition is None:
            p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after="on")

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
                    alias=exp.TableAlias(this=_name_of(source)),
                )
            ),
        )

    elif query.args.get("where") and not query.args.get("joins"):
        # Before the first join a bare column can only mean the FROM
        # source; pin it there so a joined table with the same column
        # name does not make the filter ambiguous.
        _qualify_with_source(query.args["where"], query.args["from_"].this)

    # Build the join
    join = exp.Join(this=this, on=on_condition, kind=kind)
    query.join(join, copy=False)
    return query


def _name_of(source: exp.Expr) -> exp.Identifier:
    """The name `source` is read by (its alias, else its name), quoted as
    it was written."""
    alias = source.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else alias
    if not isinstance(name, exp.Identifier) and isinstance(source, exp.Table):
        name = source.this
    if isinstance(name, exp.Identifier):
        return name.copy()
    return exp.to_identifier(source.alias_or_name)


def _qualify_with_source(where: exp.Where, source: exp.Expr) -> None:
    """Qualify the unqualified columns of ``where`` with ``source``'s name."""
    if not isinstance(source, (exp.Table, exp.Subquery)):
        return
    if not source.alias_or_name:
        return
    for column in where.find_all(exp.Column):
        if column.table or isinstance(column.this, exp.Star):
            continue
        if column.find_ancestor(exp.Select, exp.Where) is not where:
            continue  # belongs to a nested subquery
        column.set("table", _name_of(source))


def join_kind(
    p: ASQLParser, query: exp.Query, kind: str, skip_keywords: tuple[str, ...] = ()
) -> exp.Query:
    """Parse join with specified kind after consuming optional keywords."""
    for kw in skip_keywords:
        p._match_text_seq(*kw.split())
    return join(p, t.cast(exp.Select, query), kind=kind)


def qmark_join(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse &? (LEFT) or ?& (RIGHT) join based on previous token."""
    prev = p._tokens[p._index - 1].text if p._index > 0 else ""
    return join(p, t.cast(exp.Select, query), kind="LEFT" if prev == "&?" else "RIGHT")
