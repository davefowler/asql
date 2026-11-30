"""The pipeline's own clauses: what SQL has, in FROM-first order.

These are the steps the pipeline parser cannot do without. Their parsing lives
on `ASQLParser` (they share its lookahead for where one step ends and the
next begins); what is declared here is how each is found and staged, through
the same `step` hook the sugar steps and plugins use.
"""

from __future__ import annotations

import typing as t

from sqlglot.tokens import TokenType

from asql.core import Plugin

plugin = Plugin("asql.pipeline")

Step = t.Callable[[t.Any, t.Any], t.Any]


def _clause(keyword: str, token: TokenType, parse: Step, **staging: t.Any) -> None:
    plugin.step(keyword, token=token, **staging)(parse)


# -- rows ---------------------------------------------------------------------

_clause("WHERE", TokenType.WHERE, lambda p, q: p._parse_asql_where(q))
_clause(
    "DISTINCT",
    TokenType.DISTINCT,
    lambda p, q: p._parse_asql_distinct(q),
    reads_output=False,
)

# -- columns ------------------------------------------------------------------

# A projection may follow a limit: it changes the columns, not the rows kept.
_clause(
    "SELECT", TokenType.SELECT, lambda p, q: p._parse_asql_select(q), after_limit=True
)

# -- grouping -----------------------------------------------------------------

_clause("GROUP BY", TokenType.GROUP_BY, lambda p, q: p._parse_asql_group_by(q))
# HAVING and QUALIFY complete the SELECT they follow.
_clause(
    "HAVING",
    TokenType.HAVING,
    lambda p, q: q.having(p._parse_assignment(), copy=False),
    reads_output=False,
)
_clause(
    "QUALIFY",
    TokenType.QUALIFY,
    lambda p, q: q.qualify(p._parse_assignment(), copy=False),
    reads_output=False,
)

# -- ordering and paging ------------------------------------------------------

_clause(
    "ORDER BY",
    TokenType.ORDER_BY,
    lambda p, q: p._parse_asql_order_by(q),
    reads_output=False,
)
_clause(
    "LIMIT",
    TokenType.LIMIT,
    lambda p, q: q.limit(p._parse_limit(skip_limit_token=True), copy=False),
    reads_output=False,
    after_limit=True,
)
_clause(
    "OFFSET",
    TokenType.OFFSET,
    lambda p, q: q.offset(p._parse_number(), copy=False),
    reads_output=False,
    after_limit=True,
)

# -- joins --------------------------------------------------------------------

_clause("JOIN", TokenType.JOIN, lambda p, q: p._parse_asql_join(q, kind="INNER"))
_clause(
    "LEFT",
    TokenType.LEFT,
    lambda p, q: p._parse_join_kind(q, "LEFT", ("JOIN", "OUTER JOIN")),
)
_clause(
    "RIGHT",
    TokenType.RIGHT,
    lambda p, q: p._parse_join_kind(q, "RIGHT", ("JOIN", "OUTER JOIN")),
)
_clause(
    "FULL",
    TokenType.FULL,
    lambda p, q: p._parse_join_kind(q, "FULL OUTER", ("OUTER", "JOIN")),
)
_clause(
    "CROSS", TokenType.CROSS, lambda p, q: p._parse_join_kind(q, "CROSS", ("JOIN",))
)

# Symbolic joins: `&` inner, `&?` left, `?&` right, `?&?` full, `*` cross.
_clause(
    "ASQL_INNER_JOIN", TokenType.AMP, lambda p, q: p._parse_asql_join(q, kind="INNER")
)
_clause(
    "ASQL_QMARK_JOIN", TokenType.QMARK_AMP, lambda p, q: p._parse_asql_qmark_join(q)
)
_clause(
    "ASQL_FULL_JOIN",
    TokenType.PLACEHOLDER,
    lambda p, q: p._parse_asql_join(q, kind="FULL OUTER"),
    # `?` alone is a placeholder or the ternary operator.
    guard=lambda p: p._curr.text == "?&?",
)
_clause(
    "ASQL_CROSS_JOIN",
    TokenType.STAR,
    lambda p, q: p._parse_asql_join(q, kind="CROSS"),
    # `*` starts a cross join only before a table name; else it is `select *`
    # or multiplication.
    guard=lambda p: bool(p._next and p._next.token_type == TokenType.VAR),
)

# -- naming a stage -----------------------------------------------------------

# `stash as name` names the query so far; it may follow a limit and may trail
# a SELECT-first query.
plugin.step("STASH", reads_output=False, after_limit=True, trailing=True)(
    lambda p, q: p._parse_asql_stash(q)
)
