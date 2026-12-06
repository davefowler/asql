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


def _output_column(projection: exp.Expr) -> exp.Column:
    """The column a query that reads `projection`'s select names it by."""
    name = projection.args.get("alias") if isinstance(projection, exp.Alias) else None
    if name is None and isinstance(projection, exp.Column):
        name = projection.this
    if not isinstance(name, exp.Identifier):
        name = exp.to_identifier(projection.alias_or_name)
    return exp.Column(this=name.copy())


def _stage_in_order(p: ASQLParser, query: exp.Query, step: str) -> exp.Query:
    """Close `query` into a stage for a second `limit` or `offset`, which
    cuts its rows in the order it had.

    A stage has no order of its own, so the ordering is given again on the
    query that reads it: `order by x limit 3 limit 2` is the first two of
    the three by `x`. It has to be the ordering the stage sorted by:

    - a key that is the same read against the stage's output (the column
      itself, or the alias the key named) is repeated by name;
    - a key of input columns the output does not hold under their names
      (`order by x select -x as x`, `order by x select x * 2 as y`) is
      computed in the stage as a column of its own (`_o`, or `_o2`, ...:
      a name the query does not have), and the reading query selects the
      stage's other columns and sorts by that one;
    - where neither can be done the query is refused (`ERR-ORDER-NOT-KEPT`).

    A random order is not given again: it would be drawn a second time.
    """
    order = query.args.get("order")
    if order is None or not isinstance(query, exp.Select) or order.find(exp.Rand):
        return p.close_stage(query)
    reads_input = bool(order.meta.get(staging.ORDER_BEFORE_PROJECTION))
    readings = [
        staging.output_reading(query, ordered.this, reads_input)
        for ordered in order.expressions
    ]
    outside = exp.Order(expressions=[ordered.copy() for ordered in order.expressions])
    for column in outside.find_all(exp.Column):
        column.set("table", None)
    if all(reading == "name" for reading in readings):
        staged = p.close_stage(query)
        staged.set("order", outside)
        return staged

    def refuse(key: exp.Expr, why: str) -> t.NoReturn:
        p.raise_coded(
            dx.ORDER_NOT_KEPT,
            error=ASQLCompilationError,
            step=step,
            key=key.sql(dialect=p.dialect),
            why=why,
        )

    first = next(
        ordered.this
        for ordered, reading in zip(order.expressions, readings, strict=True)
        if reading != "name"
    )
    if None in readings:
        key = order.expressions[readings.index(None)].this
        refuse(key, "it reads a column of the select and one the select leaves out")
    if query.args.get("distinct"):
        refuse(first, "the `distinct` rows do not have it")
    if query.args.get("group"):
        refuse(first, "the grouped rows do not have it")
    projections = list(query.expressions)
    if any(projection.is_star for projection in projections):
        refuse(first, "the rows of a `*` do not have it under one name")
    if not all(projection.alias_or_name for projection in projections):
        refuse(first, "the select leaves it out, and has a column without a name")

    carried: list[exp.Expr] = []
    for ordered, kept, reading in zip(
        order.expressions, outside.expressions, readings, strict=True
    ):
        if reading == "carry":
            # A name nothing in the query reads or outputs, so far or (it
            # is in the tree once added) for the next key.
            name = staging.helper_name(query, "_o", p.setting("schema"))
            carried.append(staging.carried_key(ordered.this, name))
            kept.set("this", exp.column(name))
            query.set("expressions", [*carried, *projections])
    # The carried keys are marked: alias reuse does not offer them to the
    # projections after them, nor read a name in them as an earlier alias.
    staged = p.close_stage(query)
    staged.set("expressions", [_output_column(each) for each in projections])
    staged.set("order", outside)
    return staged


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
        query = _stage_in_order(p, query, "limit")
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
        query = _stage_in_order(p, query, "offset")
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
        query.set("distinct", distinct_)

    p.apply_star_column_override(expressions, staging.pipe_cte_output_columns(query))

    return query.select(*expressions, append=False, copy=False)


def distinct(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse DISTINCT / DISTINCT ON (...) for ASQL pipelines."""
    distinct_ = _parse_distinct(p)
    query = _past_a_distinct_on(p, query)
    query.set("distinct", distinct_)
    return query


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
    alias_name = alias.name
    passthrough = staging.passthrough_cte_name(query)
    if passthrough is not None and AUTO_CTE_RE.fullmatch(passthrough):
        # `extend x as y stash as foo`: the extend already closed its stage
        # into __tmpN, so name that CTE instead of chaining `foo AS (SELECT *
        # FROM __tmpN)` behind it.
        with_ = query.args["with_"]
        with_.expressions[-1].set(
            "alias", exp.TableAlias(this=exp.to_identifier(alias_name))
        )
        query.args["from_"].this.set("this", exp.to_identifier(alias_name))
        stashed: exp.Query = query
    else:
        stashed = p.close_stage(query, alias_name)
    stashed.meta[STASHED] = True
    return stashed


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


def _clause(keyword: str, token: TokenType, parse: Step, **staging: t.Any) -> None:
    doc, example = _DOCS.get(keyword, (None, ""))
    plugin.step(keyword, token=token, doc=doc, example=example, **staging)(parse)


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
_clause(
    "ASQL_INNER_JOIN",
    TokenType.AMP,
    lambda p, q: joins.join(p, q, kind="INNER"),
    **_JOINS,
)
_clause("ASQL_QMARK_JOIN", TokenType.QMARK_AMP, joins.qmark_join, **_JOINS)
_clause(
    "ASQL_FULL_JOIN",
    TokenType.PLACEHOLDER,
    lambda p, q: joins.join(p, q, kind="FULL OUTER"),
    **_JOINS,
    # `?` alone is a placeholder or the ternary operator.
    guard=lambda p: p._curr.text == "?&?",
)
_clause(
    "ASQL_CROSS_JOIN",
    TokenType.STAR,
    lambda p, q: joins.join(p, q, kind="CROSS"),
    **_JOINS,
    # `*` starts a cross join only before a table name; else it is `select *`
    # or multiplication.
    guard=lambda p: bool(p._next and p._next.token_type == TokenType.VAR),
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
)(stash)
