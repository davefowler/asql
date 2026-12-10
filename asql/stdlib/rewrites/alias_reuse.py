"""Reusable column aliases: a projection may use an alias defined before it.

    from order_items select price * quantity as revenue, revenue * 0.9 as net

An earlier alias wins over a source column of the same name. DuckDB resolves
such references itself, except when the alias shadows a column the SELECT
also reads (there DuckDB would take the column), so that case is rewritten
for DuckDB too. Every other target gets one of two rewrites, for every SELECT
of the statement (CTE bodies, subqueries and set-operation branches included):

- a row-level SELECT becomes a chain of steps, each computing the aliases
  whose inputs the step before it has. The steps carry exactly the source
  columns that later steps and the final SELECT read, under names that
  cannot collide, so table qualifiers and shadowing aliases are safe;
- a grouped or aggregating SELECT cannot be split (the later expressions may
  hold aggregates of their own), so references are replaced by the
  expression they name: `sum(amount) as total, total / count(*) as avg`
  compiles to `SUM(amount) / COUNT(*)`.

The same replacement makes aliases usable in HAVING and inside ORDER BY
expressions, where PostgreSQL and others do not accept output names.
"""

from __future__ import annotations

import itertools
import typing as t
from collections import Counter
from dataclasses import dataclass

from sqlglot import exp

from asql.core.hooks import is_aggregate
from asql.dialect.staging import CARRIED_KEY
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.functions import ALIAS_NOT_REUSABLE

# Functions whose value differs on each evaluation: an alias of one cannot be
# replaced by its expression.
_VOLATILE_TYPES = (exp.Rand, exp.Randn, exp.Uuid)
_VOLATILE_NAMES = frozenset(
    {
        "random",
        "rand",
        "uuid",
        "gen_random_uuid",
        "uuid_generate_v4",
        "generate_uuid",
        "uuid_string",
        "newid",
        "nextval",
    }
)
_AGGREGATE_WRAPPERS = (exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)
# Nodes that never need parentheses when they replace a column reference.
_ATOMIC = (exp.Column, exp.Literal, exp.Func, exp.Paren, exp.Window)


class _CannotChain(Exception):
    """The step chain cannot express this SELECT; try replacing references."""


# -----------------------------------------------------------------------------
# Reading a SELECT
# -----------------------------------------------------------------------------


def _is_star(node: exp.Expr) -> bool:
    return isinstance(node, exp.Star) or (
        isinstance(node, exp.Column) and isinstance(node.this, exp.Star)
    )


def _columns(
    node: exp.Expr, nested: bool = False
) -> t.Iterator[tuple[exp.Column, bool]]:
    """Each column under `node`, in order, with whether a nested query holds it."""
    if isinstance(node, exp.Column):
        if not isinstance(node.this, exp.Star):
            yield node, nested
        else:
            yield from _columns(node.this, nested)
        return
    if isinstance(node, exp.Star):
        # `* EXCLUDE (x)` names columns of the source, read by no expression:
        # `select -x as x, *` is not a reference to the alias.
        for replaced in node.args.get("replace") or ():
            yield from _columns(replaced, nested)
        return
    inner = nested or isinstance(node, exp.Query)
    for child in node.iter_expressions():
        yield from _columns(child, inner)


def _own_nodes(node: exp.Expr) -> t.Iterator[exp.Expr]:
    """`node` and its descendants, without entering nested queries."""
    yield node
    if isinstance(node, exp.Query):
        return
    for child in node.iter_expressions():
        yield from _own_nodes(child)


def _is_window_function(aggregate: exp.Expr) -> bool:
    """Whether an aggregate call is the function of an OVER clause."""
    node, parent = aggregate, aggregate.parent
    while isinstance(parent, _AGGREGATE_WRAPPERS):
        node, parent = parent, parent.parent
    return isinstance(parent, exp.Window) and parent.this is node


def _has_aggregate(node: exp.Expr) -> bool:
    return any(is_aggregate(n) and not _is_window_function(n) for n in _own_nodes(node))


def _is_volatile(node: exp.Expr) -> bool:
    return any(
        isinstance(n, _VOLATILE_TYPES)
        or (isinstance(n, exp.Anonymous) and n.name.lower() in _VOLATILE_NAMES)
        for n in node.walk()
    )


def _is_aggregating(select: exp.Select) -> bool:
    if select.args.get("group") is not None:
        return True
    having = select.args.get("having")
    return any(
        _has_aggregate(node)
        for node in [*select.expressions, *([having] if having is not None else [])]
    )


def _reference_context(column: exp.Column, root: exp.Expr) -> tuple[bool, bool]:
    """(inside an aggregate call, inside a window function) below `root`."""
    in_aggregate = in_window = False
    current: exp.Expr = column
    while current is not root and current.parent is not None:
        parent = current.parent
        if isinstance(parent, exp.Window):
            in_window = True
        elif is_aggregate(parent) and not _is_window_function(parent):
            in_aggregate = True
        current = parent
    return in_aggregate, in_window


@dataclass
class _Projection:
    node: exp.Expr
    alias: str | None
    # 0: computable from the sources; n: needs an alias of level n - 1.
    level: int


@dataclass
class _Analysis:
    projections: list[_Projection]
    # Some projection refers to an earlier alias.
    reuses: bool
    # ... and that alias has the name of a column the SELECT also reads.
    shadowed: bool


def _analyze(select: exp.Select, aggregating: bool) -> _Analysis:
    """Find the references to earlier aliases, left to right.

    In an aggregating SELECT a name inside an aggregate call cannot be an
    alias of an aggregate (`sum(amount) as amount, avg(amount)`): it is the
    source column. Nor is a name inside a nested query replaced there.
    """
    levels: dict[str, int] = {}
    aggregates: dict[str, bool] = {}
    source_names: set[str] = set()
    projections: list[_Projection] = []
    reuses = shadowed = False
    # The names in a carried key are source columns wherever it stands, so
    # an alias of such a name shadows a column the SELECT reads.
    for node in select.expressions:
        if node.meta.get(CARRIED_KEY):
            source_names.update(
                column.name
                for column, nested in _columns(node)
                if not column.table and not nested
            )
        # So are the names a `*` leaves out or renames (`* EXCLUDE (c)`):
        # no expression reads them, and the source has them.
        star = node.this if isinstance(node, exp.Column) else node
        if isinstance(star, exp.Star):
            source_names.update(
                column.name
                for entry in (
                    *(star.args.get("except_") or ()),
                    *(star.args.get("rename") or ()),
                )
                for column in [entry.this if isinstance(entry, exp.Alias) else entry]
                if isinstance(column, exp.Column) and not column.table
            )

    for node in select.expressions:
        used: set[str] = set()
        if node.meta.get(CARRIED_KEY):
            # The compiler's own column: no projection after it reads it.
            projections.append(_Projection(node, node.alias, 0))
            continue
        for column, nested in _columns(node):
            if column.table:
                continue
            name = column.name
            is_reference = name in levels
            if is_reference and aggregating:
                in_aggregate, _ = _reference_context(column, node)
                is_reference = not nested and not (in_aggregate and aggregates[name])
            if is_reference:
                used.add(name)
            elif not nested:
                source_names.add(name)
        level = 1 + max(levels[name] for name in used) if used else 0
        alias = node.alias if isinstance(node, exp.Alias) else None
        projections.append(_Projection(node, alias, level))
        reuses = reuses or bool(used)
        shadowed = shadowed or any(name in source_names for name in used)
        if alias:
            levels[alias] = level
            aggregates[alias] = _has_aggregate(node) or any(
                aggregates[name] for name in used
            )
    return _Analysis(projections, reuses, shadowed)


# -----------------------------------------------------------------------------
# Replacing a reference by the expression it names
# -----------------------------------------------------------------------------


@dataclass
class _Definition:
    expression: exp.Expr
    aggregate: bool
    window: bool
    volatile: bool


def _define(expression: exp.Expr) -> _Definition:
    return _Definition(
        expression,
        aggregate=_has_aggregate(expression),
        window=expression.find(exp.Window) is not None,
        volatile=_is_volatile(expression),
    )


def _inline(root: exp.Expr, definitions: dict[str, _Definition], strict: bool) -> None:
    """Replace the alias references below `root` (not `root` itself) in place.

    A reference that cannot be replaced raises when `strict`, and is left as
    written otherwise.
    """
    for column, nested in list(_columns(root)):
        if column is root or column.table or nested:
            continue
        definition = definitions.get(column.name)
        if definition is None:
            continue
        in_aggregate, in_window = _reference_context(column, root)
        if in_aggregate and definition.aggregate:
            continue
        reason = None
        if definition.volatile:
            reason = "its value differs each time it is evaluated"
        elif definition.window and (in_aggregate or in_window):
            reason = (
                "a window function cannot be used inside another window "
                "function or an aggregate"
            )
        if reason is not None:
            if strict:
                raise ASQLCompilationError.from_code(
                    ALIAS_NOT_REUSABLE,
                    node=column,
                    alias=column.name,
                    expression=root.sql(),
                    reason=reason,
                )
            continue
        replacement = definition.expression.copy()
        if not isinstance(replacement, _ATOMIC):
            replacement = exp.Paren(this=replacement)
        column.replace(replacement)


def _inline_projections(select: exp.Select) -> dict[str, _Definition]:
    """Replace alias references in the projections; returns every alias."""
    definitions: dict[str, _Definition] = {}
    projections: list[exp.Expr] = []
    for node in select.expressions:
        if node.meta.get(CARRIED_KEY):
            projections.append(node)
            continue
        if isinstance(node, exp.Column) and not node.table and node.name in definitions:
            # `sum(amount) as total, total`: the same value, under its name.
            node = exp.Alias(
                this=definitions[node.name].expression.copy(), alias=node.this.copy()
            )
        elif not _is_star(node):
            _inline(node, definitions, strict=True)
        projections.append(node)
        if isinstance(node, exp.Alias):
            definitions[node.alias] = _define(node.this)
    select.set("expressions", projections)
    return definitions


def _inline_clauses(select: exp.Select, definitions: dict[str, _Definition]) -> None:
    """HAVING, and ORDER BY keys that compute with an alias, see no output
    names on PostgreSQL and others: give them the expressions."""
    if not definitions:
        return
    having = select.args.get("having")
    if having is not None:
        _inline(having, definitions, strict=False)
    order = select.args.get("order")
    for ordered in order.expressions if order is not None else []:
        # A key that is the alias alone is valid everywhere.
        if not isinstance(ordered.this, exp.Column):
            _inline(ordered, definitions, strict=False)


# -----------------------------------------------------------------------------
# The step chain
# -----------------------------------------------------------------------------


def _source_names(select: exp.Select) -> list[str]:
    from_ = select.args.get("from_")
    nodes = [from_.this] if from_ is not None else []
    nodes += [join.this for join in select.args.get("joins") or []]
    return [node.alias_or_name for node in nodes]


class _Carried:
    """The source columns the steps hand on, and the names they travel under.

    With a `*` in the SELECT the steps hand on everything, so nothing is
    renamed: a qualifier is dropped when it names the only source, and any
    other qualified reference cannot be chained.
    """

    def __init__(self, select: exp.Select, alias_names: set[str], star: bool) -> None:
        self._sources = _source_names(select)
        self._aliases = alias_names
        self._star = star
        self._first: dict[tuple[str, str], exp.Column] = {}
        self._names: dict[tuple[str, str], str] | None = None

    def _external(
        self, node: exp.Expr, defined: t.Collection[str]
    ) -> list[tuple[exp.Column, bool]]:
        """The columns under `node` that come from the SELECT's sources."""
        found = []
        for column, nested in _columns(node):
            if not column.table and (nested or column.name in defined):
                # An alias, or a nested query's own column.
                continue
            if nested and column.table not in self._sources:
                continue
            found.append((column, nested))
        return found

    def collect(self, node: exp.Expr, defined: t.Collection[str]) -> None:
        for column, _ in self._external(node, defined):
            if self._star:
                single = len(self._sources) == 1 and column.table == self._sources[0]
                if column.table and not single:
                    raise _CannotChain(column.sql())
                continue
            self._first.setdefault((column.table, column.name), column)

    def _name(self, key: tuple[str, str]) -> str:
        if self._names is None:
            counts = Counter(name for _, name in self._first)
            names = {
                key: key[1]
                for key in self._first
                if counts[key[1]] == 1 and key[1] not in self._aliases
            }
            taken = self._aliases | set(names.values())
            for table, name in self._first:
                if (table, name) in names:
                    continue
                base = candidate = f"_{table or 'src'}_{name}"
                for number in itertools.count(2):
                    if candidate not in taken:
                        break
                    candidate = f"{base}_{number}"
                names[(table, name)] = candidate
                taken.add(candidate)
            self._names = names
        return self._names[key]

    def projections(self) -> list[exp.Expr]:
        """What the first step selects to hand the columns on."""
        result: list[exp.Expr] = []
        for key, column in self._first.items():
            name = self._name(key)
            result.append(
                column.copy()
                if name == key[1]
                else exp.Alias(this=column.copy(), alias=exp.to_identifier(name))
            )
        return result

    def output(self, column: exp.Column) -> exp.Expr:
        """A plain column of the SELECT, read from the last step."""
        name = self._name((column.table, column.name))
        if name == column.name:
            return exp.Column(this=column.this.copy())
        return exp.Alias(this=exp.column(name), alias=column.this.copy())

    def rewrite(
        self, node: exp.Expr, defined: t.Collection[str], read_from: str
    ) -> exp.Expr:
        """A copy of `node` that reads the carried columns from step `read_from`."""
        holder = exp.Paren(this=node.copy())
        for column, nested in self._external(holder, defined):
            column.replace(
                exp.Column(
                    this=self._identifier(column),
                    # Inside a nested query the bare name could be captured
                    # by one of that query's own columns.
                    table=exp.to_identifier(read_from) if nested else None,
                )
            )
        return holder.this.pop()

    def _identifier(self, column: exp.Column) -> exp.Identifier:
        name = None if self._star else self._name((column.table, column.name))
        if name is None or name == column.name:
            return t.cast(exp.Identifier, column.this.copy())
        return exp.to_identifier(name)


def _chain(
    select: exp.Select,
    projections: list[_Projection],
    prefix: str,
    as_ctes: bool,
) -> exp.Select:
    """The chain of steps for a row-level SELECT, as CTEs or derived tables."""
    alias_names = {p.alias for p in projections if p.alias}
    star = any(_is_star(p.node) for p in projections)
    # An unaliased expression is computed by the final SELECT (or, beside a
    # `*`, by a step, since the final SELECT is then `*` alone).
    depth = max((p.level for p in projections if star or p.alias), default=0)
    step_names = [f"{prefix}_{level}" for level in range(depth + 1)]
    last = step_names[-1]

    # WHERE filters rows before any window is computed, so it stays on the
    # first step unless it refers to an alias the chain computes. ORDER BY,
    # LIMIT, OFFSET, DISTINCT and QUALIFY apply to the finished rows.
    where = select.args.get("where")
    where_last = where is not None and any(
        not column.table and column.name in alias_names for column, _ in _columns(where)
    )
    final_clauses = ["order", "qualify", "distinct"] + (["where"] if where_last else [])

    carried = _Carried(select, alias_names, star)
    defined: set[str] = set()
    # What each projection may treat as an alias: the ones defined before it.
    visible: list[frozenset[str]] = []
    for projection in projections:
        visible.append(frozenset(defined))
        in_first_step = projection.level == 0 and (star or projection.alias)
        if not in_first_step and not _is_star(projection.node):
            carried.collect(projection.node, defined)
        if projection.alias and not projection.node.meta.get(CARRIED_KEY):
            defined.add(projection.alias)
    for clause in final_clauses:
        if select.args.get(clause) is not None:
            carried.collect(select.args[clause], alias_names)

    # First step: the SELECT's own sources and filters.
    first = select.copy()
    own_with = first.args.get("with_")
    for clause in ("order", "limit", "offset", "qualify", "distinct", "with_"):
        first.set(clause, None)
    if where_last:
        first.set("where", None)
    if star:
        first_expressions = [p.node.copy() for p in projections if p.level == 0]
    else:
        first_expressions = carried.projections() + [
            p.node.copy() for p in projections if p.level == 0 and p.alias
        ]
    first.set("expressions", first_expressions)
    steps: list[exp.Select] = [first]

    # Later steps: everything so far, plus what has become computable.
    for level in range(1, len(step_names)):
        read_from = step_names[level - 1]
        computed = [
            carried.rewrite(p.node, visible[index], read_from)
            for index, p in enumerate(projections)
            if p.level == level and (star or p.alias)
        ]
        steps.append(exp.Select(expressions=[exp.Star(), *computed]))

    # The SELECT as written, over the last step.
    final_expressions: list[exp.Expr] = []
    for index, projection in enumerate(projections):
        node = projection.node
        if star:
            continue
        if projection.alias:
            final_expressions.append(exp.Column(this=node.args["alias"].copy()))
        elif isinstance(node, exp.Column) and (
            node.table or node.name not in visible[index]
        ):
            final_expressions.append(carried.output(node))
        else:
            final_expressions.append(carried.rewrite(node, visible[index], last))
    final = exp.Select(expressions=final_expressions or [exp.Star()])
    for clause in final_clauses:
        if select.args.get(clause) is not None:
            final.set(clause, carried.rewrite(select.args[clause], alias_names, last))
    for clause in ("limit", "offset"):
        if select.args.get(clause) is not None:
            final.set(clause, select.args[clause].copy())

    readers = [*steps[1:], final]
    if as_ctes:
        for name, reader in zip(step_names, readers, strict=True):
            reader.set("from_", exp.From(this=exp.to_table(name)))
        ctes = [
            exp.CTE(this=step, alias=exp.TableAlias(this=exp.to_identifier(name)))
            for name, step in zip(step_names, steps, strict=True)
        ]
        # The SELECT's own CTEs come first: the first step reads them.
        own = own_with.expressions if own_with is not None else []
        final.set(
            "with_",
            exp.With(
                expressions=[*own, *ctes],
                recursive=own_with.args.get("recursive") if own_with else None,
            ),
        )
    else:
        for name, step, reader in zip(step_names, steps, readers, strict=True):
            reader.set(
                "from_",
                exp.From(
                    this=exp.Subquery(
                        this=step, alias=exp.TableAlias(this=exp.to_identifier(name))
                    )
                ),
            )
        if own_with is not None:
            final.set("with_", own_with)
    return final


# -----------------------------------------------------------------------------
# The pass
# -----------------------------------------------------------------------------


def _cte_prefixes(statement: exp.Expr) -> t.Iterator[str]:
    """`_alias0`, `_alias1`, ...: prefixes for the step chains of one statement,
    skipping any the statement's own CTE names already use. Numbering starts
    over for each statement, so the same query always compiles to the same SQL.
    """
    taken = {cte.alias_or_name for cte in statement.find_all(exp.CTE)}
    for number in itertools.count():
        prefix = f"_alias{number}"
        if not any(name.startswith(f"{prefix}_") for name in taken):
            yield prefix


def _inline_order_keys(select: exp.Select) -> None:
    """On DuckDB, which reads aliases itself: all but a name inside an ORDER
    BY expression, which is the table's column there when it has one of that
    name (`select 100 - val as val order by -abs(val)`). The step sorts the
    rows of the select, so such a key is given the expression."""
    order = select.args.get("order")
    aliases = {node.alias for node in select.expressions if isinstance(node, exp.Alias)}
    if order is None or not any(
        not column.table and not nested and column.name in aliases
        for ordered in order.expressions
        if not isinstance(ordered.this, exp.Column)
        for column, nested in _columns(ordered)
    ):
        return
    # The definitions with the aliases in them replaced, the SELECT as it is.
    definitions = _inline_projections(select.copy())
    for ordered in order.expressions:
        if not isinstance(ordered.this, exp.Column):
            _inline(ordered, definitions, strict=False)


def _is_duckdb_dialect(dialect: str | None) -> bool:
    return bool(dialect) and str(dialect).lower() == "duckdb"


def _rewrite_select(
    select: exp.Select, native: bool, prefixes: t.Iterator[str], as_ctes: bool
) -> exp.Select:
    aggregating = _is_aggregating(select)
    analysis = _analyze(select, aggregating)
    if native and not analysis.shadowed:
        _inline_order_keys(select)
        return select
    if analysis.reuses and not aggregating:
        try:
            return _chain(select, analysis.projections, next(prefixes), as_ctes)
        except _CannotChain:
            pass
    definitions = _inline_projections(select)
    _inline_clauses(select, definitions)
    return select


def apply_alias_reuse(
    statement: exp.Expr,
    dialect: str | None = None,
) -> exp.Expr:
    """Make references to earlier aliases valid for the target dialect.

    Every SELECT of the statement is handled, innermost first. A chain is
    written as CTEs for the statement itself and for a CTE body, and as
    nested derived tables elsewhere (a set-operation branch or a subquery
    cannot always start with WITH).
    """
    native = _is_duckdb_dialect(dialect)
    prefixes = _cte_prefixes(statement)
    result = statement
    for select in list(_selects_innermost_first(statement)):
        as_ctes = select is statement or isinstance(select.parent, exp.CTE)
        rewritten = _rewrite_select(select, native, prefixes, as_ctes)
        if rewritten is select:
            continue
        if select is statement:
            result = rewritten
        else:
            select.replace(rewritten)
    return result


def _selects_innermost_first(node: exp.Expr) -> t.Iterator[exp.Select]:
    """Every SELECT under `node` in source order, a nested one before its parent."""
    for child in node.iter_expressions():
        yield from _selects_innermost_first(child)
    if isinstance(node, exp.Select):
        yield node
