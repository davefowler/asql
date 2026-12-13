"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core.checked import Signal
from asql.core.hooks import find_aggregates
from asql.core.steps import Stage
from asql.dialect import diagnostics as dx, language
from asql.errors import ASQLCompilationError
from asql.expressions import Spine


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
    if _stars_of_every_relation(select, stars):
        # `orders.*, customers.*` as auto-qualify writes a `*` over a join:
        # the columns of the `*`, under the names the relations give them.
        return "input" if column.table else "name"
    if len(stars) != 1 or not isinstance(stars[0], exp.Star):
        return "input"  # no `*`, or some relations' columns only
    gone, given = _star_changes(stars[0])
    if column.name in gone:
        return "input"
    if column.name in given:
        return "alias" if of_output else "input"
    if column.table and (joined or column.table != source_name):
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
    """A name as it is the same on every target. Two unquoted names that
    differ only in case are one column on every target (DuckDB ignores the
    case, PostgreSQL lowers it, Snowflake raises it); a quoted name is the
    same as another only where both are quoted the same. Whether a quoted
    and an unquoted name are one column depends on the target: the compile
    pass `column_operators` decides that with the target's normalisation."""
    identifier = name.this if isinstance(name, exp.Column) else name
    if isinstance(identifier, exp.Identifier):
        text = identifier.this
        return f'"{text}"' if identifier.quoted else text.lower()
    text = identifier.name if isinstance(identifier, exp.Expr) else identifier
    return str(text).lower()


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
# The order of a stage's rows
# =============================================================================
# A stage has no order of its own: an ORDER BY inside `WITH __tmp1 AS (...)`
# orders nothing a database has to return. When a sorted query is closed
# into a stage, the SELECT that reads it is only marked as being in the
# order of that stage's rows (`ORDER_OF_STAGE`, by `close_stage`); nothing
# is written on the tree. The steps after it write onto that SELECT as onto
# any other, and the writers (ASQL text, Visual ASQL) print the stage and
# the steps, which read back record it again. The compile pass
# `carried_order` (asql/stdlib/rewrites/carried_order.py) writes the
# ORDER BY, once, on the finished tree.

# Select.meta key: the name of the stage (a CTE, or a subquery in its FROM)
# whose rows the SELECT reads, in the order they were sorted in.
ORDER_OF_STAGE = "asql_order_of_stage"
# Select.meta key: the SELECT returns the rows of the stage of this name as
# the user named them (`stash as s` of rows sorted by a key they do not
# have): no order, and none of the columns the stage is given to be sorted by.
HIDES_HELPERS_OF = "asql_hides_helpers_of"
# Select.meta key: the SELECT is the `select * from` a stage that the
# pipeline closed itself, not a pipeline started `from` a stage by name.
READS_ITS_STAGE = "asql_reads_its_stage"
# Select.meta key, beside ORDER_OF_STAGE: the word of the last step that
# wrote on the SELECT, for a refusal made after the query is parsed.
LAST_STEP = "asql_last_step"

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


# Order.meta keys of the ORDER BY the `carried_order` pass writes:
# - CARRIED_ORDER: it is the ordering of the stage the SELECT reads; the
#   user wrote it once, before the stage;
# - CARRIED_HELPERS: the names of the columns a stage was given only to be
#   sorted by (`_o`), which the SELECT leaves out of what it returns;
# - CARRIED_FROM: the name the SELECT reads the stage by.
# (CARRIED_HELPERS is also a Star.meta key: the keys, for the message of a
# target that has to list the columns of that `*`.)
CARRIED_ORDER = "asql_carried_order"
CARRIED_HELPERS = "asql_carried_helpers"
CARRIED_FROM = "asql_carried_from"

# Column.meta key: in an ordering worked out while the query is parsed, a
# key the stage has no column for yet (the compile pass adds one).
_HELPER_TO_BE = "asql_helper_to_be"


def stage_order(query: exp.Expr) -> str | None:
    """The stage `query` reads its rows from in their order, or None."""
    name = query.meta.get(ORDER_OF_STAGE) if isinstance(query, exp.Select) else None
    return name if isinstance(name, str) else None


def end_stage_order(query: exp.Expr) -> None:
    """The rows of `query` are in no order of a stage any more: a step
    sorted them, grouped them or drew a sample."""
    if isinstance(query, exp.Select):
        query.meta.pop(ORDER_OF_STAGE, None)
        query.meta[ORDER_ENDED] = True


# Select.meta key: a step said the rows of this SELECT are in no order of a
# stage (`end_stage_order`), so the parser does not look for one to keep.
ORDER_ENDED = "asql_order_ended"


def ends_carried_order(query: exp.Expr) -> bool:
    """Whether `query`, as a step left it, has rows in an order of its own
    or in none: it is sorted, or its rows are groups."""
    return (
        not isinstance(query, exp.Select)
        or query.args.get("order") is not None
        or query.args.get("group") is not None
        or any(has_aggregate(each) for each in query.expressions)
    )


class OrderNotKept(Signal):
    """A key of the ordering of a stage that the rows read from it cannot
    be sorted by: the key, why, and what to write instead."""

    def __init__(self, key: exp.Expr, why: str, remedy: str) -> None:
        super().__init__(why)
        self.key = key
        self.why = why
        self.remedy = remedy


@dataclass(frozen=True)
class StageKey:
    """One key of the ordering of a stage, as the SELECT that reads the
    stage can sort by it.

    - `ordered`: the key as the stage has it (direction, NULLs);
    - `by_name`: the key in the names of the stage's output, unqualified;
      None when the output does not hold it and a column has to be added;
    - `of_rows`: the key as an expression of the rows the stage reads,
      which that column computes;
    - `positional`: `order by 2` under a `*`: the position stays.
    """

    ordered: exp.Ordered
    by_name: exp.Expr | None
    of_rows: exp.Expr
    positional: bool = False


def reads_as(select: exp.Select, name: str) -> str:
    """The name `select` reads the stage `name` by: the alias of the table
    that reads it (`FROM __tmp1 AS s`, after `stash as s`), else `name`."""
    from_ = select.args.get("from_")
    relations = [from_.this] if from_ is not None else []
    relations += [join.this for join in select.args.get("joins") or []]
    for relation in relations:
        if isinstance(relation, exp.Table) and relation.name == name:
            return relation.alias_or_name
    return name


def find_stage(select: exp.Select, name: str) -> exp.Select | None:
    """The SELECT of the stage `name` that `select` reads: a subquery of
    that name in its FROM or joins, or a CTE in its scope."""
    from_ = select.args.get("from_")
    relations = [from_.this] if from_ is not None else []
    relations += [join.this for join in select.args.get("joins") or []]
    for relation in relations:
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


def qualified(key: exp.Expr, name: str) -> exp.Expr:
    """A copy of `key` with each of its columns read from `name`."""
    copied = key.copy()
    for column in list(copied.find_all(exp.Column)):
        if column.find_ancestor(exp.Query) is None:
            column.set("table", exp.to_identifier(name))
    return copied


def ordering_of(select: exp.Select, schema: t.Any = None) -> exp.Order | None:
    """The ordering of the rows `select` returns: its own ORDER BY, or the
    ordering of the stage it reads them from (`ORDER_OF_STAGE`), its keys
    read from the stage by name. A key the stage has no column for yet is
    a column marked to be one."""
    order = select.args.get("order")
    if order is not None:
        return t.cast(exp.Order, order)
    name = stage_order(select)
    stage = find_stage(select, name) if name is not None else None
    keys = stage_keys(stage, schema) if stage is not None else None
    if name is None or keys is None:
        return None
    terms = []
    for key in keys:
        term = key.ordered.copy()
        if key.by_name is None:
            placeholder = exp.column("_o")
            placeholder.meta[_HELPER_TO_BE] = True
            term.set("this", placeholder)
        elif key.positional:
            term.set("this", key.by_name.copy())
        else:
            term.set("this", qualified(key.by_name, name))
        terms.append(term)
    virtual = exp.Order(expressions=terms)
    virtual.meta[ORDER_BEFORE_PROJECTION] = True
    return virtual


def written_order(select: exp.Select) -> exp.Order | None:
    """The ordering `select` reads its stage in (`ordering_of`), as an
    `order by` before its projection that ASQL text can say where the
    pipeline does not go on from the stage (a `with recursive`); None when
    it has none, or a key the stage has no column for."""
    if select.args.get("order") is not None or stage_order(select) is None:
        return None
    try:
        order = ordering_of(select)
    except OrderNotKept:
        return None
    if order is None or any(
        ordered.this.meta.get(_HELPER_TO_BE) for ordered in order.expressions
    ):
        return None
    return order


def stage_keys(stage: exp.Select, schema: t.Any = None) -> list[StageKey] | None:
    """The keys of the ordering of `stage`'s rows (`ordering_of`) as a
    SELECT that reads `stage` can sort by them; None when its rows have no
    ordering to carry (none, or a random one, which would be drawn again).

    - a key that is the same read against the stage's output (the column
      itself, or the alias the key named) is read by name;
    - a key of input columns the output does not hold under their names
      (`order by x select -x as x`, `order by t.id` over a join) needs a
      column of its own in the stage;
    - where neither can be done `OrderNotKept` says why.
    """
    order = ordering_of(stage, schema)
    if order is None or order.find(exp.Rand):
        return None
    reads_input = bool(order.meta.get(ORDER_BEFORE_PROJECTION))
    projections = list(stage.expressions)
    keys: list[StageKey] = []
    for ordered in order.expressions:
        key = ordered.this
        if key.meta.get(_HELPER_TO_BE):
            keys.append(StageKey(ordered, None, key))
            continue
        if isinstance(key, exp.Literal) and key.is_int:
            # `order by 2` counts the columns of the select it was written
            # on; the reading query may have others. By name it is the same
            # column there: the name the select gives it, or, under a `*`,
            # the name of the column the `*` puts there when the stages or
            # the schema say what it reads. Else the position stays, and
            # only a query that starts with that `*` can read it
            # (`positions_kept`).
            index = int(key.name) - 1
            names = output_names(stage, schema)
            _within(key, index, projections, names)
            before = projections[: index + 1]
            if len(before) == index + 1 and not any(each.is_star for each in before):
                named = before[index]
                if named.alias_or_name:
                    keys.append(
                        StageKey(ordered, output_column(named), named.unalias())
                    )
                elif (predicted := _auto_alias(projections, index)) is not None:
                    # `select upper(name), x order by 1`: a column auto-alias
                    # names when the query is compiled (`upper_name`), when
                    # the keys are read again.
                    keys.append(StageKey(ordered, exp.column(predicted), named.copy()))
                else:
                    # A column with no name SQL's would be the same on every
                    # target: carried in one of its own.
                    keys.append(StageKey(ordered, None, named.copy()))
                continue
            if (
                names is not None
                and 0 <= index < len(names)
                and names.count(names[index]) == 1
            ):
                column = exp.column(names[index])
                keys.append(StageKey(ordered, column, column))
            else:
                keys.append(StageKey(ordered, key, key, positional=True))
            continue
        reading = output_reading(stage, key, reads_input)
        if reading == "name":
            by_name = key.copy()
            for column in by_name.find_all(exp.Column):
                column.set("table", None)
            keys.append(StageKey(ordered, by_name, key))
            continue
        of_rows: exp.Expr | None = key
        if reading is None:
            # `select x * 2 as y order by y + x`: carried as what it is of
            # the rows read, `x * 2 + x`.
            of_rows = key_of_input(stage, key)
            if of_rows is None:
                raise OrderNotKept(
                    key,
                    "it reads a column the select leaves out and an alias "
                    "that is no expression of one row",
                    "Sort by the columns the `select` reads, or give the key "
                    "a name in the `select` (`..., {key} as sort_key`) and "
                    "sort by that name.",
                )
        distinct = stage.args.get("distinct")
        if distinct is not None and not distinct.args.get("on"):
            raise OrderNotKept(
                key,
                "the `distinct` rows do not have it",
                "Add `{key}` to the `select distinct`, which then also tells "
                "the rows apart by it, or sort by a column the `select "
                "distinct` has.",
            )
        keys.append(StageKey(ordered, None, t.cast(exp.Expr, of_rows)))
    return keys


def needs_a_helper(query: exp.Query) -> bool:
    """Whether the rows of `query`, closed into a stage, can be read in
    their order only through a column added to that stage for it."""
    if not isinstance(query, exp.Select):
        return False
    try:
        keys = stage_keys(query)
    except OrderNotKept:
        return False  # the stage is refused when it is closed
    return keys is not None and any(key.by_name is None for key in keys)


def distinct_keeps_order(order: exp.Order, projections: t.Sequence[exp.Expr]) -> bool:
    """Whether rows made distinct on `projections` can stay in `order`:
    each key is a column they have, as it was. `order by x select distinct
    g` has rows with no `x`; which of the rows with one `g` would give its
    place is not said, and SQL takes no ORDER BY outside the list of a
    SELECT DISTINCT. A key the rows have only in a column added to be
    sorted by is not one of theirs either."""
    if any(ordered.this.meta.get(_HELPER_TO_BE) for ordered in order.expressions):
        return False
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


def written_keys(select: exp.Select) -> str:
    """The keys of the `order by` the user wrote that `select`'s rows are
    in, through the stages it reads them from: for a message."""
    current: exp.Select | None = select
    while current is not None and current.args.get("order") is None:
        name = stage_order(current)
        current = find_stage(current, name) if name is not None else None
    order = current.args.get("order") if current is not None else None
    if order is None:
        return ""
    return ", ".join(each.sql(dialect="asql") for each in order.expressions)


def relation_reading(result: exp.Select, query: exp.Select) -> str | None:
    """The name `result` reads `query` by, when a step wrapped the query it
    was given in a new SELECT (`select * from (query) as w`, or a CTE):
    None when `query` is not what its FROM reads."""
    from_ = result.args.get("from_")
    relation = from_.this if from_ is not None else None
    # The query itself, or a copy (`query.subquery("w")` copies it).
    if isinstance(relation, exp.Subquery) and (
        relation.this is query or relation.this == query
    ):
        if not relation.alias:
            name = helper_name(result, "_ordered")
            relation.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
        return relation.alias
    if isinstance(relation, exp.Table) and not relation.db:
        stage = find_stage(result, relation.name)
        if stage is not None and (stage is query or stage == query):
            return relation.alias_or_name
    return None


def starts_with_the_stage(select: exp.Select, name: str) -> bool:
    """Whether the columns `select` returns start with those of the stage
    `name` it reads, as they are: a `*` (or `name.*`) that leaves none out,
    renames or replaces none, first. A position in the stage's columns is
    the same position there."""
    from_ = select.args.get("from_")
    relation = from_.this if from_ is not None else None
    if relation is None or relation.alias_or_name != name or not select.expressions:
        return False
    first = select.expressions[0]
    star = (
        first
        if isinstance(first, exp.Star)
        else first.this
        if isinstance(first, exp.Column)
        and isinstance(first.this, exp.Star)
        and first.table == name
        else None
    )
    return isinstance(star, exp.Star) and not any(
        star.args.get(arg) for arg in ("except_", "except", "replace", "rename")
    )


def positions_kept(select: exp.Select, schema: t.Any = None) -> None:
    """Raise `OrderNotKept` when `select` reads a stage in the order of a
    key that is a position (`order by 2` under a `*` whose columns are not
    known by name) and its own columns no longer start with the stage's."""
    name = stage_order(select)
    stage = find_stage(select, name) if name is not None else None
    if name is None or stage is None:
        return
    try:
        keys = stage_keys(stage, schema)
    except OrderNotKept:
        return  # refused where the stage was closed
    for key in keys or ():
        if key.positional and not starts_with_the_stage(select, name):
            raise OrderNotKept(
                key.ordered.this,
                "it is a position in the columns the rows had, which are not "
                "known by name, and this step gives the rows other columns",
                "Sort by the column's name (`order by name`), or give the "
                "query a `schema=` that says the table's columns.",
            )


def _auto_alias(projections: list[exp.Expr], index: int) -> str | None:
    """The name auto-alias gives the projection at `index`, which has none
    while the steps are read; None when it gives it none."""
    return language.installed().column_names(projections)[index]


def _within(
    key: exp.Expr, index: int, projections: list[exp.Expr], names: list[str] | None
) -> None:
    """Raise `OrderNotKept` when the position `index + 1` is past the
    columns there are, where their number is known."""
    count = (
        len(names)
        if names is not None
        else None
        if any(each.is_star for each in projections)
        else len(projections)
    )
    if index < 0 or (count is not None and index >= count):
        raise OrderNotKept(
            key,
            "positions count from 1"
            if index < 0
            else f"there is no column {index + 1}, the rows have {count} "
            + ("column" if count == 1 else "columns"),
            "Sort by a position from 1 to the number of columns, or by the "
            "column's name.",
        )


def _as_bare_stars(select: exp.Select, projections: list[exp.Expr]) -> list[exp.Expr]:
    """`projections` with `t.*` written `*` when `t` is the only relation
    `select` reads: the same columns (`order by 2 select t.*`)."""
    from_ = select.args.get("from_")
    only = (
        from_.this.alias_or_name
        if from_ is not None and not select.args.get("joins")
        else None
    )
    return [
        exp.Star()
        if isinstance(each, exp.Column)
        and isinstance(each.this, exp.Star)
        and not each.this.args.get("except_")
        and each.table == only
        else each
        for each in projections
    ]


def name_positions(
    order: exp.Order, select: exp.Select, before: list[exp.Expr], schema: t.Any = None
) -> None:
    """Write each position of `order` (`order by 2`), counted in the
    columns `before` that a step replaced with those of `select`, as the
    column it names, so it does not count `select`'s columns instead.
    Raise `OrderNotKept` when the column has no name to write it by."""
    if _as_bare_stars(select, select.expressions[: len(before)]) == _as_bare_stars(
        select, before
    ):
        return  # the columns before are still the first ones
    written = select.copy()
    written.set("expressions", [each.copy() for each in before])
    names: list[str] | None = None
    for ordered in order.expressions:
        key = ordered.this
        if not (isinstance(key, exp.Literal) and key.is_int):
            continue
        index = int(key.name) - 1
        if 0 <= index < len(before) and not any(e.is_star for e in before[: index + 1]):
            ordered.set("this", before[index].unalias().copy())
            continue
        if names is None:
            names = output_names(written, schema)
        _within(key, index, before, names)
        if (
            names is not None
            and 0 <= index < len(names)
            and names.count(names[index]) == 1
        ):
            ordered.set("this", exp.column(names[index]))
            continue
        raise OrderNotKept(
            key,
            "it is a position in the columns the rows had, which are not "
            "known by name, and this step gives the rows other columns",
            "Sort by the column's name (`order by name`), or give the "
            "query a `schema=` that says the table's columns.",
        )


def contains_query(result: exp.Expr, query: exp.Select) -> bool:
    """Whether `query`, or a copy of it, is anywhere in `result`."""
    return any(node is query or node == query for node in result.find_all(exp.Select))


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


def uses_its_order(query: exp.Query) -> bool:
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
        or any(each.find(exp.Window) for each in query.expressions)
    )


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
# Such an ordering is written back before the projection (`PipelineStage`).
ORDER_BEFORE_PROJECTION = "asql_order_before_projection"


def ordered_before_projection(select: exp.Expr) -> bool:
    """The ORDER BY of `select` was written before the step that set its
    projection, and is written back before it."""
    order = select.args.get("order")
    return bool(order is not None and order.meta.get(ORDER_BEFORE_PROJECTION))


class PipelineStage(Stage):
    """A stage as ASQL's writers walk it: the slots in the order the steps
    that filled them are read in a pipeline, where that is not the order of
    SQL's clauses."""

    def slot_order(self) -> list[str]:
        order = super().slot_order()
        if ordered_before_projection(self.select):
            order.remove("order")
            order.insert(order.index("group"), "order")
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
