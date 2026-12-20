"""Fanout protection for aggregating join queries.

This module implements the pre-aggregation approach described in docs/concepts/fanout.md:
when schema metadata proves that a joined table is on the many side of a relationship,
rewrite supported aggregates on that table into a subquery grouped by the foreign key.

Two sibling rewrites complete the coverage:

- Join-as-filter: a provable many-side join no aggregate references collapses
  to ``SELECT DISTINCT <fk>`` so it keeps filtering without multiplying rows.
- Reverse direction (the FROM side is the many side): the aggregating select is
  re-aggregated through an inner ``GROUP BY <join key>`` stage that captures
  one-side values once per key before the outer aggregation.

A proven fan-out that none of them removes, next to an aggregate it would
inflate, raises ``ASQLCompilationError``: a wrong number is never left to a
comment. ``SET fanout_protection = false`` switches the whole pass off.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

from asql.core.hooks import find_aggregates, is_aggregate
from asql.errors import ASQLCompilationError
from asql.relations import table_in
from asql.stdlib.diagnostics.fanout import FANOUT_COUNT_STAR, FANOUT_UNPROTECTED
from asql.stdlib.diagnostics.fanout_columns import FANOUT_COLUMN_UNDECIDED

if t.TYPE_CHECKING:
    from asql.core import Context
    from asql.core.settings import CompileSettings

# Owner of a column whose table cannot be decided from the schema.
_UNDECIDED = "?"

# Aggregates whose result does not change when input rows repeat.
_DUPLICATE_SAFE = (
    exp.Min,
    exp.Max,
    exp.AnyValue,
    exp.LogicalAnd,
    exp.LogicalOr,
    exp.ArgMin,
    exp.ArgMax,
    exp.ApproxDistinct,
)


@dataclass
class _Edge:
    """A join the schema proves one-to-many: each `one_alias` row can match
    several `many_alias` rows through `many_alias.fk_column`."""

    join: exp.Join
    one_alias: str
    many_alias: str
    fk_column: str
    joined_is_many: bool


@dataclass
class _AggregatePlan:
    aggregate: exp.Expr
    outer_expr: exp.Expr
    inner_selects: list[exp.Expr]


class _Scope:
    """The tables one select reads, and which of them owns a column.

    A qualified column names its owner. An unqualified one is resolved
    through the schema's column lists; when they do not single out one table
    the owner is `_UNDECIDED`, never a guess.
    """

    def __init__(
        self, query: exp.Select, schema: t.Any, target: str | None = None
    ) -> None:
        self.query = query
        # alias -> table name, for plain-table sources
        self.tables: dict[str, str] = {}
        # alias -> schema table with a known column list, else None
        self._known: dict[str, t.Any] = {}
        # alias -> schema table, whether or not it lists columns
        self.listed: dict[str, t.Any] = {}
        # alias -> (as written, as the schema spells it), for a table the
        # schema lists only in another case than the target reads it in
        self.other_case: dict[str, tuple[str, str]] = {}

        from_clause = _select_from(query)
        sources = [from_clause.this] if from_clause else []
        sources += [
            join.this
            for join in query.args.get("joins") or []
            if isinstance(join, exp.Join)
        ]
        for source in sources:
            alias = source.alias_or_name.lower()
            if not alias:
                continue
            table = None
            if isinstance(source, exp.Table):
                self.tables[alias] = source.name.lower()
                table = self.listed[alias] = table_in(schema, source, target)
                other = schema.get_table(source.name) if table is None else None
                if other is not None and other.spelling != source.name:
                    # `Orders` where the target keeps a table's case.
                    self.other_case[alias] = (source.name, other.spelling)
            self._known[alias] = table if table is not None and table.columns else None

        self._output_names = {
            e.alias.lower() for e in query.expressions if isinstance(e, exp.Alias)
        }
        group = query.args.get("group")
        if isinstance(group, exp.Group):
            self._output_names |= {
                e.alias.lower() for e in group.expressions if isinstance(e, exp.Alias)
            }

    def known(self, alias: str) -> t.Any:
        """The schema's table for a source, when it lists the columns."""
        return self._known.get(alias)

    def candidates(self, column: exp.Column) -> list[str]:
        """Sources that have, or may have, an unqualified column's name."""
        name = column.name.lower()
        return [
            alias
            for alias, table in self._known.items()
            if table is None or table.has_column(name)
        ]

    def owner(self, column: exp.Column) -> str | None:
        """The source alias a column reads, `_UNDECIDED`, or None when it
        reads no source of this select (an output alias, an inner scope)."""
        if column.table:
            return column.table.lower()
        if column.find_ancestor(exp.Select) is not self.query:
            return None
        name = column.name.lower()
        candidates = self.candidates(column)
        if name in self._output_names:
            listed = any(self._known[alias] is not None for alias in candidates)
            in_aggregate = _inside_own_aggregate(column, self.query)
            # ORDER BY reads output names first; elsewhere a table's column
            # wins, when the schema lists one.
            in_order = not in_aggregate and column.find_ancestor(exp.Order) is (
                self.query.args.get("order")
            )
            if not candidates or in_order or (not listed and not in_aggregate):
                return None
        if len(candidates) == 1:
            return candidates[0]
        return _UNDECIDED

    def owners(self, expression: exp.Expr) -> set[str]:
        return {
            owner
            for column in expression.find_all(exp.Column)
            if (owner := self.owner(column)) is not None
        }


def protect_fanout_aggregates(
    ast: exp.Expr,
    settings: CompileSettings,
    ctx: Context | None = None,
) -> exp.Expr:
    """Rewrite aggregating join queries so a one-to-many join cannot inflate them.

    - Requires schema metadata and fanout_protection=True
    - Selects with aggregates, grouped or not; joins must be provable from
      schema + ON clause
    - Joined many side with aggregates: pre-aggregated by the foreign key
    - Joined many side no aggregate references: collapsed to SELECT DISTINCT fk
    - FROM-side many table (single reverse equi-join): stage-2 re-aggregation
    - SUM/COUNT/AVG/MIN/MAX of one table cross the pre-aggregation boundary
    - A proven fan-out left in place next to an aggregate it would inflate
      raises ASQLCompilationError
    """
    if not settings.fanout_protection or not settings.schema:
        return ast

    # Materialize before rewriting: the stage-2 rewrite nests a new aggregating
    # SELECT that must not itself be visited by this pass.
    for select in list(ast.find_all(exp.Select)):
        _protect_select(select, settings, ctx)

    return ast


def _protect_select(
    query: exp.Select, settings: CompileSettings, ctx: Context | None = None
) -> None:
    from_clause = _select_from(query)
    if not from_clause or not isinstance(from_clause.this, exp.Table):
        return
    if not any(isinstance(join, exp.Join) for join in query.args.get("joins") or []):
        return
    if not _own_aggregates(query):
        return

    scope = _Scope(query, settings.schema, ctx.target if ctx else None)
    edges = _find_edges(query, scope, settings.schema)
    if not edges:
        return
    _require_decidable(query, scope, edges)
    graph = _join_graph(query, scope)

    diagnostics: list[str] = []
    # Proven fan-outs still in the query after the rewrites, with the reason.
    remaining: list[tuple[_Edge, str]] = []
    forward = [edge for edge in edges if edge.joined_is_many]

    for edge in forward:
        alias = edge.many_alias
        if _depends_on_many_side_shape(query, scope, edge):
            diagnostics.append(
                f"ASQL fanout protection skipped for {alias}: "
                f"query shape depends on raw {alias} rows."
            )
            remaining.append(
                (
                    edge,
                    f"the query reads {alias} columns outside aggregates "
                    "(a group key, filter, sort key or another join's condition)",
                )
            )
            continue

        plans = _collect_aggregate_plans(query, scope, alias)
        if plans is None:
            diagnostics.append(
                f"ASQL fanout protection could not rewrite aggregates on {alias}: "
                f"unsupported aggregate shape or cross-table expression."
            )
            remaining.append(
                (
                    edge,
                    f"an aggregate on {alias} cannot be computed per "
                    f"{edge.fk_column} first (a DISTINCT aggregate, an unsupported "
                    "function, or one that also reads another table)",
                )
            )
            continue

        if not plans:
            _collapse_join_to_distinct_keys(edge)
            diagnostics.append(
                f"ASQL fanout protection: collapsed {alias} to "
                f"DISTINCT {edge.fk_column} before joining (join used as filter)."
            )
        else:
            _preaggregate_join(edge, plans)
            diagnostics.append(
                f"ASQL fanout protection: pre-aggregated {alias} by "
                f"{edge.fk_column} before joining."
            )
        _mark_rewritten(query, alias)

    if query.meta.get("metric_joins"):
        # metric_fanout_check refuses every join left in `remaining` here,
        # with a message about the metric.
        remaining = []

    reverse = [edge for edge in edges if not edge.joined_is_many]
    stage2_diagnostic = (
        None if forward else _apply_reverse_stage2(query, scope, reverse)
    )
    if stage2_diagnostic:
        diagnostics.append(stage2_diagnostic)
    else:
        remaining.extend(
            (
                edge,
                "re-aggregating needs a single join, plain-column group keys "
                f"other than the join key, and no DISTINCT or FILTER aggregate on "
                f"{edge.many_alias}",
            )
            for edge in reverse
        )
        _raise_on_unprotected(query, scope, graph, remaining)

    # Only a joined many side multiplies rows; a reverse (N:1) join cannot,
    # so bare COUNT(*) is already row-accurate there. A rewritten join still
    # warns: the rewrite changed what COUNT(*) counts.
    if forward and _has_bare_count_star(query):
        if ctx is not None:
            ctx.warn(FANOUT_COUNT_STAR, node=_bare_count_star(query))
        # An ignored warning is not said in a comment either.
        if ctx is None or FANOUT_COUNT_STAR.code not in ctx.ignored:
            diagnostics.append(
                "ASQL fanout warning: COUNT(*) counts joined rows at the current "
                "grain and this join can multiply rows; use COUNT(<table>.<column>) "
                "or COUNT(DISTINCT ...) to count entities."
            )

    if diagnostics and settings.include_transpilation_comments:
        query.add_comments(diagnostics)


def _mark_rewritten(query: exp.Select, alias: str) -> None:
    """Record a join whose rows can no longer multiply the select's aggregates."""
    query.meta.setdefault("fanout_rewritten", set()).add(alias)


def _select_from(query: exp.Select) -> exp.Expr | None:
    return query.args.get("from_")


def adds_unmatched_rows(join: exp.Join) -> bool:
    """Whether the join can add rows that have no FROM-side match.

    sqlglot keeps RIGHT/FULL in `side` for SQL input and in `kind` for ASQL's
    join operators, so both are checked.
    """
    shape = f"{join.side or ''} {join.kind or ''}".upper()
    return any(word in shape for word in ("RIGHT", "FULL", "CROSS"))


def equi_join_columns(
    join: exp.Expr, include_outer: bool = False
) -> tuple[exp.Column, exp.Column] | None:
    """The two columns of a rewritable equi-join, or None for other join shapes.

    ``include_outer`` also accepts RIGHT/FULL joins, for risk detection only.
    """
    if not isinstance(join, exp.Join) or not isinstance(join.this, exp.Table):
        return None
    kinds = ("CROSS",) if include_outer else ("RIGHT", "FULL", "CROSS")
    if join.kind and any(kind in join.kind.upper() for kind in kinds):
        return None
    on_expr = join.args.get("on")
    if not isinstance(on_expr, exp.EQ):
        return None
    left_col, right_col = on_expr.this, on_expr.expression
    if not isinstance(left_col, exp.Column) or not isinstance(right_col, exp.Column):
        return None
    return left_col, right_col


def _find_edges(query: exp.Select, scope: _Scope, schema: t.Any) -> list[_Edge]:
    """Every join whose ON clause follows a declared foreign key that is not
    declared unique, in either direction. Outer joins are included: they
    multiply rows just the same, whether or not they can be rewritten."""
    edges: list[_Edge] = []

    for join in query.args.get("joins") or []:
        columns = equi_join_columns(join, include_outer=True)
        if columns is None:
            continue
        joined_alias = join.this.alias_or_name.lower()

        for joined_col, other_col in (columns, columns[::-1]):
            other_alias = scope.owner(other_col)
            if (
                scope.owner(joined_col) != joined_alias
                or other_alias is None
                or other_alias == joined_alias
                or other_alias not in scope.tables
            ):
                continue
            joined_table = scope.tables[joined_alias]
            other_table = scope.tables[other_alias]
            joined_name, other_name = joined_col.name.lower(), other_col.name.lower()

            edge = None
            for rel in schema.find_all_relationships(joined_table, other_table):
                if rel.from_column == joined_name and rel.to_column == other_name:
                    edge = _Edge(join, other_alias, joined_alias, joined_name, True)
                    break
            else:
                for rel in schema.find_all_relationships(other_table, joined_table):
                    if rel.from_column == other_name and rel.to_column == joined_name:
                        edge = _Edge(join, joined_alias, other_alias, other_name, False)
                        break
            if edge is None:
                continue
            many = scope.listed.get(
                joined_alias if edge.joined_is_many else other_alias
            )
            # A unique-declared FK column makes the relationship 1:1.
            if not (many and many.is_column_unique(edge.fk_column)):
                edges.append(edge)
            break

    return edges


def _is_own_aggregate(node: exp.Expr, query: exp.Select) -> bool:
    """An aggregate `query` itself computes: not a window function's, not a
    nested select's, not an argument of another aggregate."""
    if not is_aggregate(node):
        return False
    parent = node.parent
    while parent is not None and parent is not query:
        if isinstance(parent, (exp.Window, exp.Select)) or is_aggregate(parent):
            return False
        parent = parent.parent
    return parent is query


def _own_aggregates(query: exp.Select) -> list[exp.Expr]:
    return [
        aggregate
        for aggregate in find_aggregates(query)
        if _is_own_aggregate(aggregate, query)
    ]


def _extent(aggregate: exp.Expr) -> exp.Expr:
    """The aggregate with its `FILTER (WHERE ...)`, whose columns it reads
    row by row like its argument's."""
    parent = aggregate.parent
    return parent if isinstance(parent, exp.Filter) else aggregate


def _inside_own_aggregate(node: exp.Expr, query: exp.Select) -> bool:
    parent = node.parent
    while parent is not None and parent is not query:
        if _is_own_aggregate(parent, query):
            return True
        if isinstance(parent, exp.Filter) and _is_own_aggregate(parent.this, query):
            return True
        parent = parent.parent
    return False


def _duplicate_sensitive(aggregate: exp.Expr) -> bool:
    """Whether repeating an input row changes the aggregate's result."""
    return not isinstance(aggregate, _DUPLICATE_SAFE) and not isinstance(
        aggregate.this, exp.Distinct
    )


def _bare_count_star(query: exp.Select) -> exp.Count | None:
    for agg in _own_aggregates(query):
        if (
            isinstance(agg, exp.Count)
            and isinstance(agg.this, exp.Star)
            # A metric's COUNT(*) declares its intent: rows of its home model.
            and not agg.meta.get("semantic_metric")
        ):
            return agg
    return None


def _has_bare_count_star(query: exp.Select) -> bool:
    return _bare_count_star(query) is not None


def _depends_on_many_side_shape(query: exp.Select, scope: _Scope, edge: _Edge) -> bool:
    """Whether anything but an aggregate's argument and the join's own ON
    clause reads the many side: a group key, a filter, a sort key, a plain
    projection, another join's condition, a correlated subquery."""
    for column in query.find_all(exp.Column):
        if scope.owner(column) != edge.many_alias:
            continue
        if column.find_ancestor(exp.Join) is edge.join:
            continue
        if not _inside_own_aggregate(column, query):
            return True
    return False


def _require_decidable(query: exp.Select, scope: _Scope, edges: list[_Edge]) -> None:
    """Raise when a column's table cannot be decided and the answer matters.

    Which aggregates a fan-out inflates depends on the table each column
    belongs to; an unqualified name the schema does not place is not guessed.
    """
    if not any(_duplicate_sensitive(agg) for agg in _own_aggregates(query)):
        return
    for column in query.find_all(exp.Column):
        if scope.owner(column) != _UNDECIDED:
            continue
        candidates = scope.candidates(column)
        where = (
            f"it could belong to {' or '.join(candidates)}"
            if candidates
            else "the schema lists it for none of the joined tables"
        )
        for written, listed in scope.other_case.values():
            where = f"`{written}` is not a table the schema lists; it lists `{listed}`"
        edge = edges[0]
        raise ASQLCompilationError.from_code(
            FANOUT_COLUMN_UNDECIDED,
            node=column,
            column=column.name,
            where=where,
            one=edge.one_alias,
            many=edge.many_alias,
        )


def _join_graph(query: exp.Select, scope: _Scope) -> dict[str, set[str]]:
    """Which sources each join's ON clause connects."""
    graph: dict[str, set[str]] = {}
    for join in query.args.get("joins") or []:
        on = join.args.get("on") if isinstance(join, exp.Join) else None
        if on is None:
            continue
        joined = join.this.alias_or_name.lower()
        for other in scope.owners(on) - {joined, _UNDECIDED}:
            graph.setdefault(joined, set()).add(other)
            graph.setdefault(other, set()).add(joined)
    return graph


def _side_of(graph: dict[str, set[str]], start: str, edge: _Edge) -> set[str]:
    """Sources reachable from `start` without crossing `edge`."""
    ends = {edge.one_alias, edge.many_alias}
    seen = {start}
    todo = [start]
    while todo:
        node = todo.pop()
        for neighbour in graph.get(node, ()):
            if neighbour in seen or {node, neighbour} == ends:
                continue
            seen.add(neighbour)
            todo.append(neighbour)
    return seen


def _grouped_by_unique_key(query: exp.Select, scope: _Scope, alias: str) -> bool:
    """Whether a GROUP BY key is a column the schema declares unique in
    `alias` (its primary key, or `unique`).

    Each group then holds one row of that table, so the join that fans out
    into it repeats nothing within a group: `sum(orders.shipping_cost)`
    grouped by `order_items.item_id` is that item's order's cost. A key the
    schema does not call unique, or an expression over one, proves nothing.
    """
    group = query.args.get("group")
    table = scope.known(alias)
    if not isinstance(group, exp.Group) or table is None:
        return False
    return any(
        isinstance(key, exp.Column)
        and scope.owner(key) == alias
        and table.is_column_unique(key.name)
        for key in (expression.unalias() for expression in group.expressions)
    )


def _raise_on_unprotected(
    query: exp.Select,
    scope: _Scope,
    graph: dict[str, set[str]],
    remaining: list[tuple[_Edge, str]],
) -> None:
    """Raise for an aggregate that a fan-out still in the query would inflate.

    A join repeats the rows on its one side, and of everything joined beyond
    them; rows on its many side appear once. So an aggregate is inflated when
    all the tables it reads sit on the one side, unless repeating rows cannot
    change it (MIN, MAX, DISTINCT). Aggregates reading no table (COUNT(*))
    count joined rows by definition.
    """
    for edge, reason in remaining:
        if _grouped_by_unique_key(query, scope, edge.many_alias):
            continue
        one_side = _side_of(graph, edge.one_alias, edge)
        many_side = _side_of(graph, edge.many_alias, edge)
        for aggregate in _own_aggregates(query):
            # A metric's joins are judged by metric_fanout_check.
            if aggregate.meta.get("semantic_metric"):
                continue
            if not _duplicate_sensitive(aggregate):
                continue
            tables = scope.owners(_extent(aggregate))
            if not tables & one_side or tables & many_side:
                continue

            one, many = edge.one_alias, edge.many_alias
            written = aggregate.meta.get("fanout_source") or _extent(aggregate).sql()
            if edge.joined_is_many:
                advice = (
                    f"Aggregate {many} by {edge.fk_column} in an earlier step and "
                    f"join that result, or use an aggregate that repeated rows "
                    f"cannot change (min, max, count(distinct ...))."
                )
            else:
                advice = (
                    f"Start the query from {one} and join {many} to it, or "
                    f"aggregate {many} by {edge.fk_column} in an earlier step "
                    f"and join that result."
                )
            raise ASQLCompilationError.from_code(
                FANOUT_UNPROTECTED,
                node=aggregate,
                aggregate=written,
                tables=" / ".join(sorted(tables)),
                many=many,
                one=one,
                fk_column=edge.fk_column,
                reason=reason,
                advice=advice,
            )


def _preaggregate_join(edge: _Edge, plans: list[_AggregatePlan]) -> None:
    edge.join.set(
        "this",
        exp.Subquery(
            this=_build_preagg_subquery(edge, plans),
            alias=exp.TableAlias(this=exp.to_identifier(edge.many_alias)),
        ),
    )
    for plan in plans:
        written = plan.aggregate.sql()
        for outer in plan.outer_expr.find_all(exp.AggFunc):
            outer.meta["fanout_source"] = written
        plan.aggregate.replace(plan.outer_expr)


def _decompose_aggregate(
    aggregate: exp.Expr,
    index: int,
    outer_column: t.Callable[[str], exp.Column],
) -> tuple[list[exp.Expr], exp.Expr, str] | None:
    """Split a decomposable aggregate into inner selects and an outer combine expression.

    The single home for the aggregate-family combine rules (SUM->SUM,
    COUNT->SUM+COALESCE, AVG->SUM/COUNT, MIN/MAX->self), shared by the forward
    pre-aggregation and the reverse stage-2 rewrite. Returns None for families
    that cannot cross a pre-aggregation boundary.
    """
    inner_selects: list[
        exp.Expr
    ]  # WHY: prevents pyright inferring list[Unknown | Alias] from the if/elif branches
    # DISTINCT over a group is not a combination of DISTINCTs per key, and a
    # FILTER reads rows the pre-aggregation no longer has.
    if isinstance(aggregate.this, exp.Distinct) or _extent(aggregate) is not aggregate:
        return None
    if isinstance(aggregate, exp.Sum):
        inner_alias = _aggregate_alias("sum", index, aggregate)
        outer_expr: exp.Expr = exp.Sum(this=outer_column(inner_alias))
        inner_selects = [
            exp.alias_(
                _build_inner_aggregate(aggregate.copy()), inner_alias, copy=False
            )
        ]
        verb = "SUM()"
    elif isinstance(aggregate, exp.Count):
        inner_alias = _aggregate_alias("count", index, aggregate)
        outer_expr = exp.Sum(
            this=exp.Coalesce(
                this=outer_column(inner_alias),
                expressions=[exp.Literal.number(0)],
            )
        )
        inner_selects = [
            exp.alias_(
                _build_inner_aggregate(aggregate.copy()), inner_alias, copy=False
            )
        ]
        verb = "COUNT()"
    elif isinstance(aggregate, exp.Avg):
        sum_alias = _aggregate_alias("sum", index, aggregate)
        count_alias = _aggregate_alias("count", index, aggregate)
        numerator = exp.Sum(this=outer_column(sum_alias))
        denominator = exp.Nullif(
            this=exp.Sum(
                this=exp.Coalesce(
                    this=outer_column(count_alias),
                    expressions=[exp.Literal.number(0)],
                )
            ),
            expression=exp.Literal.number(0),
        )
        outer_expr = exp.Div(this=numerator, expression=denominator)
        inner_arg = aggregate.this.copy()
        inner_selects = [
            exp.alias_(exp.Sum(this=inner_arg.copy()), sum_alias, copy=False),
            exp.alias_(exp.Count(this=inner_arg), count_alias, copy=False),
        ]
        verb = "AVG()"
    elif isinstance(aggregate, exp.Min):
        inner_alias = _aggregate_alias("min", index, aggregate)
        outer_expr = exp.Min(this=outer_column(inner_alias))
        inner_selects = [
            exp.alias_(
                _build_inner_aggregate(aggregate.copy()), inner_alias, copy=False
            )
        ]
        verb = "MIN()"
    elif isinstance(aggregate, exp.Max):
        inner_alias = _aggregate_alias("max", index, aggregate)
        outer_expr = exp.Max(this=outer_column(inner_alias))
        inner_selects = [
            exp.alias_(
                _build_inner_aggregate(aggregate.copy()), inner_alias, copy=False
            )
        ]
        verb = "MAX()"
    else:
        return None
    return inner_selects, outer_expr, verb


def _collect_aggregate_plans(
    query: exp.Select, scope: _Scope, alias: str
) -> list[_AggregatePlan] | None:
    """How to pre-aggregate every aggregate that reads `alias`: an empty list
    when none does, None when one of them cannot cross the boundary (it also
    reads another table, or its function does not decompose)."""
    plans: list[_AggregatePlan] = []

    for aggregate in _own_aggregates(query):
        tables = scope.owners(_extent(aggregate))
        if alias not in tables:
            continue
        if tables != {alias}:
            return None

        decomposed = _decompose_aggregate(
            aggregate, len(plans), lambda name: exp.column(name, table=alias)
        )
        if decomposed is None:
            return None
        inner_selects, outer_expr, _verb = decomposed

        plans.append(
            _AggregatePlan(
                aggregate=aggregate,
                outer_expr=outer_expr,
                inner_selects=inner_selects,
            )
        )

    return plans


def _aggregate_alias(prefix: str, index: int, aggregate: exp.Expr) -> str:
    column = aggregate.find(exp.Column)
    suffix = column.name.lower() if column else str(index + 1)
    return f"__fanout_{prefix}_{suffix}_{index + 1}"


def _build_preagg_subquery(edge: _Edge, plans: list[_AggregatePlan]) -> exp.Select:
    select = exp.Select()
    fk_expr = exp.column(edge.fk_column, table=edge.many_alias)
    select.select(fk_expr.copy(), copy=False)
    select.from_(edge.join.this.copy(), copy=False)
    select.group_by(fk_expr.copy(), copy=False)

    for plan in plans:
        for inner_select in plan.inner_selects:
            select.select(inner_select, append=True, copy=False)

    return select


def _build_inner_aggregate(aggregate: exp.Expr) -> exp.Expr:
    if isinstance(aggregate, exp.Count) and isinstance(aggregate.this, exp.Star):
        return exp.Count(this=exp.Star())
    return aggregate


def _collapse_join_to_distinct_keys(edge: _Edge) -> None:
    """Replace a join-as-filter many side with SELECT DISTINCT of its join key."""
    subquery = exp.Select(distinct=exp.Distinct()).select(
        exp.column(edge.fk_column, table=edge.many_alias), copy=False
    )
    subquery.from_(edge.join.this.copy(), copy=False)
    edge.join.set(
        "this",
        exp.Subquery(
            this=subquery,
            alias=exp.TableAlias(this=exp.to_identifier(edge.many_alias)),
        ),
    )


@dataclass
class _Stage2Plan:
    aggregate: exp.Expr
    outer_expr: exp.Expr
    inner_selects: list[exp.Expr]
    protects_one_side: bool


def _apply_reverse_stage2(
    query: exp.Select, scope: _Scope, edges: list[_Edge]
) -> str | None:
    """Rewrite FROM-many JOIN-one aggregating selects through an inner GROUP BY join key.

    Conservative: a single reverse-matched equi-join, plain-column group keys
    (or none), no QUALIFY, and every aggregate classifiable (one-side capture
    or decomposable FROM-side family). HAVING, ORDER BY, LIMIT and DISTINCT
    stay on the outer select, which may then only read group keys, output
    names and aggregates. Anything else is left for the unprotected check.

    The inner stage has one row per one-side row and group. Its key is the
    foreign key, except under a RIGHT or FULL join: one-side rows without a
    match have no foreign key and would share a NULL group, so the referenced
    one-side column is the key there (many-side rows without a match then
    share one, where every captured one-side value is NULL anyway).
    """
    if query.args.get("qualify"):
        return None

    joins = query.args.get("joins") or []
    if len(joins) != 1 or len(edges) != 1:
        return None
    one_alias, many_alias = edges[0].one_alias, edges[0].many_alias

    columns = equi_join_columns(joins[0], include_outer=True)
    if columns is None:
        return None
    key_alias = one_alias if adds_unmatched_rows(joins[0]) else many_alias
    fk_col = next((col for col in columns if scope.owner(col) == key_alias), None)
    if fk_col is None:
        return None

    group = query.args.get("group")
    # `group by orders.customer_id as cust`: the projection carries the alias,
    # the key itself is the column.
    group_cols = [
        key.this if isinstance(key, exp.Alias) else key
        for key in (group.expressions if isinstance(group, exp.Group) else [])
    ]
    if not all(isinstance(col, exp.Column) for col in group_cols):
        return None
    group_names = [col.name.lower() for col in group_cols]
    if len(set(group_names)) != len(group_names) or fk_col.name.lower() in group_names:
        return None

    plans = _collect_stage2_plans(query, scope, one_alias, many_alias)
    if plans is None or not any(plan.protects_one_side for plan in plans):
        return None

    def key_of(column: exp.Column) -> tuple[str | None, str]:
        return scope.owner(column), column.name.lower()

    group_keys = {key_of(col) for col in group_cols}
    outer_parts = [
        *query.expressions,
        *(query.args[key] for key in ("having", "order") if query.args.get(key)),
    ]

    # Outside aggregates the outer select can read group keys and output
    # names only.
    outer_columns: list[exp.Column] = []
    for part in outer_parts:
        for column in part.find_all(exp.Column):
            if _inside_own_aggregate(column, query):
                continue
            if scope.owner(column) is not None and key_of(column) not in group_keys:
                return None
            outer_columns.append(column)

    inner = exp.Select()
    inner.set("from_", _select_from(query))
    inner.set("joins", query.args.get("joins"))
    inner.set("where", query.args.get("where"))
    inner.select(exp.column(fk_col.this.copy(), table=key_alias), copy=False)
    for col in group_cols:
        inner.select(exp.alias_(col.copy(), col.this.copy()), copy=False)
    for plan in plans:
        for inner_select in plan.inner_selects:
            inner.select(inner_select, append=True, copy=False)
    inner.group_by(
        exp.column(fk_col.this.copy(), table=key_alias),
        *[col.copy() for col in group_cols],
        copy=False,
    )

    query.set("joins", [])
    query.set("where", None)
    query.set(
        "from_",
        exp.From(
            this=exp.Subquery(
                this=inner,
                alias=exp.TableAlias(this=exp.to_identifier("__fanout_stage2")),
            )
        ),
    )
    for plan in plans:
        plan.aggregate.replace(plan.outer_expr)
    for column in outer_columns:
        if column.table:
            column.replace(exp.Column(this=column.this.copy()))
    query.set(
        "group",
        exp.Group(expressions=[exp.Column(this=col.this.copy()) for col in group_cols])
        if group_cols
        else None,
    )

    return (
        f"ASQL fanout protection: re-aggregated through {key_alias}.{fk_col.name} "
        f"to protect {one_alias} aggregates."
    )


def _collect_stage2_plans(
    query: exp.Select, scope: _Scope, one_alias: str, many_alias: str
) -> list[_Stage2Plan] | None:
    """Classify every aggregate for the stage-2 rewrite, or None if any resists.

    One-side aggregates capture their argument once per join key (MAX is the
    portable capture) and re-apply the original function outside; FROM-side
    aggregates use the shared decomposition rules; bare COUNT(*) decomposes to
    keep SQL joined-row semantics.
    """
    plans: list[_Stage2Plan] = []

    for aggregate in _own_aggregates(query):
        tables = scope.owners(_extent(aggregate))
        index = len(plans)
        # WHY: declared once so mypy (no-redef) and pyright (list invariance)
        # agree across the branch assignments below
        inner_selects: list[exp.Expr]
        outer_expr: exp.Expr

        if (
            not tables
            and isinstance(aggregate, exp.Count)
            and isinstance(aggregate.this, exp.Star)
        ):
            decomposed = _decompose_aggregate(aggregate, index, exp.column)
            if decomposed is None:
                return None
            inner_selects, outer_expr, _ = decomposed
            plans.append(_Stage2Plan(aggregate, outer_expr, inner_selects, False))
        elif tables == {one_alias}:
            if (
                not isinstance(
                    aggregate, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)
                )
                or _extent(aggregate) is not aggregate
            ):
                return None
            argument = aggregate.this
            distinct = isinstance(argument, exp.Distinct)
            if distinct:
                if len(argument.expressions) != 1:
                    return None
                argument = argument.expressions[0]
            elif aggregate.find(exp.Distinct):
                return None
            capture_alias = _aggregate_alias("one", index, aggregate)
            inner_selects = [
                exp.alias_(exp.Max(this=argument.copy()), capture_alias, copy=False)
            ]
            captured: exp.Expr = exp.column(capture_alias)
            if distinct:
                captured = exp.Distinct(expressions=[captured])
            outer_expr = type(aggregate)(this=captured)
            # MIN, MAX and DISTINCT aggregates are right over the raw join;
            # alone they are no reason to restructure the query.
            plans.append(
                _Stage2Plan(
                    aggregate,
                    outer_expr,
                    inner_selects,
                    _duplicate_sensitive(aggregate),
                )
            )
        elif tables == {many_alias}:
            decomposed = _decompose_aggregate(aggregate, index, exp.column)
            if decomposed is None:
                return None
            inner_selects, outer_expr, _ = decomposed
            plans.append(_Stage2Plan(aggregate, outer_expr, inner_selects, False))
        else:
            return None

    return plans
