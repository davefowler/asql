"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core.checked import Signal
from asql.core.hooks import find_aggregates, is_aggregate
from asql.core.steps import Stage
from asql.dialect import diagnostics as dx, language
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.relations import name_key


def unwrap_spine(key: exp.Expr) -> exp.Expr:
    """The GROUP BY key without its spine() marker: `spine(x)` → x,
    `spine(x) as m` → `x as m`."""
    if isinstance(key, Spine):
        return key.this
    if isinstance(key, exp.Alias) and isinstance(key.this, Spine):
        # Copies: a node given to a second parent no longer answers to
        # the first, and a pass that replaces it (the week start of
        # `week(d) as w`) would leave the GROUP BY key as it was.
        return exp.Alias(this=key.this.this.copy(), alias=key.args["alias"].copy())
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


def rows_own_columns(node: exp.Expr) -> t.Iterator[exp.Column]:
    """The columns `node` reads as a value of each row of its query: those
    outside every aggregate, window and query within it."""
    apart = (exp.Window, exp.Query, exp.Filter, exp.WithinGroup, *WINDOW_ONLY)

    def walk(each: exp.Expr) -> t.Iterator[exp.Column]:
        if isinstance(each, exp.Column):
            yield each
        elif not (is_aggregate(each) or isinstance(each, apart)):
            for inner in each.iter_expressions():
                yield from walk(inner)

    return walk(node)


def _star_changes(star: exp.Expr) -> tuple[set[str], set[str]]:
    """The names a `*` with column operators does not pass through as they
    are: (those it drops or renames away, those it gives to something
    else), in lower case."""
    gone = {column.name.lower() for column in star.args.get("except_") or []}
    given: set[str] = set()
    for renamed in star.args.get("rename") or []:
        gone.add(renamed.this.name.lower())
        given.add(renamed.alias.lower())
    for replaced in star.args.get("replace") or []:
        given.add(replaced.alias.lower())
    return gone, given


def _column_reading(select: exp.Select, column: exp.Column) -> str:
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
    matches = [p for p in named if folded(output_column(p)) == folded(column)]
    # An unqualified name after the projection is the projection's alias.
    of_output = not column.table
    if len(matches) > 1:
        return "input"
    if matches:
        if _same_column(select, matches[0].unalias(), column, joined):
            return "name"
        return "alias" if of_output else "input"
    if _stars_of_every_relation(select, stars):
        # `orders.*, customers.*` as auto-qualify writes a `*` over a join:
        # the columns of the `*`, under the names the relations give them.
        return "input" if column.table else "name"
    star = stars[0] if len(stars) == 1 else None
    if isinstance(star, exp.Column) and not joined and star.table == source_name:
        star = star.this  # `t.*` of the one relation
    if not isinstance(star, exp.Star):
        return "input"  # no `*`, or some relations' columns only
    gone, given = _star_changes(star)
    if column.name.lower() in gone:
        return "input"
    if column.name.lower() in given:
        return "alias" if of_output else "input"
    if column.table and (
        joined or _relation_meant(select, column) != source_name.lower()
    ):
        return "input"  # under `*`, another table may have the name
    return "name"


def _stars_of_every_relation(select: exp.Select, stars: list[exp.Expr]) -> bool:
    """Whether `stars` are one plain `name.*` for each relation `select`
    reads, and no more: what a `*` over them returns."""
    from_ = select.args.get("from_")
    relations = [
        each.alias_or_name
        for each in [
            *([from_.this] if from_ is not None else []),
            *(join.this for join in select.args.get("joins") or []),
        ]
    ]
    qualified = [
        star.table
        for star in stars
        if isinstance(star, exp.Column)
        and isinstance(star.this, exp.Star)
        and not any(star.this.args.values())
    ]
    return (
        len(relations) > 1
        and len(qualified) == len(stars)
        and sorted(qualified) == sorted(relations)
    )


def output_reading(
    select: exp.Select, key: exp.Expr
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
    """
    if key.find(exp.Query):
        return "carry"
    readings = {_column_reading(select, column) for column in key.find_all(exp.Column)}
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
        if _column_reading(select, column) != "alias":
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


def reads_output_by_name(select: exp.Select, key: exp.Expr) -> bool:
    """Whether `key`, an ORDER BY expression of `select`, means the same
    read against the output of `select`: `output_reading` is "name"."""
    return output_reading(select, key) == "name"


def read_by(source: exp.Expr) -> exp.Identifier | None:
    """The name a source of a FROM or a join is read by: its alias, else
    (for a table) its name; the node as written, quoted or not. None where
    it has neither."""
    alias = source.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else alias
    if not isinstance(name, exp.Identifier):
        table = source.this if isinstance(source, exp.Alias) else source
        name = table.this if isinstance(table, exp.Table) else None
    return name if isinstance(name, exp.Identifier) else None


def read_by_name(source: exp.Expr) -> exp.Identifier:
    """A copy of `read_by(source)`, or the name sqlglot gives it."""
    name = read_by(source)
    return name.copy() if name is not None else exp.to_identifier(source.alias_or_name)


def folded(name: exp.Expr | str) -> str:
    """A name as it is the same on every target (`asql.relations.name_key`
    with no target: the pipeline is lowered before one is known). Two
    unquoted names that differ only in case are one column everywhere; a
    quoted name is the same as another only where both are quoted the
    same. Whether a quoted and an unquoted name are one column depends on
    the target, which the compile passes decide."""
    return name_key(name)


def except_columns(columns: t.Iterable[exp.Expr]) -> list[exp.Column]:
    """EXCEPT list entries, qualified as written and in a stable order: one
    per name (`folded`), the column as it was first written (where it was
    written, quoted as it was)."""
    kept: dict[tuple[str, str], exp.Column] = {}
    for column in columns:
        if isinstance(column, exp.Column) and column.name:
            key = (folded(column.args.get("table") or ""), folded(column))
            kept.setdefault(key, column)
    return sorted(kept.values(), key=lambda column: (column.table, column.name))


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
    """What `query` has already, in the names of `STAGE_BEFORE`."""
    found = {name for name in _CLAUSES if query.args.get(name)}
    if not is_plain_star_projection(query):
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


# =============================================================================
# The order of the rows
# =============================================================================
# An `order by` gives the rows of a pipeline an order, and lowering keeps it
# where SQL has it: the ORDER BY of the SELECT being built. A step that
# folds into that SELECT leaves it there. A step that ends the order takes
# it off (`end_order`). When the SELECT is closed into a stage, which has no
# order of its own, the ordering is written on the SELECT that reads the
# stage, in the names of the stage's columns (`order_of_stage`), and taken
# off the stage unless the stage keeps rows by it (`uses_its_order`).
# Nothing is added to a stage to sort by: rows that do not have the columns
# a key reads cannot be read in its order, and the query is refused
# (`OrderNotKept`).

# What a step writes that ends the order of the rows so far. The rows keep
# their order through every other step.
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


class OrderNotKept(Signal):
    """A key of the ordering of a stage's rows that the rows read from it
    cannot be sorted by.

    - `key`: the key as written; `part`: what in it the rows do not hold.
    - `why`: with `{step}` for the step that reads the stage and
      `{column}` for the column lost.
    - `column`: the column the rows no longer have, where that is why;
      `shadowed`: another column of the rows has its name.
    - `names`: giving the key a name where it is computed would keep it.
    - `staged`: lost where a stage was closed (else: in the SELECT itself,
      a position its new columns do not have).
    - `at`: said by lowering: the place of the step where it was lost.
    """

    def __init__(
        self,
        part: exp.Expr,
        why: str,
        column: exp.Column | None = None,
        shadowed: bool = False,
        names: bool = False,
        staged: bool = True,
    ) -> None:
        super().__init__(why)
        self.key = self.part = part
        self.why = why
        self.column = column
        self.shadowed = shadowed
        self.names = names
        self.staged = staged
        self.at = -1


def reads_in_order(query: exp.Expr) -> bool:
    """Whether `query` reads its rows in the order they are in: it keeps
    the first ones (`limit`, `offset`), one of several (`distinct on`), or
    has a window that takes the order of the query (`prior()`, a running
    total with no `order by` of its own)."""
    if not isinstance(query, exp.Select):
        return False
    distinct = query.args.get("distinct")
    return bool(
        query.args.get("limit")
        or query.args.get("offset")
        or (distinct is not None and distinct.args.get("on"))
        or any(
            takes_the_order_of_the_query(each)
            for each in (*query.expressions, query.args.get("qualify"))
            if each is not None
        )
    )


def takes_the_order_of_the_query(node: exp.Expr) -> bool:
    """Whether a window in `node` is ordered by the query's `order by`:
    `prior()` / `next()` with no `over`, and a framed window (`running_sum`)
    with no ORDER BY of its own nor of an `over (...)` around it."""
    for shift in node.find_all(exp.Lag, exp.Lead):
        if not isinstance(shift.parent, exp.Window):
            return True
    for window in node.find_all(exp.Window):
        if window.args.get("spec") is None or window.args.get("order") is not None:
            continue
        around = window.find_ancestor(exp.Window)
        if around is None or around.args.get("order") is None:
            return True
    return False


def uses_its_order(query: exp.Expr) -> bool:
    """Whether which rows `query` returns, or what they hold, depends on
    the order of the rows it reads: it keeps the first ones (`limit`,
    `offset`), keeps one of several (`distinct on`, a `qualify`), or
    computes a window over them."""
    if not isinstance(query, exp.Select):
        return False
    distinct = query.args.get("distinct")
    return bool(
        query.args.get("limit")
        or query.args.get("offset")
        or query.args.get("qualify")
        or (distinct is not None and distinct.args.get("on"))
        or any(reads_all_rows(each) for each in query.expressions)
    )


def end_order(query: exp.Expr) -> None:
    """The rows of `query` are read in no order from here on: a step
    groups them, sorts them again or reads them as a table. Its ORDER BY
    is taken off, unless the query keeps rows by it (`uses_its_order`)."""
    if isinstance(query, exp.Select) and not uses_its_order(query):
        query.set("order", None)


def sides_in_no_order(operation: exp.Expr) -> list[exp.Expr]:
    """The sides of a set operation whose order ends at it: the rows of a
    set operation have no order, and SQL takes no ORDER BY on a side of
    one. (What is written after the last side is the operation's, as SQL
    reads it.)"""
    sides = []
    while isinstance(operation, exp.SetOperation):
        if isinstance(operation.parent, exp.SetOperation):
            sides.append(operation.expression)
        if not isinstance(operation.this, exp.SetOperation):
            sides.append(operation.this)
        operation = operation.this
    return sides


def distinct_keeps_order(order: exp.Order, projections: t.Sequence[exp.Expr]) -> bool:
    """Whether rows made distinct on `projections` can stay in `order`:
    each key is a column they have, as it was. `order by x select distinct
    g` has rows with no `x`; which of the rows with one `g` would give its
    place is not said, and SQL takes no ORDER BY outside the list of a
    SELECT DISTINCT."""
    if any(each.is_star for each in projections):
        return True
    # (Under another name too: `select distinct g, x as z`.)
    kept = {
        folded(each.unalias())
        for each in projections
        if isinstance(each.unalias(), exp.Column)
    }
    return all(
        isinstance(ordered.this, exp.Column) and folded(ordered.this) in kept
        for ordered in order.expressions
    )


def order_of_stage(stage: exp.Select, schema: t.Any = None) -> exp.Order | None:
    """The ORDER BY of `stage` in the names of the columns it returns: what
    a SELECT that reads its rows sorts them by again (`read_from`). None
    when its rows have no order to keep (none, or a random one, which would
    be drawn again). Raises `OrderNotKept` for a key that reads anything
    but columns the stage returns (`_over_output`)."""
    order = stage.args.get("order")
    if order is None or order.find(exp.Rand):
        return None
    kept = order.copy()
    for written, ordered in zip(order.expressions, kept.expressions, strict=True):
        key = ordered.this
        if isinstance(key, exp.Literal) and key.is_int:
            ordered.set("this", _column_at(stage, key))
            continue
        try:
            ordered.set("this", _over_output(stage, key, schema))
        except OrderNotKept as lost:
            lost.key = written.this
            raise
    return kept


def _of_input(stage: exp.Select, node: exp.Expr) -> exp.Expr | None:
    """`node`, part of an ORDER BY key of `stage`, as an expression of the
    rows `stage` reads: each alias of the projection it reads replaced by
    what the alias stands for, and each column without the name of the one
    relation read. None when an alias cannot be replaced.

    Two expressions are the same when these are equal: `abs(x - 15)` in a
    key written after `select abs(x - 15) as x` reads that `x`, and is not
    the expression the projection has."""
    joined = bool(stage.args.get("joins"))
    source = relations(stage)[0].alias_or_name.lower() if relations(stage) else ""
    resolved = exp.Paren(this=node.copy())
    for column in list(resolved.find_all(exp.Column)):
        if _column_reading(stage, column) == "alias":
            defined = [
                each.unalias()
                for each in stage.expressions
                if not each.is_star and folded(output_column(each)) == folded(column)
            ]
            if len(defined) != 1 or defined[0].find(exp.Query):
                return None  # (of a `* replace`, or of a query: not compared)
            inner = _of_input_columns(defined[0].copy(), stage, joined, source)
            column.replace(exp.Paren(this=inner))
    return _of_input_columns(resolved, stage, joined, source).unnest()


def _of_input_columns(
    node: exp.Expr, stage: exp.Select, joined: bool, source: str
) -> exp.Expr:
    """`node` with each column of the rows `stage` reads written one way."""
    wrapped = exp.Paren(this=node)
    for column in list(wrapped.find_all(exp.Column)):
        if column.find_ancestor(exp.Query) is not None:
            continue
        table = column.table
        if table and not joined and _relation_meant(stage, column) == source:
            table = ""
        column.replace(exp.column(folded(column), table.lower() or None, quoted=True))
    for paren in list(wrapped.this.find_all(exp.Paren)):
        paren.replace(paren.this)
    return wrapped.this


def _computed_as(stage: exp.Select, node: exp.Expr) -> exp.Column | None:
    """The column of `stage` computed as `node`, part of an ORDER BY key
    of `stage` and no column itself; None when none is: `group by month(d)
    as m (sum(v) as total) order by m, -sum(v)`, `order by upper(name)
    select id, upper(name)` (which auto-alias names `upper_name`)."""
    wanted = _of_input(stage, node)
    if wanted is None:
        return None
    joined = bool(stage.args.get("joins"))
    source = relations(stage)[0].alias_or_name.lower() if relations(stage) else ""
    for index, each in enumerate(stage.expressions):
        computed = each.unalias()
        if each.is_star or isinstance(computed, (exp.Column, exp.Literal)):
            continue
        if _of_input_columns(computed.copy(), stage, joined, source) != wanted:
            continue
        if each.alias_or_name:
            return output_column(each)
        if not any(other.is_star for other in stage.expressions):
            predicted = _auto_alias(list(stage.expressions), index)
            if predicted is not None:
                return exp.column(predicted)
    return None


def _over_output(stage: exp.Select, node: exp.Expr, schema: t.Any) -> exp.Expr:
    """`node`, an ORDER BY key of `stage` or a part of one, as an expression
    of the columns `stage` returns. The one place that says which output
    column, if any, holds what a key reads:

    - an expression the stage computes under a name is that column
      (`_computed_as`);
    - a column is the output column of its name, or the one a projection
      gives it to (`kept_as`);
    - anything else is its parts, each read the same way.

    Raises `OrderNotKept` for a column the output does not hold, and for a
    query, a window or (over groups) an aggregate that no column holds."""
    if not isinstance(node, exp.Column):
        held = _computed_as(stage, node)
        if held is not None:
            return held
        if isinstance(node, (exp.Query, exp.Window)) or (
            makes_groups(stage)
            and isinstance(node, (exp.AggFunc, exp.Anonymous))
            and has_aggregate(node)
        ):
            raise OrderNotKept(
                node,
                "`{part}` is computed from the rows before `{step}` (a query, an "
                "aggregate or a window), and no column of the rows holds it",
                names=True,
            )
        for part in list(node.iter_expressions()):
            part.replace(_over_output(stage, part, schema))
        return node
    # `from t & u ... order by t.b`: every column of the tables joined, so
    # the stage has the key under a name another table's column may share.
    # Left as written for `repoint_stage_references`, which has the schema.
    # (An `extend` after the join adds named columns after them.)
    added = [each for each in stage.expressions if isinstance(each, exp.Alias)]
    stars = [each for each in stage.expressions if each not in added]
    joined = bool(stage.args.get("joins")) and (
        stars == [exp.Star()] or _stars_of_every_relation(stage, stars)
    )
    names = {each.alias.lower() for each in added}
    if node.table and joined and node.name.lower() not in names:
        source = relations(stage)[0].alias_or_name.lower()
        if _relation_meant(stage, node) != source:
            return node
        if any(
            _has_column(other, node, stage, schema) for other in relations(stage)[1:]
        ):
            raise OrderNotKept(
                node,
                "the rows have a column named `{column}` from each of two tables",
                column=node,
                shadowed=True,
            )
        # The first of the stage's columns of that name (`order by id`
        # written before the join).
        return exp.Column(this=node.this.copy())
    held_as = kept_as(stage, node)
    if held_as is None:
        shadowed = any(
            folded(output_column(each)) == folded(node)
            for each in stage.expressions
            if not each.is_star
        )
        raise OrderNotKept(
            node,
            "the rows do not have `{column}` any more"
            if not shadowed
            else "another column of the rows has the name `{column}` now",
            column=node,
            shadowed=shadowed,
        )
    return exp.Column(this=held_as.copy())


def read_from(order: exp.Order, reader: exp.Select) -> exp.Order:
    """`order`, in the names of a stage's columns (`order_of_stage`), for
    `reader`, whose FROM reads that stage: each column with the name the
    stage is read by, which a relation joined to it later cannot capture."""
    named = qualifier(relations(reader)[0])
    for column in order.find_all(exp.Column):
        if not column.table and named is not None:
            column.set("table", named.copy())
    return order


def query_read(reader: exp.Select, query: exp.Select) -> exp.Select | None:
    """`query` as the FROM of `reader` reads it, when a step wrapped the
    query it was given in a SELECT of its own (`select * from (query) as
    w`, or a CTE): the node there, which may be a copy. None when `query`
    is not what its FROM reads."""
    read = relations(reader)[:1]
    relation = read[0] if read else None
    found: exp.Expr | None = None
    if isinstance(relation, exp.Subquery):
        found = relation.this
    elif isinstance(relation, exp.Table) and not relation.db:
        found = find_stage(reader, relation.name)
    if isinstance(found, exp.Select) and (found is query or found == query):
        return found
    return None


def makes_groups(query: exp.Select) -> bool:
    """Whether the rows of `query` are groups of the rows it reads."""
    return query.args.get("group") is not None or any(
        has_aggregate(each) for each in query.expressions
    )


def _column_at(stage: exp.Select, position: exp.Literal) -> exp.Expr:
    """What `order by <position>` of `stage` is for the SELECT that reads
    its rows: the column by name, where the stage names it; else the
    position still, which counts the same columns in `select * from stage`
    (a step that then gives that SELECT other columns: `order_reads_rows`)."""
    index = int(position.name) - 1
    before = stage.expressions[: index + 1]
    if 0 <= index < len(stage.expressions) and not any(e.is_star for e in before):
        named = before[index]
        if named.alias_or_name:
            return output_column(named)
        # `select upper(name), x order by 1`: a column auto-alias names
        # when the query is compiled (`upper_name`).
        predicted = _auto_alias(list(stage.expressions), index)
        if predicted is not None:
            return exp.column(predicted)
    return position


def kept_as(select: exp.Select, column: exp.Column) -> exp.Identifier | None:
    """The name of the output column of `select` that holds `column`, a
    column an ORDER BY key of `select` reads; None when no output does.

    Under its own name (the column itself is selected, or a `*` passes it,
    or the key reads the select's alias of that name), or under the name a
    projection gives it (`v as w`, `* rename (v as w)`)."""
    if _column_reading(select, column) != "input":
        return t.cast(exp.Identifier, column.this)
    joined = bool(select.args.get("joins"))
    aliases: set[str] = set()  # of the projections before this one
    for projection in select.expressions:
        star = projection.this if isinstance(projection, exp.Column) else projection
        if isinstance(star, exp.Star):
            for renamed in star.args.get("rename") or []:
                if _same_column(select, renamed.this, column, joined):
                    return t.cast(exp.Identifier, renamed.args["alias"])
        elif isinstance(projection, exp.Alias):
            # (`-x as x, x as k`: the second `x` is the first one's alias.)
            if (
                projection.this.args.get("table") or column.name.lower() not in aliases
            ) and _same_column(select, projection.this, column, joined):
                return t.cast(exp.Identifier, projection.args["alias"])
            aliases.add(projection.alias.lower())
    return None


def _same_column(
    select: exp.Select, projected: exp.Expr, column: exp.Column, joined: bool
) -> bool:
    """Whether `projected`, in the projection of `select`, is the column
    an ORDER BY key of `select` reads as `column`."""
    if not isinstance(projected, exp.Column) or folded(projected) != folded(column):
        return False
    if not column.table or (not projected.table and not joined):
        return True
    return _relation_meant(select, projected) == _relation_meant(select, column)


def _relation_meant(select: exp.Select, column: exp.Column) -> str:
    """The source of `select` that the qualifier of `column` means: the
    one of that name, else the stage `select` reads (the qualifier names a
    table that stage closed over: see `repoint_stage_references`)."""
    qualifier = column.table.lower()
    from_ = select.args.get("from_")
    if qualifier in _sources(select) or from_ is None:
        return qualifier
    return str(from_.this.alias_or_name).lower()


# -- an ordering written before the projection ---------------------------------
# What ORDER BY binds a name to when an output alias and a column of the rows
# read share it, found by running the queries of
# tests/execution/test_window_order_inheritance.py on DuckDB 1.x and
# PostgreSQL 15 (`select id, amount as created_at from o order by ...`):
#
#   order by created_at          the alias (`amount`), on both, also when the
#                                alias is written in another case
#   order by o.created_at        the input column, on both
#   order by created_at + 0      the input column, on both
#   over (order by created_at)   the input column, on both
#   * replace (amount as created_at) ... order by created_at   the replaced
#                                value on DuckDB; `o.created_at` the input
#   from s.o ... order by o.created_at   the input column, on both: the table
#                                name alone qualifies a `schema.table` source
#
# So a name qualified with the relation the SELECT reads is the one form no
# projection can capture. An `order by` sorts the rows of the steps before
# it: when a later step gives the SELECT a projection that could capture one
# of its names, the name is written that way (`order_reads_rows`), and left
# as written everywhere else. PostgreSQL 15 also refuses a subquery in FROM
# without an alias, so an unnamed one that has to qualify a key is given a
# name.
ORDERED = "_ordered"

Warn = t.Callable[..., None]


def relations(select: exp.Select) -> list[exp.Expr]:
    """What `select` reads: the source of its FROM, then of each join."""
    source = select.args.get("from_")
    if source is None:
        return []
    return [source.this, *(join.this for join in select.args.get("joins") or [])]


def qualifier(relation: exp.Expr) -> exp.Identifier | None:
    """What qualifies a column of `relation`: its alias, else its own name
    (`s.orders` is `orders`), as the identifier the query has, quoting
    included. A parenthesized query without a name is given one."""
    if isinstance(relation, exp.Subquery) and not relation.alias:
        relation.set("alias", exp.TableAlias(this=exp.to_identifier(ORDERED)))
    pivots = relation.args.get("pivots") if isinstance(relation, exp.Table) else None
    if pivots:
        # `t PIVOT(...)` has rows of its own, which `t` does not name.
        pivot = pivots[-1]
        if pivot.args.get("alias") is None:
            pivot.set("alias", exp.TableAlias(this=exp.to_identifier(ORDERED)))
        return t.cast(exp.Identifier, pivot.args["alias"].this).copy()
    name = read_by(relation)
    return name.copy() if name is not None else None


def _captured(column: exp.Column, select: exp.Select) -> bool:
    """An output of `select` has the name of `column`, so a bare `ORDER BY`
    would read that output: an alias of anything but the column itself, or a
    `*` whose `replace` / `rename` names it. Names are compared without
    their case, as most databases compare them: a key written with its
    relation reads the same column either way."""
    wanted = column.name.lower()
    for projection in select.expressions:
        star = projection.this if isinstance(projection, exp.Column) else projection
        if isinstance(star, exp.Star):
            if wanted in {name.lower() for name in _star_changes(star)[1]}:
                return True
            continue
        if isinstance(projection, exp.Column):
            continue
        written = projection.unalias()
        if isinstance(written, exp.Column) and written.name.lower() == wanted:
            continue  # the column itself, under its own name
        # What the database calls an unnamed output is the name of the
        # column or function it is built on.
        if (projection.alias or projection.output_name).lower() == wanted:
            return True
    return False


def _has_column(
    relation: exp.Expr, column: exp.Column, select: exp.Select, schema: t.Any
) -> bool | None:
    """Whether `relation` has `column`, when the schema says."""
    if (
        schema is None
        or not isinstance(relation, exp.Table)
        or not isinstance(relation.this, exp.Identifier)
        or find_stage(select, relation.name) is not None
    ):
        return None
    table = schema.get_table(relation.name)
    return None if table is None else table.has_column(column.name)


def _columns_of(select: exp.Select, projections: list[exp.Expr]) -> list[exp.Expr]:
    """`projections` of `select`, the `t.*` of its one relation as `*`."""
    read = relations(select)
    name = read[0].alias_or_name if len(read) == 1 else None
    return [
        exp.Star()
        if isinstance(each, exp.Column)
        and each.table == name
        and each.this == exp.Star()
        else each
        for each in projections
    ]


def order_reads_rows(
    order: exp.Order,
    select: exp.Select,
    before: list[exp.Expr],
    schema: t.Any,
    warn: Warn,
) -> None:
    """Keep `order` reading the rows `select` reads, after a step gave
    `select` another projection than `before`.

    `order by created_at select id, amount as created_at`: bare, the name
    would be the output, so it is written with its relation. A key no
    output can capture stays as written. A position (`order by 2`) counted
    the columns `before`: it stays while those are still the first ones,
    and when they are not it is the column of that position by name, where
    the columns the rows had are known (`schema`); else the order is lost
    (`OrderNotKept`).
    """
    if _columns_of(select, select.expressions[: len(before)]) != _columns_of(
        select, before
    ):
        had = select.copy()
        had.set("expressions", [each.copy() for each in before])
        names = output_names(had, schema)
        for ordered in order.expressions:
            if isinstance(ordered.this, exp.Literal) and ordered.this.is_int:
                index = int(ordered.this.name) - 1
                if names is None or not 0 <= index < len(names):
                    raise OrderNotKept(
                        ordered.this,
                        "`{key}` is a position in the columns the rows had before "
                        "`{step}`, which gives them other columns"
                        + (
                            ""
                            if names is None
                            else f", and they had {len(names)} (positions count from 1)"
                        ),
                        staged=False,
                    )
                ordered.set("this", exp.column(names[index]))
    read = relations(select)
    for ordered in order.expressions:
        for column in list(ordered.this.find_all(exp.Column)):
            if column.table or not _captured(column, select):
                continue
            key = column.sql(dialect="asql")
            known = [_has_column(relation, column, select, schema) for relation in read]
            if known and all(has is False for has in known):
                # Not a column of what the query reads: only the output has
                # this name, and it does not exist yet where this is written.
                raise ASQLCompilationError.from_code(
                    dx.ORDER_NAMES_OUTPUT, node=column, key=key
                )
            if len(read) == 1:
                owner = read[0]
            else:
                owners = [r for r, has in zip(read, known, strict=True) if has]
                if len(owners) != 1 or any(has is None for has in known):
                    raise ASQLCompilationError.from_code(
                        dx.ORDER_KEY_NEEDS_TABLE,
                        node=column,
                        key=key,
                        tables=", ".join(
                            f"`{r.alias_or_name}`" for r in read if r.alias_or_name
                        ),
                    )
                owner = owners[0]
            named = qualifier(owner)
            if named is None:
                continue  # e.g. a table function without an alias
            if known[read.index(owner)] is None:
                warn(dx.ORDER_READS_INPUT_COLUMN, node=column, key=key)
            column.set("table", named)


def find_stage(select: exp.Select, name: str) -> exp.Select | None:
    """The SELECT of the stage `name` that `select` reads: a subquery of
    that name in its FROM or joins, or a CTE in its scope."""
    for relation in relations(select):
        if (
            isinstance(relation, exp.Subquery)
            and relation.alias == name
            and isinstance(relation.this, exp.Select)
        ):
            return relation.this
    scope: exp.Expr | None = select
    while scope is not None:
        with_ = scope.args.get("with_") if isinstance(scope, exp.Query) else None
        for cte in with_.expressions if with_ is not None else ():
            if cte.alias == name and isinstance(cte.this, exp.Select):
                return cte.this if cte.this is not select else None
        scope = scope.parent
    return None


def _auto_alias(projections: list[exp.Expr], index: int) -> str | None:
    """The name auto-alias gives the projection at `index`, which has none
    while the steps are read; None when it gives it none."""
    return language.installed().column_names(projections)[index]


def _by_name(name: exp.Identifier) -> str:
    return name.name


def output_names(select: exp.Select, schema: t.Any = None) -> list[str] | None:
    """The names of the columns `select` returns, in order, when its
    projections say them: a `*` of a stage, a subquery or (with `schema`)
    a table is expanded; None when any is not known."""
    names = output_identifiers(select, schema)
    return None if names is None else [each.name for each in names]


def output_identifiers(
    select: exp.Select,
    schema: t.Any = None,
    key: t.Callable[[exp.Identifier], str] = _by_name,
    named: t.Callable[[t.Any], exp.Identifier] | None = None,
) -> list[exp.Identifier] | None:
    """`output_names` as the identifiers the query wrote, quoted where it
    quoted them. `key` says which names are one column to a star's
    `except` and `rename` (by default the ones spelled alike)."""
    names: list[exp.Identifier] = []
    for index, projection in enumerate(select.expressions):
        star = (
            projection
            if isinstance(projection, exp.Star)
            else projection.this
            if isinstance(projection, exp.Column)
            and isinstance(projection.this, exp.Star)
            else None
        )
        if star is None:
            written = (
                projection.args.get("alias")
                if isinstance(projection, exp.Alias)
                else projection.this
                if isinstance(projection, exp.Column)
                else None
            )
            if isinstance(written, exp.Identifier) and written.name:
                names.append(written.copy())
                continue
            # A call auto-alias names when the query is compiled.
            name = projection.alias_or_name or _auto_alias(select.expressions, index)
            if not name:
                return None
            names.append(exp.to_identifier(name))
            continue
        table = projection.table if isinstance(projection, exp.Column) else None
        relation = relation_of(select, table)
        inner = (
            relation_identifiers(select, relation, schema, key, named)
            if relation is not None
            else None
        )
        if inner is None:
            return None
        gone = {
            key(each.this)
            for each in star.args.get("except_") or star.args.get("except") or []
            if isinstance(each.this, exp.Identifier)
        }
        renamed = {
            key(each.this.this): each.args["alias"]
            for each in star.args.get("rename") or []
            if isinstance(each.this.this, exp.Identifier)
            and isinstance(each.args.get("alias"), exp.Identifier)
        }
        names.extend(
            renamed[key(name)].copy() if key(name) in renamed else name
            for name in inner
            if key(name) not in gone
        )
    return names


def relation_of(select: exp.Select, table: str | None) -> exp.Expr | None:
    """The source of `select` that a `*` (`table` None: the only source)
    or `table.*` returns the columns of."""
    from_ = select.args.get("from_")
    relations = [from_.this] if from_ is not None else []
    joins = [join.this for join in select.args.get("joins") or []]
    if table is None:
        return relations[0] if relations and not joins else None
    return next(
        (each for each in [*relations, *joins] if each.alias_or_name == table), None
    )


def relation_names(
    select: exp.Select, relation: exp.Expr, schema: t.Any = None
) -> list[str] | None:
    """The names of the columns `relation`, a source of `select`, has: a
    subquery's or a stage's, as far as their projections say, or a
    table's, as far as `schema` says."""
    names = relation_identifiers(select, relation, schema)
    return None if names is None else [each.name for each in names]


def relation_identifiers(
    select: exp.Select,
    relation: exp.Expr,
    schema: t.Any = None,
    key: t.Callable[[exp.Identifier], str] = _by_name,
    named: t.Callable[[t.Any], exp.Identifier] | None = None,
) -> list[exp.Identifier] | None:
    """`relation_names` as the identifiers the query wrote. `named` writes
    the identifier of a column the schema has (by default its name, in
    lower case and unquoted)."""
    if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Select):
        return output_identifiers(relation.this, schema, key, named)
    if isinstance(relation, exp.Table) and not relation.args.get("pivots"):
        stage = find_stage(select, relation.name) if not relation.db else None
        if stage is not None:
            return output_identifiers(stage, schema, key, named)
        # `s.t` is the table the schema has by that name, not `t`.
        name = ".".join(part.name for part in relation.parts)
        known = schema.get_table(name) if schema is not None else None
        if known is not None and named is not None:
            return [named(column) for column in known.columns.values()]
        if known is not None:
            return [exp.to_identifier(column) for column in known.columns]
    return None


def stage_before(query: exp.Query, writes: t.Iterable[str]) -> frozenset[str]:
    """What `query` has that a step writing `writes` cannot be merged past:
    empty when the step folds into the SELECT."""
    present = clauses(query)
    blocking: set[str] = set()
    for part in writes:
        blocking |= present & STAGE_BEFORE[part]
    return frozenset(blocking)


def reads_a_pivot(query: exp.Query) -> bool:
    """Whether the FROM of `query` itself is pivoted (not unpivoted, and not
    a pivot inside a stage or a subquery it reads): then a `group by` with no
    block names the columns the pivot keeps as rows."""
    source = query.args.get("from_")
    pivots = (source.this.args.get("pivots") if source is not None else None) or []
    return bool(pivots) and not any(pivot.args.get("unpivot") for pivot in pivots)


def select_all(table: exp.Expr) -> exp.Select:
    """Create SELECT * FROM table expression.

    Every pipeline starts as this.
    """
    return exp.select("*").from_(table, copy=False)


# On a grouped SELECT whose projection is a `select` step's: `group by k
# select ...`, where a block would have put the keys in it.
GROUP_SELECTED_BY_STEP = "asql_group_selected_by_step"


class PipelineStage(Stage):
    """A stage as ASQL's writers walk it: the slots in the order the steps
    that filled them are read in a pipeline, where that is not the order of
    SQL's clauses."""

    def slot_order(self) -> list[str]:
        order = super().slot_order()
        distinct = self.select.args.get("distinct")
        if (
            distinct is not None
            and self.filled("qualify")
            and distinct.args.get("on") is None
        ):
            # SQL filters by QUALIFY before it drops equal rows: a `distinct`
            # written before it would have it read the distinct rows.
            order.remove("distinct")
            order.insert(order.index("qualify") + 1, "distinct")
        return order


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
    if any(query.expressions[0].args.values()):
        # `* EXCLUDE (a)`, `* REPLACE (...)`, `* RENAME (...)` select columns.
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
    if any(query.args.get(key) for key in clause_keys):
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
            column.set("this", output.copy())
            column.set(
                "table", None if bare else read_by_name(scope.args["from_"].this)
            )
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
