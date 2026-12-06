"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core.diagnostics import Declared
from asql.core.hooks import find_aggregates
from asql.errors import ASQLCompilationError
from asql.expressions import Spine

if t.TYPE_CHECKING:
    from asql.stdlib.diagnostics import syntax as dx
else:
    # The standard library's modules import this one.
    dx = Declared("asql.stdlib.diagnostics.syntax")


def unwrap_spine(key: exp.Expr) -> exp.Expr:
    """The GROUP BY key without its spine() marker: `spine(x)` → x,
    `spine(x) as m` → `x as m`."""
    if isinstance(key, Spine):
        return key.this
    if isinstance(key, exp.Alias) and isinstance(key.this, Spine):
        return exp.Alias(this=key.this.this, alias=key.args["alias"])
    return key


# sqlglot files these under AggFunc, and they exist only over a window:
# `prior(x)` is a LAG whose OVER a later pass writes.
WINDOW_ONLY = (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue)


def reads_all_rows(node: exp.Expr) -> bool:
    """Whether `node` has a window function: its value for one row depends
    on the other rows of the query. (`prior(x)` and the `running_*` helpers
    are windows already, or made one by a later pass.)"""
    return node.find(exp.Window, *WINDOW_ONLY) is not None


def has_aggregate(node: exp.Expr) -> bool:
    """Whether `node` computes an aggregate of its own query's rows: an
    aggregate function that is not a window's and not inside a subquery."""
    for found in find_aggregates(node):
        if isinstance(found, WINDOW_ONLY):
            continue
        current: exp.Expr = found
        while current is not node and not isinstance(
            current.parent, (exp.Window, exp.Query)
        ):
            assert current.parent is not None
            current = current.parent
        if current is node:
            return True
    return False


def _star_changes(star: exp.Expr) -> tuple[set[str], set[str]]:
    """The names a `*` with column operators does not pass through as they
    are: (those it drops or renames away, those it gives to something else)."""
    gone = {column.name for column in star.args.get("except_") or []}
    given: set[str] = set()
    for renamed in star.args.get("rename") or []:
        gone.add(renamed.this.name)
        given.add(renamed.alias)
    for replaced in star.args.get("replace") or []:
        given.add(replaced.alias)
    return gone, given


def _column_reading(select: exp.Select, column: exp.Column, reads_input: bool) -> str:
    """How `column`, in an ORDER BY key of `select`, relates to the output
    of `select`:

    - "name": the output column of that name is this very column;
    - "alias": the key reads the select's own alias of that name, which the
      output holds under the same name;
    - "input": it reads a column of the rows `select` reads, and the output
      has no column of that name, or gives the name to something else.
    """
    joined = bool(select.args.get("joins"))
    source = select.args.get("from_")
    source_name = source.this.alias_or_name if source is not None else ""
    stars = [p for p in select.expressions if p.is_star]
    named = [p for p in select.expressions if not p.is_star]
    matches = [p for p in named if p.alias_or_name == column.name]
    # An unqualified name after the projection is the projection's alias.
    of_output = not reads_input and not column.table
    if len(matches) > 1:
        return "input"
    if matches:
        projected = matches[0].unalias()
        same = (
            isinstance(projected, exp.Column)
            and projected.name == column.name
            and (
                not column.table
                or projected.table == column.table
                or (not projected.table and not joined)
            )
        )
        if same:
            return "name"
        return "alias" if of_output else "input"
    if len(stars) != 1 or not isinstance(stars[0], exp.Star):
        return "input"  # no `*`, or `orders.*, customers.*`
    gone, given = _star_changes(stars[0])
    if column.name in gone:
        return "input"
    if column.name in given:
        return "alias" if of_output else "input"
    if column.table and (joined or column.table != source_name):
        return "input"  # under `*`, another table may have the name
    return "name"


def output_reading(
    select: exp.Select, key: exp.Expr, reads_input: bool = False
) -> t.Literal["name", "carry"] | None:
    """How a query that reads the output of `select` (as a subquery, or a
    stage) can sort by `key`, an ORDER BY expression of `select`.

    - "name": by the same text, less table qualifiers. Every column in the
      key is an output column of that name, as the same column or as the
      alias the key read.
    - "carry": only by a column added to `select` for it. The key reads
      input columns, and at least one of them the output drops or gives
      the name of to something else: `orders.id` under `select amount as
      id`, `customers.id` after a join, `x` under `select x * 2 as y`.
    - None: neither. The key reads an alias and such an input column at
      once (`select x * 2 as y order by y + x`), so it is not an expression
      of the input alone that another projection could compute.

    `reads_input` says the ORDER BY was written before the projection
    (`ORDER_BEFORE_PROJECTION`): its names are input columns, never aliases.
    """
    if key.find(exp.Query):
        return "carry"
    readings = {
        _column_reading(select, column, reads_input)
        for column in key.find_all(exp.Column)
    }
    if "input" not in readings:
        return "name"
    return None if "alias" in readings else "carry"


def key_of_input(select: exp.Select, key: exp.Expr) -> exp.Expr | None:
    """`key`, an ORDER BY expression of `select` that reads an alias and a
    column the output does not hold (`select x * 2 as y order by y + x`),
    as an expression of the rows `select` reads: the alias replaced by what
    it stands for. None when that is no expression of one row (a window,
    an aggregate, a random number) or reads an alias in turn."""
    aliases = {
        each.alias: each.this
        for each in select.expressions
        if isinstance(each, exp.Alias)
        and not (isinstance(each.this, exp.Column) and each.this.name == each.alias)
    }
    rewritten = exp.Paren(this=key.copy())
    for column in list(rewritten.find_all(exp.Column)):
        if _column_reading(select, column, False) != "alias":
            continue
        definition = aliases.get(column.name)
        if (
            definition is None
            or definition.find(exp.Window, exp.Rand, exp.Query)
            or has_aggregate(definition)
            or any(inner.name in aliases for inner in definition.find_all(exp.Column))
        ):
            return None
        column.replace(exp.Paren(this=definition.copy()))
    return rewritten.this


def reads_output_by_name(
    select: exp.Select, key: exp.Expr, reads_input: bool = False
) -> bool:
    """Whether `key`, an ORDER BY expression of `select`, means the same
    read against the output of `select`: `output_reading` is "name"."""
    return output_reading(select, key, reads_input) == "name"


def except_columns(names: set[tuple[str, str]]) -> list[exp.Column]:
    """EXCEPT list entries, qualified as written and in a stable order."""
    return [exp.column(name, table=table or None) for table, name in sorted(names)]


def is_plain_star_projection(query: exp.Query) -> bool:
    """True when the query still projects a bare `*`: no columns chosen and no
    column operator (`except`, `rename`, `replace`) applied to the star."""
    expressions = query.expressions
    if len(expressions) != 1 or not isinstance(expressions[0], exp.Star):
        return False
    star = expressions[0]
    return not any(star.args.get(k) for k in ("except_", "except", "replace", "rename"))


# =============================================================================
# Folding: which steps a SELECT can take, and which need a stage first
# =============================================================================
# A step reads the rows of the step before it. The steps are folded into one
# SELECT as long as SQL's own order of evaluation (FROM and joins, WHERE,
# GROUP BY, HAVING, windows and QUALIFY, the projection, DISTINCT, ORDER BY,
# LIMIT and OFFSET) gives the rows the steps give when read one after
# another. A step says which parts of the SELECT it writes (`StepDef.writes`);
# `STAGE_BEFORE` says, per part, what must not be on the SELECT already. If
# it is, the query so far is closed into a stage and the step reads that.

# What is on a SELECT, by the names used in `STAGE_BEFORE`: the clauses, and
# - "projection": anything but a bare `*`;
# - "distinct_on": the DISTINCT has an ON (beside "distinct");
# - "source": the FROM is pivoted, unpivoted or sampled in place.
_CLAUSES = (
    "joins",
    "where",
    "group",
    "having",
    "qualify",
    "distinct",
    "order",
    "limit",
    "offset",
)


def clauses(query: exp.Query) -> frozenset[str]:
    """What `query` has already, in the names of `STAGE_BEFORE`. An ORDER BY
    the query only carries for a stage (`CARRIED_ORDER`) is not one a step
    is staged for: a step that would be is one of `ENDS_ORDER`, and takes
    its place."""
    found = {name for name in _CLAUSES if query.args.get(name)}
    if carried_order(query) is not None:
        found.discard("order")
    if not (is_plain_star_projection(query) or _is_star_less_helpers(query)):
        found.add("projection")
    distinct = query.args.get("distinct")
    if isinstance(distinct, exp.Distinct) and distinct.args.get("on"):
        found.add("distinct_on")
    from_ = query.args.get("from_")
    source = from_.this if from_ is not None else None
    if source is not None and (source.args.get("pivots") or source.args.get("sample")):
        found.add("source")
    return frozenset(found)


# What fixes the rows, or their names, for a step that reads them.
_ROWS = frozenset({"group", "having", "qualify", "projection", "limit", "offset"})
_PAGED = frozenset({"limit", "offset"})
# DISTINCT is applied to the projection, after everything but ORDER BY and
# LIMIT: a step that changes what a row is reads the distinct rows.
_DISTINCT_ROWS = _ROWS | {"distinct"}

# What a step writes → what on the SELECT forces a stage before it.
STAGE_BEFORE: t.Final[t.Mapping[str, frozenset[str]]] = {
    # A filter on the rows so far. (Before a DISTINCT or an ORDER BY of the
    # same SELECT it keeps the same rows.)
    # Not before a DISTINCT ON, which keeps one row of each key: the filter
    # is of the rows kept.
    "where": _ROWS | {"distinct_on"},
    # A join, or an UNNEST of a column of the rows so far. A pivoted FROM
    # has no name to join to (`FROM t PIVOT(...) JOIN u` cannot say `t.*`).
    "joins": _DISTINCT_ROWS | {"source"},
    # GROUP BY and its projection. An ORDER BY already there would sort
    # the groups, by columns they may not have.
    "group": _DISTINCT_ROWS | {"order"},
    # A window function over the rows so far, in the projection or QUALIFY.
    "window": _DISTINCT_ROWS,
    # The output columns, each computed from one row. It may follow a limit:
    # it changes the columns, not the rows kept.
    "projection": frozenset({"group", "having", "qualify", "projection", "distinct"}),
    # A filter on the groups of the GROUP BY of this SELECT, which HAVING
    # applies before the windows and QUALIFY.
    "having": _PAGED | {"qualify"},
    # QUALIFY completes the SELECT it follows, as in SQL: its windows read
    # the rows that SELECT read. A second one filters the rows the first
    # kept, and DISTINCT comes after both.
    "qualify": _PAGED | {"qualify", "distinct"},
    "distinct": _PAGED,
    # A second ordering replaces the first; on one SELECT it would be
    # appended to it.
    "order": _PAGED | {"order"},
    # A step's own limit or offset reads the rows a limit before it kept.
    # (`limit` and `offset` themselves are SQL's pair, declare neither and
    # stage themselves: see asql/stdlib/pipeline.py.)
    "limit": _PAGED,
    "offset": _PAGED,
    # The FROM itself, pivoted or unpivoted: it reads the rows of everything
    # the SELECT has.
    "source": frozenset({*_CLAUSES, "projection", "source"}),
}


# Order.meta key: the ORDER BY is the ordering of the stage the SELECT
# reads, given again because a stage has none (`close_stage`). The user
# wrote it once, before the stage.
CARRIED_ORDER = "asql_carried_order"

# What a step writes that ends the order of the rows so far. The rows of a
# stage keep the order they were closed in through every other step, which
# is what the same steps do to an `order by` of their own SELECT.
ENDS_ORDER: t.Final = frozenset(
    {
        # The groups are new rows; nothing says which comes first.
        "group",
        # A second ordering replaces the first.
        "order",
        # A pivot or an unpivot makes new rows too, and a sample is drawn
        # in no order.
        "source",
    }
)
# The rest keep it:
# - "where", "having", "qualify": the rows that pass, in the order they had;
# - "projection", "window": the same rows with other columns;
# - "joins": the rows of the left side, each once per match, as an ORDER BY
#   of the SELECT a join is merged into sorts them;
# - "limit", "offset": the first rows in that order, or the rest;
# - "distinct": the first of each set of equal rows, when the rows still
#   have the keys (see `distinct_keeps_order`).
# These are the parts a step cannot be merged past an ORDER BY for, and no
# others: a SELECT can keep its ordering through all the rest.
assert {
    part for part, blocking in STAGE_BEFORE.items() if "order" in blocking
} == ENDS_ORDER


# Order.meta key, beside CARRIED_ORDER: the names of the columns the stage
# has only to be sorted by (`_o`). Every stage after it keeps them, and the
# SELECT that carries the order leaves them out of what it returns.
CARRIED_HELPERS = "asql_carried_helpers"


def _star_exceptions(star: exp.Star) -> list[exp.Expr]:
    return list(star.args.get("except_") or star.args.get("except") or [])


def show_helpers(query: exp.Select, helpers: t.Sequence[str]) -> None:
    """Make `query` return the helper columns it has left out: it is being
    closed into a stage, and the query that reads it sorts by them."""
    stars = [each for each in query.expressions if isinstance(each, exp.Star)]
    for star in stars:
        kept = [each for each in _star_exceptions(star) if each.name not in helpers]
        star.set("except", None)
        star.set("except_", kept or None)
    if not stars:
        named = {each.alias_or_name for each in query.expressions}
        missing = [exp.column(name) for name in helpers if name not in named]
        query.set("expressions", [*missing, *query.expressions])


def hide_helpers(query: exp.Expr) -> None:
    """Keep the helper columns of a carried ORDER BY out of a `*` a step
    wrote on the SELECT that carries it (`extend` selects `*, ...`)."""
    order = carried_order(query)
    helpers = order.meta.get(CARRIED_HELPERS) if order is not None else None
    if not helpers:
        return
    for star in query.expressions:
        if isinstance(star, exp.Star) and not isinstance(star.parent, exp.Column):
            excepted = _star_exceptions(star)
            names = {each.name for each in excepted}
            star.set("except", None)
            added = [exp.column(h) for h in helpers if h not in names]
            star.set("except_", [*excepted, *added])
            if added and not names and not star.args.get("replace"):
                star.meta[CARRIED_HELPERS] = t.cast(exp.Order, order).sql()


def _is_star_less_helpers(query: exp.Expr) -> bool:
    """Whether `query` returns every column of what it reads but the ones
    it is sorted by for a stage: no projection of the user's."""
    order = carried_order(query)
    helpers = order.meta.get(CARRIED_HELPERS) if order is not None else None
    expressions = query.expressions
    if not helpers or len(expressions) != 1 or not isinstance(expressions[0], exp.Star):
        return False
    star = expressions[0]
    return not any(star.args.get(key) for key in ("replace", "rename")) and all(
        each.name in helpers for each in _star_exceptions(star)
    )


def distinct_keeps_order(order: exp.Order, projections: t.Sequence[exp.Expr]) -> bool:
    """Whether rows made distinct on `projections` can stay in `order`:
    each key is a column they have, as it was. `order by x select distinct
    g` has rows with no `x`; which of the rows with one `g` would give its
    place is not said, and SQL takes no ORDER BY outside the list of a
    SELECT DISTINCT."""
    if any(each.is_star for each in projections):
        return True
    kept = {
        each.name
        for each in projections
        if isinstance(each.unalias(), exp.Column)
        and each.alias_or_name == each.unalias().name
    }
    return all(
        isinstance(ordered.this, exp.Column) and ordered.this.name in kept
        for ordered in order.expressions
    )


def carried_order(query: exp.Expr) -> exp.Order | None:
    """The ORDER BY of `query` when it is the ordering of the stage it
    reads and not one written on it."""
    order = query.args.get("order")
    if isinstance(order, exp.Order) and order.meta.get(CARRIED_ORDER):
        return order
    return None


def written_order(query: exp.Expr) -> exp.Order | None:
    """The ORDER BY of `query` to print back as a step. Not the ordering of
    the stage it reads given again by name: reading the printed steps gives
    it again. (One sorted by a helper column is printed, with the column:
    the steps are then the SQL's, stage by stage.)"""
    order = query.args.get("order")
    if not isinstance(order, exp.Order):
        return None
    carried = order.meta.get(CARRIED_ORDER) and not order.meta.get(CARRIED_HELPERS)
    return None if carried else order


def take_carried_order(query: exp.Expr) -> exp.Order | None:
    """Remove and return the carried ORDER BY of `query`, if it has one."""
    order = carried_order(query)
    if order is not None:
        query.set("order", None)
    return order


def give_back_order(query: exp.Expr, order: exp.Order) -> None:
    """Put a carried ORDER BY back after a step that did not say what it
    writes, unless the step ended the order: it sorted, or its rows are
    groups."""
    if (
        isinstance(query, exp.Select)
        and not query.args.get("order")
        and not query.args.get("group")
        and not any(has_aggregate(each) for each in query.expressions)
    ):
        query.set("order", order)


def stage_before(query: exp.Query, writes: t.Iterable[str]) -> frozenset[str]:
    """What `query` has that a step writing `writes` cannot be merged past:
    empty when the step folds into the SELECT."""
    present = clauses(query)
    blocking: set[str] = set()
    for part in writes:
        blocking |= present & STAGE_BEFORE[part]
    return frozenset(blocking)


# What every part but "source" may be merged past.
_FOLDED_INTO = frozenset({"joins", "where"})
assert all(
    not blocking & _FOLDED_INTO
    for part, blocking in STAGE_BEFORE.items()
    if part != "source"
)


def undeclared_stage_before(
    query: exp.Query, reads_output: bool, after_limit: bool
) -> frozenset[str]:
    """`stage_before` for a step that declares no `writes`.

    What it writes is not known, so it is given a stage of its own after
    anything that some part of `STAGE_BEFORE` is staged after. That leaves
    a join and a WHERE to fold into: every part but "source" merges past
    them (they come first in SQL's order too), the rows are still rows of
    the tables, and `table.column` still names them, which it could not do
    over a stage. A step that rewrites the FROM in place has to say so
    (`writes=("source",)`).

    `reads_output=False` is the step's word that it completes the SELECT it
    follows, and `after_limit=True` that it may follow a limit; an ORDER BY
    or a DISTINCT is still closed first, since a step that sorts would add
    its keys to the ones there.
    """
    present = clauses(query)
    if reads_output:
        present -= _FOLDED_INTO
        return present - _PAGED if after_limit else present
    blocking = {"order", "distinct"}
    if not after_limit:
        blocking |= _PAGED
    return present & blocking


def reads_a_pivot(query: exp.Query) -> bool:
    """Whether the FROM of `query` itself is pivoted (not unpivoted, and not
    a pivot inside a stage or a subquery it reads): then a `group by` with no
    block names the columns the pivot keeps as rows."""
    source = query.args.get("from_")
    pivots = (source.this.args.get("pivots") if source is not None else None) or []
    return bool(pivots) and not any(pivot.args.get("unpivot") for pivot in pivots)


def complete_bare_group(query: exp.Query) -> None:
    """`group by a` with nothing reading it: the distinct keys. (After a
    pivot the keys are the pivot's own, set by its pass.)"""
    if query.meta.get(GROUP_STAGE) != "bare" or reads_a_pivot(query):
        return
    group = query.args["group"]
    query.select(
        *(unwrap_spine(key).copy() for key in group.expressions),
        append=False,
        copy=False,
    )
    query.meta[GROUP_STAGE] = "selected"


def select_all(table: exp.Expr) -> exp.Select:
    """Create SELECT * FROM table expression.

    Every pipeline starts as this.
    """
    return exp.select("*").from_(table, copy=False)


# query.meta key: "block" once an aggregate block fixed the grouped projection, "bare"
# for a `group by k` still awaiting its select, "selected" after that select.
GROUP_STAGE = "asql_group_stage"

# query.meta key: a step other than `limit` and `offset` ran since the LIMIT
# or OFFSET was written (or wrote it), so it is no half of a pair any more.
PAGED_BY_STEP = "asql_paged_by_step"

# query.meta key set on the pass-through `SELECT * FROM name` that `stash as name`
# leaves behind, so a following top-level `from` can start a new pipeline over it.
STASHED = "asql_stashed"
# Select.meta key, beside STASHED: the SQL of the query as `stash as` left
# it, when that is not `SELECT * FROM name` (the stage's rows are sorted by
# a helper column). While it still reads so, no step has followed.
STASHED_AS_IS = "asql_stashed_as_is"

# Order.meta key: the `order by` was written before a step that set the
# projection of the same SELECT (`order by created_at select amount as
# created_at`), so its names are columns of the rows read, never the aliases.
ORDER_BEFORE_PROJECTION = "asql_order_before_projection"

# Alias.meta key: a projection the compiler added to carry an ORDER BY key
# out of its SELECT. It is no alias of the query's: no other projection
# reads it, and the names in it are columns of the rows read.
CARRIED_KEY = "asql_carried_key"


def helper_name(tree: exp.Expr, base: str, schema: t.Any = None) -> str:
    """A column name for the compiler's own use in `tree`'s statement:
    `base`, or `base2`, `base3`, ... It is no name written anywhere in the
    statement (a column read, an alias, a table), nor, with a schema, a
    column of any table the statement reads."""
    root = tree.root()
    taken = {identifier.name.lower() for identifier in root.find_all(exp.Identifier)}
    if schema is not None:
        for table in root.find_all(exp.Table):
            known = schema.get_table(table.name)
            if known is not None:
                taken.update(name.lower() for name in known.columns)
    name, number = base, 1
    while name.lower() in taken:
        number += 1
        name = f"{base}{number}"
    return name


def output_column(projection: exp.Expr) -> exp.Column:
    """The column a query that reads `projection`'s select names it by."""
    name = projection.args.get("alias") if isinstance(projection, exp.Alias) else None
    if name is None and isinstance(projection, exp.Column):
        name = projection.this
    if not isinstance(name, exp.Identifier):
        name = exp.to_identifier(projection.alias_or_name)
    return exp.Column(this=name.copy())


def carried_key(key: exp.Expr, name: str) -> exp.Expr:
    """`key AS name`, marked as the compiler's own (`CARRIED_KEY`)."""
    carried = exp.alias_(key.copy(), name)
    carried.meta[CARRIED_KEY] = True
    return carried


# Names the pipe parser gives the stages it closes itself.
AUTO_CTE_RE = re.compile(r"__tmp\d+")


# Each dialect spells intervals differently; a structured unit lets sqlglot
# emit INTERVAL '7' DAY (BigQuery, MySQL, Trino) or INTERVAL '7 DAY' (Postgres).
def time_interval(number: str, unit: str) -> exp.Interval:
    return exp.Interval(
        this=exp.Literal.string(number), unit=exp.var(unit.upper().removesuffix("S"))
    )


def merged_with(*withs: exp.With) -> exp.With:
    """One WITH holding the CTEs of each, in order. It is RECURSIVE when one
    of them was: the keyword covers the whole list."""
    return exp.With(
        expressions=[cte for with_ in withs for cte in with_.expressions],
        recursive=any(with_.args.get("recursive") for with_ in withs) or None,
    )


def passthrough_cte_name(query: exp.Query) -> str | None:
    """Name of the CTE that `query` merely re-selects (`SELECT * FROM cte`), else None."""
    if not isinstance(query, exp.Select) or not is_plain_star_projection(query):
        return None
    clause_keys = (
        "joins",
        "where",
        "group",
        "having",
        "qualify",
        "order",
        "limit",
        "offset",
        "distinct",
        "laterals",
        "windows",
        "sample",
    )
    if any(
        query.args.get(key)
        for key in clause_keys
        # The stage's own ordering, given again: nothing done to its rows.
        if not (key == "order" and carried_order(query) is not None)
    ):
        return None
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    table = from_.this if from_ else None
    if (
        not isinstance(table, exp.Table)
        or table.alias
        or table.db
        or table.args.get("pivots")
        or table.args.get("sample")
        or not with_
        or not with_.expressions
    ):
        return None
    last_cte = with_.expressions[-1]
    if not isinstance(last_cte, exp.CTE) or last_cte.alias != table.name:
        return None
    return table.name


def pipe_cte_output_columns(query: exp.Query) -> set[str] | None:
    """Output column names when ``query`` selects from a pipeline CTE whose
    every projection is an alias or plain column; None when any is unknown
    (unaliased aggregates are named later, ``tbl.*``, set-operation bodies)."""
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    if from_ is None or with_ is None or not isinstance(from_.this, exp.Table):
        return None
    for cte in with_.expressions:
        if cte.alias != from_.this.name:
            continue
        if not isinstance(cte.this, exp.Select):
            return None
        names: set[str] = set()
        for projection in cte.this.expressions:
            named_column = isinstance(projection, exp.Column) and not isinstance(
                projection.this, exp.Star
            )
            if not (isinstance(projection, exp.Alias) or named_column):
                return None
            names.add(projection.alias_or_name)
        return names
    return None


def expression_list(p: t.Any, after: str) -> list[exp.Expr]:
    """One or more comma-separated expressions; `after` names the step for
    the error. A trailing comma or an empty list is an error, not fewer items."""
    items = [item for item in p._parse_csv(p._parse_expression) if item is not None]
    if p._prev and p._prev.token_type == TokenType.COMMA:
        trailing_comma(p)
    if not items:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after=after)
    return items


def trailing_comma(p: t.Any) -> t.NoReturn:
    """The list just read ended in a comma: point at the comma."""
    raise p.coded_error(
        dx.TRAILING_COMMA,
        token=p._prev,
        before=f"`{p._curr.text}`" if p._curr else "the end of the query",
    )


def condition(p: t.Any, after: str) -> exp.Expr:
    """The condition of `having` / `qualify`; missing is an error."""
    parsed = p._parse_assignment()
    if parsed is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after=after)
    return t.cast(exp.Expr, parsed)


# =============================================================================
# References to a table a stage has closed over
# =============================================================================
# `from t group by t.a (count(*) as n) where t.a > 1`: the `where` reads the
# stage the group by was closed into, where the table `t` is no longer in
# scope. `t.a` there means the stage's column `a`, when the stage outputs it.

# CTE.meta key: the pipeline closed this CTE as a stage.
STAGE = "asql_stage"


def _sources(select: exp.Select) -> dict[str, exp.Expr]:
    """What `select` reads, by the name its columns are qualified with."""
    from_ = select.args.get("from_")
    nodes = [from_.this] if from_ else []
    nodes += [join.this for join in select.args.get("joins") or []]
    nodes += select.args.get("laterals") or []
    return {node.alias_or_name.lower(): node for node in nodes if node.alias_or_name}


def _stage_read(select: exp.Select) -> exp.CTE | None:
    """The stage `select` reads: its FROM names a CTE the pipeline closed."""
    from_ = select.args.get("from_")
    table = from_.this if from_ else None
    if not isinstance(table, exp.Table) or table.db:
        return None
    node: exp.Expr | None = select
    while node is not None:
        with_ = node.args.get("with_")
        for cte in with_.expressions if with_ else ():
            if cte.alias == table.name:
                return t.cast(exp.CTE, cte) if cte.meta.get(STAGE) else None
        node = node.parent
    return None


def _refuse(written: str, why: str, advice: str) -> t.NoReturn:
    raise ASQLCompilationError.from_code(
        dx.CLOSED_STAGE_REFERENCE, written=written, why=why, advice=advice
    )


def _only_source_with(schema: t.Any, others: t.Iterable[exp.Expr], column: str) -> bool:
    """The schema knows every one of `others` and none has `column`."""
    from asql.schema import Schema

    if not isinstance(schema, Schema):
        return False
    for other in others:
        table = (
            schema.get_table(other.name)
            if isinstance(other, exp.Table) and isinstance(other.this, exp.Identifier)
            else None
        )
        if table is None or table.has_column(column):
            return False
    return True


def _stage_output(
    stage: exp.Expr,
    table: str,
    column: exp.Expr,
    schema: t.Any,
    written: str,
) -> exp.Expr | None:
    """The name under which the column `table.column` leaves `stage`.

    None when `stage` (and the stages it reads in turn) has no source called
    `table`: the reference is not to something the pipeline closed. Raises
    when it has one and does not output the column, or not under one name.
    """
    if not isinstance(stage, exp.Select):
        return None
    sources = _sources(stage)
    source = table
    if table not in sources:
        # Not this stage's own table: one the stage before it closed, whose
        # column then has to pass through this stage as well.
        inner = _stage_read(stage)
        passed = (
            _stage_output(inner.this, table, column, schema, written) if inner else None
        )
        if passed is None:
            return None
        source, column = stage.args["from_"].this.alias_or_name.lower(), passed
    if isinstance(column, exp.Star):
        _refuse(
            written,
            f"where the table `{table}` is no longer in scope",
            "Use `*` for the stage's columns, or name the ones to keep.",
        )

    wanted = column.name.lower()
    explicit: list[exp.Expr] = []  # this very column, as a projection
    names: list[str] = []  # what the named projections are called
    starred: list[exp.Expr] = []  # sources whose every column passes
    passes = False
    for projection in stage.expressions:
        inner_ = projection.unalias()
        if isinstance(inner_, exp.Column):
            # What this stage calls it, if it reads a stage itself.
            _repoint(inner_, schema)
        if isinstance(inner_, exp.Star) or (
            isinstance(inner_, exp.Column) and isinstance(inner_.this, exp.Star)
        ):
            star = inner_ if isinstance(inner_, exp.Star) else inner_.this
            of = "" if isinstance(inner_, exp.Star) else inner_.table.lower()
            starred += [node for name, node in sources.items() if of in ("", name)]
            excluded = any(
                dropped.name.lower() == wanted and dropped.table.lower() in ("", source)
                for dropped in star.args.get("except_") or []
            )
            passes = passes or (of in ("", source) and not excluded)
            continue
        if projection.alias_or_name:
            names.append(projection.alias_or_name.lower())
        if (
            isinstance(inner_, exp.Column)
            and inner_.name.lower() == wanted
            and inner_.table.lower() in ("", source)
        ):
            explicit.append(
                projection.args["alias"]
                if isinstance(projection, exp.Alias)
                else inner_.this
            )

    if passes:
        others = [node for node in starred if node is not sources[source]]
        if others and not _only_source_with(schema, others, wanted):
            _refuse(
                written,
                "which outputs every column of the tables it joins, and "
                f"`{wanted}` may be in more than one of them",
                f"Select it under a name of its own before that (`{written} as "
                "...`) and use that name, or use it before the stage ends.",
            )
        output: exp.Expr = column
    elif explicit:
        output = next((e for e in explicit if e.name.lower() == wanted), explicit[0])
    else:
        listed = ", ".join(names) if names and not starred else "other columns"
        _refuse(
            written,
            f"which outputs {listed}",
            "Add it to that stage (its `select` or `group by` keys), or use it "
            "before the stage ends.",
        )
    if names.count(output.name.lower()) > (0 if passes else 1):
        _refuse(
            written,
            f"which outputs more than one column named `{output.name}`",
            f"Give it a name of its own there (`{written} as ...`) and use that name.",
        )
    return output


def _repoint(column: exp.Column, schema: t.Any) -> None:
    """Point `column` at the stage that closed over its table, if one did.

    A column is looked up like SQL does: in the SELECT it is written in, then
    in the ones around it. In each, a qualifier that names one of that
    SELECT's own sources is in scope and stays. Otherwise, when that SELECT
    reads a stage and the qualifier names a table inside it, the column is
    re-pointed at the stage's output (or refused, see `_stage_output`).
    """
    table = column.table.lower()
    scope = column.find_ancestor(exp.Select) if table else None
    direct = True
    while scope is not None:
        if table in _sources(scope):
            return
        stage = _stage_read(scope)
        output = (
            _stage_output(
                stage.this, table, column.this, schema, column.sql(dialect="duckdb")
            )
            if stage
            else None
        )
        if output is not None:
            # Bare where nothing else could own the name; by the stage's
            # name next to a join or from inside a subquery.
            bare = direct and not scope.args.get("joins")
            stage_name = scope.args["from_"].this.alias_or_name
            column.set("this", output.copy())
            column.set("table", None if bare else exp.to_identifier(stage_name))
            column.set("db", None)
            column.set("catalog", None)
            return
        # The SELECT around this one, unless this one is a CTE's body.
        outer = scope.parent
        while outer is not None and not isinstance(outer, (exp.Select, exp.CTE)):
            outer = outer.parent
        scope = outer if isinstance(outer, exp.Select) else None
        direct = False


def repoint_stage_references(statement: exp.Expr, schema: t.Any = None) -> None:
    """Point every table-qualified column whose table a stage closed over at
    that stage (see `_repoint`)."""
    if not any(cte.meta.get(STAGE) for cte in statement.find_all(exp.CTE)):
        return
    for column in list(statement.find_all(exp.Column)):
        _repoint(column, schema)
