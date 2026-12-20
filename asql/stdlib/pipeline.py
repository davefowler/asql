"""The pipeline's own clauses: what SQL has, in FROM-first order.

These are the steps the pipeline parser cannot do without, registered through
the same `step` hook the sugar steps and plugins use. `group by` and the
joins are larger and live in `grouping.py` and `joins.py`; the rest are here.

Each says what its operands are, as a shape (`asql.core.shapes`) or with a
`parse` half that returns a record of `asql.stdlib.operands`, and the
function of the step's name writes them onto the SELECT being built when
the pipeline is lowered. How each is found in a SELECT that was never ASQL
is in `asql/stdlib/writing/`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Foreign, Plugin
from asql.core.shapes import Operands
from asql.dialect import staging
from asql.dialect.parser import ASQLParser
from asql.dialect.staging import AUTO_CTE_RE
from asql.errors import ASQLCompilationError
from asql.stdlib import (
    grouping,
    joins,
    shapes as _kinds,  # noqa: F401 (the kinds of operand the shapes here name)
)
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.operands import (
    JOIN_SYMBOLS,
    Limited,
    Projection,
    grouping_printer,
    print_join,
    print_limit,
    print_select,
)
from asql.stdlib.writing import (
    clauses,
    grouping as raised_grouping,
    joins as raised_joins,
)

if t.TYPE_CHECKING:
    from asql.dialect.lowering import Lowering

plugin = Plugin("asql.pipeline")

Apply = t.Callable[[t.Any, t.Any, t.Any], t.Any]


def where(_: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    return query.where(written.condition, copy=False)


def read_limit(p: ASQLParser) -> Limited:
    limit_ = p._parse_limit(skip_limit_token=True) if p._curr else None
    if limit_ is None:
        p.raise_coded(dx.MISSING_NUMBER, after="limit")
    options = limit_.args.get("limit_options")
    return Limited(
        limit_.expression,
        percent=bool(options and options.args.get("percent")),
        ties=bool(options and options.args.get("with_ties")),
        skip=limit_.args.get("offset"),
    )


def limit(lowering: Lowering, query: exp.Query, written: Limited) -> exp.Query:
    """`limit N`. On a query that has a limit already it reads the rows that
    one kept, as any other step after a limit does: `limit 2 limit 10` is two
    rows. (`query.limit()` would replace the first, a step's own included.)
    """
    options = (
        exp.LimitOptions(percent=written.percent, rows=False, with_ties=written.ties)
        if written.percent or written.ties
        else None
    )
    limit_ = exp.Limit(expression=written.count, limit_options=options)
    skips = written.skip is not None
    if (
        query.args.get("limit")
        or lowering.built.paged_by_step
        or (query.args.get("offset") and (written.percent or skips))
    ):
        query = lowering.close_stage(query)
    if written.skip is not None:
        # `limit 5, 10` is `limit 10 offset 5`. `LIMIT 5, 10` is MySQL's
        # spelling, and no other database reads it.
        query.offset(written.skip, copy=False)
    return query.limit(limit_, copy=False)


def _is_a_share(limit_: exp.Expr | None) -> bool:
    """`limit 50%`: a share of the rows it is given, not a count. Beside an
    OFFSET, SQL takes the share of all the rows and skips after."""
    options = limit_.args.get("limit_options") if limit_ is not None else None
    return options is not None and bool(options.args.get("percent"))


def offset(lowering: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    """`offset N`. With the `limit` before or after it, it is SQL's pair
    (skip N, then keep); a second offset skips rows of what the first left."""
    if (
        query.args.get("offset")
        or lowering.built.paged_by_step
        or _is_a_share(query.args.get("limit"))
    ):
        query = lowering.close_stage(query)
    return query.offset(written.count, copy=False)


def order_by(_: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    return query.order_by(exp.Order(expressions=written.expressions), copy=False)


def read_select(p: ASQLParser) -> Projection:
    distinct_ = bool(p._match(TokenType.DISTINCT))
    on = None
    if distinct_ and p._match(TokenType.ON):
        on = p._parse_wrapped_csv(p._parse_column)
        if not on:
            p.raise_coded(
                dx.MISSING_EXPRESSION, what="a column list", after="distinct on"
            )
    expressions = p.parse_step_projections()
    if not expressions:
        p.raise_coded(
            dx.MISSING_EXPRESSION, what="at least one expression", after="select"
        )
    return Projection(expressions, distinct_, on)


def select(lowering: Lowering, query: exp.Query, written: Projection) -> exp.Query:
    """`select expression, ...`, or `select distinct ...`.

    A projection of one row at a time may follow a `limit` or an `order by`.
    One with an aggregate folds the rows so far as a `group by` does, and one
    with a window function reads them all: `limit 3 select count(*)` counts
    three rows. (Not the `select` of a `group by k`, which is that
    grouping's projection.)
    """
    expressions = written.columns
    distinct_ = _distinct(written.on) if written.distinct else None
    if not query.args.get("group"):
        if any(staging.has_aggregate(each) for each in expressions):
            query = lowering.stage_for(query, "group")
        elif any(each.find(exp.Window, *staging.WINDOW_ONLY) for each in expressions):
            query = lowering.stage_for(query, "window")
    if distinct_ is not None:
        # `limit 2 select distinct a`: the distinct `a` of the two rows.
        query = _past_a_distinct_on(lowering, lowering.stage_for(query, "distinct"))
        if not distinct_.args.get("on"):
            query = _without_an_order_it_loses(lowering, query, expressions)
        query.set("distinct", distinct_)

    ASQLParser.apply_star_column_override(
        expressions, staging.pipe_cte_output_columns(query)
    )

    return query.select(*expressions, append=False, copy=False)


def _distinct(on: list[exp.Expr] | None) -> exp.Distinct:
    return exp.Distinct(on=exp.Tuple(expressions=on)) if on else exp.Distinct()


def distinct(lowering: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    """`distinct`, or `distinct on (...)`."""
    distinct_ = _distinct(written.on)
    query = _past_a_distinct_on(lowering, query)
    if not distinct_.args.get("on"):
        query = _without_an_order_it_loses(lowering, query, query.expressions)
    query.set("distinct", distinct_)
    return query


def _without_an_order_it_loses(
    lowering: Lowering, query: exp.Query, projections: t.Sequence[exp.Expr]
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
            lowering.no_order(query)
        return query
    order = query.args.get("order")
    if order is None or staging.distinct_keeps_order(order, projections):
        return query
    return lowering.close_stage(query, ordered=False)


def _past_a_distinct_on(lowering: Lowering, query: exp.Query) -> exp.Query:
    """`distinct on (k) distinct`: the second reads the row kept for each
    `k`, so the first is closed into a stage. (A plain `distinct` before
    another changes nothing the second would not, and stays.)"""
    earlier = query.args.get("distinct")
    if earlier is not None and earlier.args.get("on"):
        return lowering.close_stage(query)
    return query


def having(lowering: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    """`having condition`: a filter on the groups of the `group by` this
    SELECT has. With none there are no groups, and a HAVING printed anyway
    would be applied to a `group by` written after it."""
    if not query.args.get("group"):
        raise lowering.coded_error(
            dx.HAVING_WITHOUT_GROUP,
            token=lowering.step.at,
            error=ASQLCompilationError,
            found=(
                "the rows it reads are those of a stage"
                if staging.passthrough_cte_name(query)
                else "there is none before it"
            ),
        )
    return t.cast(exp.Select, query).having(written.condition, copy=False)


def stash(lowering: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    """`stash as name`: the query so far is the CTE `name`, and the steps
    after it read `select * from name`."""
    # Pass the alias name as a string, not TableAlias, so that the staging
    # creates a proper Table node in FROM (not TableAlias). This is needed for
    # eliminate_ctes to correctly handle the CTE reference.
    # As SQL text: the name keeps the quotes it was written with.
    alias: exp.Expr = written.name
    alias_name = alias.sql(comments=False)
    passthrough = staging.passthrough_cte_name(query)
    # The pipeline closed that stage itself and no `stash as` named it, so
    # nothing else reads it by its name. (`from __tmp1 stash as s`, a
    # pipeline of its own, and `stash as __tmp1 stash as s` keep `__tmp1`
    # for whatever reads it.)
    own_stage = (
        passthrough is not None
        and AUTO_CTE_RE.fullmatch(passthrough) is not None
        and lowering.built.own_stage
        and not lowering.built.stashed
    )
    # The stage being named is not a second CTE of the name.
    taken = {
        cte.alias.lower()
        for cte in (query.args["with_"].expressions if query.args.get("with_") else ())
    } - ({passthrough.lower()} if own_stage and passthrough else set())
    if alias.name.lower() in taken:
        raise ASQLCompilationError.from_code(
            dx.STASH_NAME_TAKEN, node=alias, name=alias.name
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
        lowering.built.stashed_as = _name_the_rows(stashed, alias)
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
        stashed = lowering.close_stage(query)
        lowering.built.stashed_as = _name_the_rows(stashed, alias)
    else:
        stashed = lowering.close_stage(query, alias_name)
    lowering.built.stashed = True
    return stashed


def _name_the_rows(stashed: exp.Query, name: exp.Expr) -> str:
    """Add `name AS (SELECT * FROM stage)` for the stage `stashed` reads in
    order, as the rows of that stage without the columns the compiler gave
    it to be sorted by (`staging.HIDES_HELPERS_OF`). Returns the SQL of
    `stashed` as that leaves it."""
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
    return stashed.sql()


_ON = "orders.customer_id = customers.id"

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
        f"from orders join customers on {_ON}",
    ),
    "LEFT": (
        "Left join, `left join t on ...` or `&? t on ...`: keeps unmatched left rows.",
        f"from orders left join customers on {_ON}",
    ),
    "RIGHT": (
        "Right join, `right join t on ...` or `?& t on ...`: keeps unmatched "
        "right rows.",
        f"from orders right join customers on {_ON}",
    ),
    "FULL": (
        "Full outer join, `full join t on ...` or `?&? t on ...`: keeps "
        "unmatched rows of both sides.",
        f"from orders full join customers on {_ON}",
    ),
    "CROSS": (
        "Cross join, every pairing of rows: `cross join t`, or `* t`.",
        "from users cross join products",
    ),
}


# keyword → the words other languages write for the step. Each is refused
# where the step can stand, with the step named (ERR-FOREIGN-STEP), and is a
# name anywhere else.
_FOREIGN: dict[str, tuple[str | Foreign, ...]] = {
    "WHERE": ("filter",),
    "LIMIT": ("take", "head", "top"),
    "ORDER BY": ("sort", "arrange"),
    "GROUP BY": tuple(
        Foreign(
            word,
            fix=(
                "Write the aggregates in the block of a `group by`, after "
                "its keys: `group by country (count(*) as n)`. With no keys, "
                "write them in a `select`: `select count(*) as n`."
            ),
        )
        for word in ("aggregate", "summarize", "summarise")
    ),
    # ASQL's `distinct` is of whole rows; another language's takes columns.
    "DISTINCT": (
        Foreign(
            "distinct",
            write="select distinct",
            fix=(
                "Write `select distinct` in place of `distinct` for the "
                "distinct values of those columns, or `deduplicate by` them "
                "with an `order by` to keep one whole row for each."
            ),
        ),
    ),
}


def _clause(keyword: str, token: TokenType, apply: Apply, **said: t.Any) -> None:
    doc, example = _DOCS.get(keyword, (None, ""))
    plugin.step(
        keyword,
        token=token,
        doc=doc,
        example=example,
        foreign=_FOREIGN.get(keyword, ()),
        **said,
    )(apply)


def _condition(keyword: str, token: TokenType, apply: Apply) -> None:
    """A step that is its keyword and one condition."""
    _clause(
        keyword,
        token,
        apply,
        shape="<condition:condition>",
        writes=(keyword.lower(),),
        slot=keyword.lower(),
        recognise=lambda stage, node: Operands(condition=node.this),
    )


# -- rows ---------------------------------------------------------------------

_condition("WHERE", TokenType.WHERE, where)
_clause(
    "DISTINCT",
    TokenType.DISTINCT,
    distinct,
    shape="[on ( <on:columns> )]",
    writes=("distinct",),
    slot="distinct",
    recognise=clauses.distinct,
)

# -- columns ------------------------------------------------------------------

# A projection may follow a limit: it changes the columns, not the rows kept.
_clause(
    "SELECT",
    TokenType.SELECT,
    select,
    parse=read_select,
    print=print_select,
    writes=("projection",),
    slot="expressions",
    recognise=clauses.select,
)

# -- grouping -----------------------------------------------------------------

_clause(
    "GROUP BY",
    TokenType.GROUP_BY,
    grouping.group_by,
    parse=lambda p: grouping.read_keys_and_block(p, "group by"),
    print=grouping_printer("group by"),
    writes=("group",),
    slot="group",
    recognise=raised_grouping.group_by,
)
# `|> GROUP BY` of sqlglot's pipe syntax reads the same keys.
plugin.table("PIPE_SYNTAX_TRANSFORM_PARSERS", "GROUP BY", grouping.pipe_group_by)
# HAVING and QUALIFY complete the SELECT they follow.
_condition("HAVING", TokenType.HAVING, having)
_condition(
    "QUALIFY",
    TokenType.QUALIFY,
    lambda _, query, written: query.qualify(written.condition, copy=False),
)

# -- ordering and paging ------------------------------------------------------

_clause(
    "ORDER BY",
    TokenType.ORDER_BY,
    order_by,
    shape="<expressions:ordering>",
    writes=("order",),
    slot="order",
    recognise=clauses.order_by,
)
# SQL's pair: each stages the query itself where the other is not its own.
_clause(
    "LIMIT",
    TokenType.LIMIT,
    limit,
    parse=read_limit,
    print=print_limit,
    writes=(),
    slot="limit",
    recognise=clauses.limit,
)
_clause(
    "OFFSET",
    TokenType.OFFSET,
    offset,
    shape="<count:number>",
    writes=(),
    slot="offset",
    recognise=lambda stage, node: Operands(count=node.expression),
)

# -- joins --------------------------------------------------------------------

# Every word and symbol for a join is the one transform, `join`, printed
# with the symbol of its type; `join` is the step found in a SELECT.
_JOIN: dict[str, t.Any] = {"print": print_join, "json": "join", "writes": ("joins",)}

# keyword → (token, the join's type, the words that may follow the keyword).
_JOIN_WORDS: dict[str, tuple[TokenType, str, tuple[str, ...]]] = {
    "JOIN": (TokenType.JOIN, "inner", ()),
    "LEFT": (TokenType.LEFT, "left", ("JOIN", "OUTER JOIN")),
    "RIGHT": (TokenType.RIGHT, "right", ("JOIN", "OUTER JOIN")),
    "FULL": (TokenType.FULL, "full", ("OUTER", "JOIN")),
    "CROSS": (TokenType.CROSS, "cross", ("JOIN",)),
}
for _keyword, (_token, _type, _words) in _JOIN_WORDS.items():
    _clause(
        _keyword,
        _token,
        joins.join,
        parse=joins.reads(_type, _words),
        **_JOIN,
        **(
            {"slot": "joins", "recognise": raised_joins.join}
            if _keyword == "JOIN"
            else {}
        ),
    )

# Symbolic joins: `&` inner, `&?` left, `?&` right, `?&?` full, `*` cross.
# Spellings of the joins above: no entry of their own where steps are listed.
_SYMBOL: dict[str, t.Any] = {**_JOIN, "listed": False}
_clause(
    "ASQL_INNER_JOIN", TokenType.AMP, joins.join, parse=joins.reads("inner"), **_SYMBOL
)
_clause(
    "ASQL_QMARK_JOIN",
    TokenType.QMARK_AMP,
    joins.join,
    parse=joins.read_qmark,
    **_SYMBOL,
)
_clause(
    "ASQL_FULL_JOIN",
    TokenType.PLACEHOLDER,
    joins.join,
    parse=joins.reads("full"),
    **_SYMBOL,
    # `?` alone is a placeholder or the ternary operator.
    guard=lambda p: p._curr.text == "?&?",
)
_clause(
    "ASQL_CROSS_JOIN",
    TokenType.STAR,
    joins.join,
    parse=joins.reads("cross"),
    **_SYMBOL,
    # `*` starts a cross join only before a table name, bare or quoted; else it is `select *`
    # or multiplication.
    guard=lambda p: bool(
        p._next and p._next.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
    ),
)
assert set(JOIN_SYMBOLS) == {kind for _, kind, _ in _JOIN_WORDS.values()}

# -- naming a stage -----------------------------------------------------------

# `stash as name` names the query so far; it may follow a limit and may trail
# a SELECT-first query.
plugin.step(
    "STASH",
    writes=(),
    starts_with=("AS",),
    shape="as <name:name>",
    trailing=True,
    doc="`stash as name`: name the query so far as a CTE, to read it again later.",
    example="from users where is_active stash as active_users "
    "group by country (# as users)",
    slot="name",
    recognise=lambda stage, cte: Operands(name=cte.args["alias"].this),
)(stash)
