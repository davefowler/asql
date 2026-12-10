"""The pipeline's own clauses: what SQL has, in FROM-first order.

These are the steps the pipeline parser cannot do without, registered through
the same `step` hook the sugar steps and plugins use. `group by` and the
joins are larger and live in `grouping.py` and `joins.py`; the rest are here.
A clause reads its payload up to where the next step starts with the
parser's payload readers (`parse_step_expression`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Plugin
from asql.dialect import staging
from asql.dialect.staging import AUTO_CTE_RE, STASHED
from asql.errors import ASQLCompilationError
from asql.stdlib import grouping, joins
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.writing import (
    clauses,
    grouping as written_grouping,
    joins as written_joins,
)

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.pipeline")

Step = t.Callable[[t.Any, t.Any], t.Any]


def where(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse WHERE clause."""
    condition = p.parse_step_expression()
    if not condition:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after="where")
    return query.where(condition, copy=False)


def _number(p: ASQLParser, after: str) -> exp.Expr:
    number = p._parse_number()
    if number is None:
        p.raise_coded(dx.MISSING_NUMBER, after=after)
    return t.cast(exp.Expr, number)


def limit(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`limit N`. On a query that has a limit already it reads the rows that
    one kept, as any other step after a limit does: `limit 2 limit 10` is two
    rows. (`query.limit()` would replace the first, a step's own included.)
    """
    if not p._curr:
        p.raise_coded(dx.MISSING_NUMBER, after="limit")
    limit_ = p._parse_limit(skip_limit_token=True)
    if limit_ is None:
        p.raise_coded(dx.MISSING_NUMBER, after="limit")
    if (
        query.args.get("limit")
        or query.meta.get(staging.PAGED_BY_STEP)
        or (query.args.get("offset") and _is_a_share(limit_))
    ):
        query = p.close_stage(query)
    return query.limit(limit_, copy=False)


def _is_a_share(limit_: exp.Expr | None) -> bool:
    """`limit 50%`: a share of the rows it is given, not a count. Beside an
    OFFSET, SQL takes the share of all the rows and skips after."""
    options = limit_.args.get("limit_options") if limit_ is not None else None
    return options is not None and bool(options.args.get("percent"))


def offset(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`offset N`. With the `limit` before or after it, it is SQL's pair
    (skip N, then keep); a second offset skips rows of what the first left."""
    number = _number(p, "offset")
    if (
        query.args.get("offset")
        or query.meta.get(staging.PAGED_BY_STEP)
        or _is_a_share(query.args.get("limit"))
    ):
        query = p.close_stage(query)
    return query.offset(number, copy=False)


def order_by(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse ORDER BY with ASQL's -column DESC shorthand.

    Note: ORDER BY is tokenized as a single token, so BY is already consumed.
    """
    if not p._curr:
        p.raise_coded(
            dx.MISSING_EXPRESSION, what="a column or expression", after="order by"
        )
    expressions = p._parse_csv(p._parse_ordered)
    order = p.expression(exp.Order(expressions=expressions))
    return query.order_by(order, copy=False)


def select(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`select expression, ...`, or `select distinct ...`.

    A projection of one row at a time may follow a `limit` or an `order by`.
    One with an aggregate folds the rows so far as a `group by` does, and one
    with a window function reads them all: `limit 3 select count(*)` counts
    three rows. (Not the `select` of a `group by k`, which is that
    grouping's projection.)
    """
    distinct_ = _parse_distinct(p) if p._match(TokenType.DISTINCT) else None
    expressions = p.parse_step_projections()
    if not expressions:
        p.raise_coded(
            dx.MISSING_EXPRESSION, what="at least one expression", after="select"
        )
    if not query.args.get("group"):
        if any(staging.has_aggregate(each) for each in expressions):
            query = p.stage_for(query, "group")
        elif any(each.find(exp.Window, *staging.WINDOW_ONLY) for each in expressions):
            query = p.stage_for(query, "window")
    if distinct_ is not None:
        # `limit 2 select distinct a`: the distinct `a` of the two rows.
        query = _past_a_distinct_on(p, p.stage_for(query, "distinct"))
        if not distinct_.args.get("on"):
            query = _without_an_order_it_loses(p, query, expressions)
        query.set("distinct", distinct_)

    p.apply_star_column_override(expressions, staging.pipe_cte_output_columns(query))

    return query.select(*expressions, append=False, copy=False)


def distinct(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse DISTINCT / DISTINCT ON (...) for ASQL pipelines."""
    distinct_ = _parse_distinct(p)
    query = _past_a_distinct_on(p, query)
    if not distinct_.args.get("on"):
        query = _without_an_order_it_loses(p, query, query.expressions)
    query.set("distinct", distinct_)
    return query


def _without_an_order_it_loses(
    p: ASQLParser, query: exp.Query, projections: t.Sequence[exp.Expr]
) -> exp.Query:
    """`query`, about to be made DISTINCT on `projections`, without an
    ordering those rows cannot keep (`staging.distinct_keeps_order`): one
    carried for a stage ends, and one written on the query stays in the
    stage it is closed into."""
    if query.args.get("order") is None and staging.stage_order(query) is not None:
        # The ordering of the stage the rows are read from.
        try:
            carried = staging.ordering_of(t.cast(exp.Select, query))
        except staging.OrderNotKept:
            carried = None
        if carried is None or not staging.distinct_keeps_order(carried, projections):
            staging.end_stage_order(query)
        return query
    order = query.args.get("order")
    if order is None or staging.distinct_keeps_order(order, projections):
        return query
    return p.close_stage(query, ordered=False)


def _past_a_distinct_on(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`distinct on (k) distinct`: the second reads the row kept for each
    `k`, so the first is closed into a stage. (A plain `distinct` before
    another changes nothing the second would not, and stays.)"""
    earlier = query.args.get("distinct")
    if earlier is not None and earlier.args.get("on"):
        return p.close_stage(query)
    return query


def _parse_distinct(p: ASQLParser) -> exp.Distinct:
    """What follows the word `distinct`: nothing, or `on (column, ...)`."""
    if not p._match(TokenType.ON):
        return exp.Distinct()
    on_columns = p._parse_wrapped_csv(p._parse_column)
    if not on_columns:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column list", after="distinct on")
    return exp.Distinct(on=exp.Tuple(expressions=on_columns))


def having(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`having condition`: a filter on the groups of the `group by` this
    SELECT has. With none there are no groups, and a HAVING printed anyway
    would be applied to a `group by` written after it."""
    keyword = p._prev
    condition = staging.condition(p, "having")
    if not query.args.get("group"):
        raise p.coded_error(
            dx.HAVING_WITHOUT_GROUP,
            token=keyword,
            error=ASQLCompilationError,
            found=(
                "the rows it reads are those of a stage"
                if staging.passthrough_cte_name(query)
                else "there is none before it"
            ),
        )
    return t.cast(exp.Select, query).having(condition, copy=False)


def stash(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse STASH AS clause for CTEs."""
    if not p._match(TokenType.ALIAS):  # AS
        p.raise_coded(dx.MISSING_KEYWORD, keyword="as", after="`stash`")

    alias = p._parse_id_var()
    if alias is None:
        p.raise_coded(dx.MISSING_NAME, what="a name for the CTE", after="stash as")

    # Create CTE and continue with SELECT * FROM cte
    # Pass the alias name as a string, not TableAlias, so that the staging
    # creates a proper Table node in FROM (not TableAlias). This is needed for
    # eliminate_ctes to correctly handle the CTE reference.
    # As SQL text: the name keeps the quotes it was written with.
    alias_name = alias.sql(comments=False)
    passthrough = staging.passthrough_cte_name(query)
    # The pipeline closed that stage itself and no `stash as` named it, so
    # nothing else reads it by its name. (`from __tmp1 stash as s`, a
    # pipeline of its own, and `stash as __tmp1 stash as s` keep `__tmp1`
    # for whatever reads it.)
    own_stage = (
        passthrough is not None
        and AUTO_CTE_RE.fullmatch(passthrough) is not None
        and bool(query.meta.get(staging.READS_ITS_STAGE))
        and not query.meta.get(STASHED)
    )
    # `order by x select -x as x stash as s`: the rows are sorted by a key
    # they do not have. The stage that carries it is the compiler's
    # (`__tmp1`), `s` is those rows without the key's column, and the
    # pipeline goes on reading `__tmp1`, in order. Not for a stage named as
    # the compiler names its own: that is a compiled query printed back,
    # and is the compiler's stage.
    hides = not AUTO_CTE_RE.fullmatch(alias.name) and staging.needs_a_helper(query)
    stashed: exp.Query
    if own_stage and hides:
        # The stage that carries the key is closed already.
        stashed = query
        _name_the_rows(stashed, alias)
    elif own_stage:
        # `extend x as y stash as foo`: the extend already closed its stage
        # into __tmpN, so name that CTE instead of chaining `foo AS (SELECT *
        # FROM __tmpN)` behind it.
        with_ = query.args["with_"]
        with_.expressions[-1].set("alias", exp.TableAlias(this=alias.copy()))
        query.args["from_"].this.set("this", alias.copy())
        if staging.stage_order(query) == passthrough:
            query.meta[staging.ORDER_OF_STAGE] = alias.name
        stashed = query
    elif hides:
        stashed = p.close_stage(query)
        _name_the_rows(stashed, alias)
    else:
        stashed = p.close_stage(query, alias_name)
    stashed.meta[STASHED] = True
    return stashed


def _name_the_rows(stashed: exp.Query, name: exp.Expr) -> None:
    """Add `name AS (SELECT * FROM stage)` for the stage `stashed` reads in
    order, as the rows of that stage without the columns the compiler gave
    it to be sorted by (`staging.HIDES_HELPERS_OF`)."""
    rows = stashed.copy()
    rows.set("with_", None)
    rows.meta.pop(staging.ORDER_OF_STAGE, None)
    rows.meta[staging.HIDES_HELPERS_OF] = rows.args["from_"].this.name
    # The name as written: it keeps its quotes.
    named = exp.CTE(this=rows, alias=exp.TableAlias(this=name.copy()))
    named.meta[staging.STAGE] = True
    stashed.args["with_"].append("expressions", named)
    # The pipeline goes on reading the stage as `name`: `s.id` after
    # `stash as s` is a column of these rows.
    stashed.args["from_"].this.set("alias", exp.TableAlias(this=name.copy()))
    stashed.meta[staging.STASHED_AS_IS] = stashed.sql()


_JOIN = "orders.customer_id = customers.id"

# keyword → (one line, one runnable query), for editors and the generated
# skill. The symbol spellings (ASQL_...) are described with their word form.
_DOCS: dict[str, tuple[str, str]] = {
    "WHERE": (
        "Keep the rows where a condition holds; after `group by` it filters "
        "the grouped rows.",
        "from users where status = 'active' where age >= 18",
    ),
    "DISTINCT": (
        "Drop duplicate rows.",
        "from events select user_id, event_type distinct",
    ),
    "SELECT": (
        "Choose the output columns; without it every column is kept.",
        "from users select name, email",
    ),
    "GROUP BY": (
        "Aggregate: `group by key, ... ( aggregate, ... )`; the keys are output "
        "columns already.",
        "from orders group by region (sum(amount) as revenue, # as orders)",
    ),
    "HAVING": (
        "Filter the groups of the `group by` it follows (a `where` there does "
        "the same).",
        "from orders group by region (sum(amount) as revenue) having revenue > 1000",
    ),
    "QUALIFY": (
        "Filter on the result of a window function.",
        "from orders select *, "
        "row_number() over (partition by customer_id order by -created_at) as nth "
        "qualify nth = 1",
    ),
    "ORDER BY": (
        "Sort the rows; `-col` sorts descending.",
        "from orders order by -amount, created_at",
    ),
    "LIMIT": (
        "Keep the first N rows; a second `limit` keeps rows of those.",
        "from orders order by -amount limit 10",
    ),
    "OFFSET": (
        "Skip the first N rows.",
        "from orders order by id limit 10 offset 20",
    ),
    "JOIN": (
        "Inner join: `join t on condition`, or `& t on condition`; with a "
        "schema that relates the tables, `on` can be left out.",
        f"from orders join customers on {_JOIN}",
    ),
    "LEFT": (
        "Left join, `left join t on ...` or `&? t on ...`: keeps unmatched left rows.",
        f"from orders left join customers on {_JOIN}",
    ),
    "RIGHT": (
        "Right join, `right join t on ...` or `?& t on ...`: keeps unmatched "
        "right rows.",
        f"from orders right join customers on {_JOIN}",
    ),
    "FULL": (
        "Full outer join, `full join t on ...` or `?&? t on ...`: keeps "
        "unmatched rows of both sides.",
        f"from orders full join customers on {_JOIN}",
    ),
    "CROSS": (
        "Cross join, every pairing of rows: `cross join t`, or `* t`.",
        "from users cross join products",
    ),
}


# keyword → how the clause is written back, as ASQL and as the visual JSON
# (`asql/stdlib/writing/`). A join is one kind of clause under every word and
# symbol: `join` is the one found where nothing says which was written.
_WRITTEN: dict[str, dict[str, t.Any]] = {
    "WHERE": clauses.WHERE,
    "DISTINCT": clauses.DISTINCT,
    "SELECT": clauses.SELECT,
    "GROUP BY": written_grouping.GROUP_BY,
    "HAVING": clauses.HAVING,
    "QUALIFY": clauses.QUALIFY,
    "ORDER BY": clauses.ORDER_BY,
    "LIMIT": clauses.LIMIT,
    "OFFSET": clauses.OFFSET,
    "JOIN": written_joins.JOIN,
    **dict.fromkeys(
        ("LEFT", "RIGHT", "FULL", "CROSS", "ASQL_INNER_JOIN", "ASQL_QMARK_JOIN")
        + ("ASQL_FULL_JOIN", "ASQL_CROSS_JOIN"),
        written_joins.JOIN_WORD,
    ),
}


def _clause(keyword: str, token: TokenType, parse: Step, **staging: t.Any) -> None:
    doc, example = _DOCS.get(keyword, (None, ""))
    written = _WRITTEN.get(keyword, {})
    plugin.step(keyword, token=token, doc=doc, example=example, **staging, **written)(
        parse
    )


# -- rows ---------------------------------------------------------------------

_clause("WHERE", TokenType.WHERE, where, writes=("where",))
_clause(
    "DISTINCT",
    TokenType.DISTINCT,
    distinct,
    writes=("distinct",),
)

# -- columns ------------------------------------------------------------------

# A projection may follow a limit: it changes the columns, not the rows kept.
_clause("SELECT", TokenType.SELECT, select, writes=("projection",))

# -- grouping -----------------------------------------------------------------

_clause("GROUP BY", TokenType.GROUP_BY, grouping.group_by, writes=("group",))
# `|> GROUP BY` of sqlglot's pipe syntax reads the same keys.
plugin.table("PIPE_SYNTAX_TRANSFORM_PARSERS", "GROUP BY", grouping.pipe_group_by)
# HAVING and QUALIFY complete the SELECT they follow.
_clause(
    "HAVING",
    TokenType.HAVING,
    having,
    writes=("having",),
)
_clause(
    "QUALIFY",
    TokenType.QUALIFY,
    lambda p, q: q.qualify(staging.condition(p, "qualify"), copy=False),
    writes=("qualify",),
)

# -- ordering and paging ------------------------------------------------------

_clause(
    "ORDER BY",
    TokenType.ORDER_BY,
    order_by,
    writes=("order",),
)
_clause(
    "LIMIT",
    TokenType.LIMIT,
    limit,
    writes=(),
)
_clause(
    "OFFSET",
    TokenType.OFFSET,
    offset,
    writes=(),
)

# -- joins --------------------------------------------------------------------

_JOINS: dict[str, t.Any] = {"writes": ("joins",)}

_clause("JOIN", TokenType.JOIN, lambda p, q: joins.join(p, q, kind="INNER"), **_JOINS)
_clause(
    "LEFT",
    TokenType.LEFT,
    lambda p, q: joins.join_kind(p, q, "LEFT", ("JOIN", "OUTER JOIN")),
    **_JOINS,
)
_clause(
    "RIGHT",
    TokenType.RIGHT,
    lambda p, q: joins.join_kind(p, q, "RIGHT", ("JOIN", "OUTER JOIN")),
    **_JOINS,
)
_clause(
    "FULL",
    TokenType.FULL,
    lambda p, q: joins.join_kind(p, q, "FULL OUTER", ("OUTER", "JOIN")),
    **_JOINS,
)
_clause(
    "CROSS",
    TokenType.CROSS,
    lambda p, q: joins.join_kind(p, q, "CROSS", ("JOIN",)),
    **_JOINS,
)

# Symbolic joins: `&` inner, `&?` left, `?&` right, `?&?` full, `*` cross.
# Spellings of the joins above: no entry of their own where steps are listed.
_SYMBOL: dict[str, t.Any] = {**_JOINS, "listed": False}
_clause(
    "ASQL_INNER_JOIN",
    TokenType.AMP,
    lambda p, q: joins.join(p, q, kind="INNER"),
    **_SYMBOL,
)
_clause("ASQL_QMARK_JOIN", TokenType.QMARK_AMP, joins.qmark_join, **_SYMBOL)
_clause(
    "ASQL_FULL_JOIN",
    TokenType.PLACEHOLDER,
    lambda p, q: joins.join(p, q, kind="FULL OUTER"),
    **_SYMBOL,
    # `?` alone is a placeholder or the ternary operator.
    guard=lambda p: p._curr.text == "?&?",
)
_clause(
    "ASQL_CROSS_JOIN",
    TokenType.STAR,
    lambda p, q: joins.join(p, q, kind="CROSS"),
    **_SYMBOL,
    # `*` starts a cross join only before a table name, bare or quoted; else it is `select *`
    # or multiplication.
    guard=lambda p: bool(
        p._next and p._next.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
    ),
)

# -- naming a stage -----------------------------------------------------------

# `stash as name` names the query so far; it may follow a limit and may trail
# a SELECT-first query.
plugin.step(
    "STASH",
    writes=(),
    starts_with=("AS",),
    trailing=True,
    doc="`stash as name`: name the query so far as a CTE, to read it again later.",
    example="from users where is_active stash as active_users "
    "group by country (# as users)",
    **clauses.STASH,
)(stash)
