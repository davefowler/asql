"""Identifiers that spell a function call: `days_since_created_at`, `sum_amount`.

Which functions have such a spelling comes from the registry: `spoken`
functions (`days_since`) expand anywhere a column may appear; `natural`
functions (`sum`) expand in projections and keep the identifier as the alias;
an aggregate only in a grouped SELECT, where the projection is no key.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp

from asql.core.hooks import has_aggregates
from asql.core.settings import CompileSettings, standard
from asql.errors import ASQLCompilationError
from asql.schema import Schema
from asql.stdlib.diagnostics.grouping import SHORTHAND_OUTSIDE_GROUP
from asql.stdlib.rewrites.auto_alias import auto_alias_names

if t.TYPE_CHECKING:
    from asql.core import Registry

_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


class _Scope:
    """What the schema says about the columns each SELECT can read.

    A shorthand is decided per SELECT, against that SELECT's own FROM and
    joins: schema tables by their columns, CTEs and subqueries by what they
    project. One source whose columns cannot be listed makes the SELECT
    unknown, and an unknown SELECT expands nothing: the identifier may be a
    column the schema does not describe.
    """

    def __init__(self, schema: Schema) -> None:
        self.schema = schema
        self._sources: dict[int, list[frozenset[str]] | None] = {}

    def expands(self, select: exp.Select | None, name: str, base: str) -> bool:
        """Whether `name` is a shorthand over the column `base` in `select`:
        no source has a column `name`, and one has `base`."""
        sources = self._select_sources(select) if select is not None else None
        if not sources:
            return False
        name, base = name.lower(), base.lower()
        if any(name in columns for columns in sources):
            return False
        return any(base in columns for columns in sources)

    def _select_sources(self, select: exp.Select) -> list[frozenset[str]] | None:
        """The column names of each source of `select`; None when any is unknown."""
        key = id(select)
        if key not in self._sources:
            self._sources[key] = None  # a recursive CTE reading itself is unknown
            self._sources[key] = self._read_sources(select)
        return self._sources[key]

    def _read_sources(self, select: exp.Select) -> list[frozenset[str]] | None:
        from_ = select.args.get("from_")
        if from_ is None:
            return None
        nodes = [
            from_.this,
            # A nested FROM-first query attaches its joins to the FROM table.
            *(join.this for join in from_.this.args.get("joins") or []),
            *(join.this for join in select.args.get("joins") or []),
        ]
        sources: list[frozenset[str]] = []
        for node in nodes:
            columns = self._source_columns(node, select)
            if columns is None:
                return None
            sources.append(columns)
        return sources

    def _source_columns(
        self, source: exp.Expr, reader: exp.Select
    ) -> frozenset[str] | None:
        if isinstance(source, exp.Subquery):
            return self._output_columns(source.this)
        if not isinstance(source, exp.Table):
            return None
        if not source.db:
            cte = _visible_cte(reader, source.name)
            if cte is not None:
                return self._output_columns(cte.this)
        table = self.schema.get_table(source.name)
        return frozenset(table.columns) if table and table.columns else None

    def _output_columns(self, query: exp.Expr) -> frozenset[str] | None:
        """The names `query` projects; None when one of them cannot be told
        (an unaliased expression is named later, by auto-aliasing)."""
        if not isinstance(query, exp.Select):
            return None
        names: set[str] = set()
        for projection in query.expressions:
            star = projection.this if isinstance(projection, exp.Column) else projection
            if isinstance(star, exp.Star):
                if star.args.get("except_") or star.args.get("replace"):
                    return None
                sources = self._select_sources(query)
                if sources is None or isinstance(projection, exp.Column):
                    # `t.*` would need the one source; keep to what is certain.
                    return None
                names.update(*sources)
            elif isinstance(projection, (exp.Alias, exp.Column)):
                names.add(projection.alias_or_name.lower())
            else:
                return None
        return frozenset(names)


def _visible_cte(select: exp.Select, name: str) -> exp.CTE | None:
    """The CTE called `name` that a table reference in `select` resolves to."""
    scope: exp.Expr | None = select
    while scope is not None:
        with_ = scope.args.get("with_")
        for cte in with_.expressions if with_ else []:
            if cte.alias == name:
                return t.cast(exp.CTE, cte)
        scope = scope.parent
    return None


def apply_since_until_underscore_shorthands(
    stmt: exp.Expr,
    settings: CompileSettings,
    registry: Registry | None = None,
) -> exp.Expr:
    """Expand unit_since_col / unit_until_col shorthands into DateDiff expressions.

    Behavior:
    - If no schema is present: expand unconditionally.
    - If schema is present, per SELECT (see `_Scope`):
        - If the full identifier is a column of one of its sources: do NOT expand.
        - Else if the base column is: expand.
        - Else, or when a source's columns are unknown: do NOT expand.
    """
    scope = _Scope(settings.schema) if settings.schema else None
    # `days_since` → its builder; longest name first so `x_y_z` wins over `x_y`.
    spoken = sorted(
        (
            ("_".join(words).lower(), build)
            for words, build in (registry or standard()).spoken_functions().items()
        ),
        key=lambda item: -len(item[0]),
    )

    def _rewrite(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Column):
            return node

        # Only handle unqualified identifiers: days_since_created_at
        if node.table:
            return node

        name = node.name
        if not name:
            return node

        lowered = name.lower()
        found = next(
            (item for item in spoken if lowered.startswith(f"{item[0]}_")), None
        )
        if found is None:
            return node
        function_name, builder = found
        col_name = name[len(function_name) + 1 :]
        if not _IDENTIFIER_PATTERN.match(col_name):
            return node

        if scope and not scope.expands(node.find_ancestor(exp.Select), name, col_name):
            return node

        col_expr = exp.Column(this=exp.to_identifier(col_name))
        return t.cast(exp.Expr, builder([col_expr]))

    return stmt.transform(_rewrite, copy=False)


def apply_implicit_function_aliases(
    stmt: exp.Expr,
    settings: CompileSettings,
    registry: Registry | None = None,
) -> exp.Expr:
    """Expand `func_col` shorthand projections into `FUNC(col) AS func_col`.

    Behavior:
    - Only rewrites unqualified projection columns in SELECT lists.
    - An aggregate (`sum_amount`) expands only in a SELECT that has a GROUP
      BY, where a column that is no key cannot stand. In a SELECT with no
      group it is the column of that name: `total_amount` and `min_price`
      are what tables call their columns. Where a schema says it is no
      column and its base is one, that is ERR-SHORTHAND-OUTSIDE-GROUP.
    - Otherwise, if no schema is present: expand.
    - If schema is present, per SELECT (see `_Scope`):
        - If the full identifier is a column of one of its sources: do NOT expand.
        - Else if the base column is: expand.
        - Else, or when a source's columns are unknown: do NOT expand.
    """
    scope = _Scope(settings.schema) if settings.schema else None
    stages = _Scope(Schema())

    natural = (registry or standard()).natural_functions()
    prefixes: list[str] = sorted(natural, key=len, reverse=True)

    def _expand_column(
        expr: exp.Expr, select: exp.Select, alias: str | None = None
    ) -> exp.Expr:
        if not isinstance(expr, exp.Column):
            return expr

        if expr.table:
            return expr

        name = expr.name
        if not name or "_" not in name:
            return expr

        parts = name.split("_")
        if len(parts) < 2:
            return expr

        # Normalize parts for case-insensitive prefix matching
        parts_lower = [p.lower() for p in parts]

        for prefix in prefixes:
            prefix_parts = prefix.lower().split("_")
            if parts_lower[: len(prefix_parts)] != prefix_parts:
                continue

            col_name = "_".join(parts[len(prefix_parts) :])
            if not col_name or not _IDENTIFIER_PATTERN.match(col_name):
                continue

            if scope and not scope.expands(select, name, col_name):
                continue

            builder = natural.get(prefix)
            if not builder:
                continue

            col_expr = exp.Column(this=exp.to_identifier(col_name))
            built = builder([col_expr])
            if has_aggregates(built):
                # A name in quotes is a name, and so is a key of the group.
                if expr.this.quoted or _is_group_key(select, expr, alias):
                    return expr
                group = select.args.get("group")
                # `group by all`: every projection that is no aggregate is a
                # key, so the name is one unless a schema says it is no column.
                if group is not None and group.args.get("all") and scope is None:
                    return expr
                if group is None:
                    # A column, unless what the SELECT reads is known not to
                    # have it (schema tables, stages that name their columns)
                    # and no query around it could be where it comes from.
                    if _is_nested(select) or not (scope or stages).expands(
                        select, name, col_name
                    ):
                        return expr
                    call = f"{prefix.lower()}({col_name})"
                    raise ASQLCompilationError.from_code(
                        SHORTHAND_OUTSIDE_GROUP,
                        node=expr,
                        name=name,
                        call=call if alias else f"{call} as {name}",
                    )
            return exp.Alias(this=built, alias=exp.to_identifier(name))

        return expr

    def _rewrite_projection(expr: exp.Expr, select: exp.Select) -> exp.Expr:
        # `sum_amount as rev`: expand the shorthand, keep the user's alias.
        if isinstance(expr, exp.Alias):
            expanded = _expand_column(expr.this, select, alias=expr.alias)
            if isinstance(expanded, exp.Alias):
                expr.set("this", expanded.this)
            return expr
        return _expand_column(expr, select)

    def _rewrite_select(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Select):
            return node

        # `group by country ( # as total_users ) select country, total_users`:
        # total_users is the previous stage's output, not `total(users)`.
        known = _source_output_columns(node, settings)
        node.set(
            "expressions",
            [
                e
                if isinstance(e, exp.Column) and not e.table and e.name in known
                else _rewrite_projection(e, node)
                for e in node.expressions
            ],
        )
        return node

    return stmt.transform(_rewrite_select, copy=False)


def _is_group_key(select: exp.Select, column: exp.Column, alias: str | None) -> bool:
    """Whether the projection `column` (called `alias`, when it has one) is
    a key of `select`'s GROUP BY: a column named anywhere in it (qualified,
    in parentheses, in a `rollup`), under either name, or counted there
    (`group by 1`)."""
    group = select.args.get("group")
    if group is None:
        return False
    names = {column.name.lower(), (alias or column.name).lower()}
    if any(key.name.lower() in names for key in group.find_all(exp.Column)):
        return True
    position = next(
        (
            index
            for index, projection in enumerate(select.expressions, 1)
            if projection is column or projection.this is column
        ),
        None,
    )
    return any(
        isinstance(key, exp.Literal) and key.is_int and int(key.this) == position
        for key in group.expressions
    )


def _is_nested(select: exp.Select) -> bool:
    """Whether a query around `select` may be where a name it reads comes
    from: it is a subquery in an expression of another query (`where
    orders.user_id = users.id`), a lateral source, or a source of such a
    query. Then what it reads itself does not say which names exist."""
    as_source = False
    node: exp.Expr | None = select.parent
    while node is not None:
        if isinstance(node, exp.Lateral):
            return True
        if isinstance(node, (exp.From, exp.Join, exp.CTE)):
            as_source = True
        elif isinstance(node, exp.Select):
            if not as_source:
                return True
            as_source = False
        node = node.parent
    return False


def _source_output_columns(select: exp.Select, settings: CompileSettings) -> set[str]:
    """Names a SELECT is guaranteed to see in the CTE or subquery it reads.

    The source's aliased and plainly named projections count, and its
    unaliased calls under the name auto-aliasing will give them (it runs
    after this pass): `group by region (sum(amount)) select sum_amount`
    reads the column `sum_amount`. A `*` adds nothing, so the set may be
    partial.
    """
    from_ = select.args.get("from_")
    source = _source_select(select, from_.this) if from_ is not None else None
    if source is None:
        return set()
    names = {
        projection.alias_or_name
        for projection in source.expressions
        if isinstance(projection, exp.Alias)
        or (
            isinstance(projection, exp.Column)
            and not isinstance(projection.this, exp.Star)
        )
    }
    generated = auto_alias_names(source.expressions, settings)
    return names | {name for name in generated if name}


def _source_select(select: exp.Select, source: exp.Expr) -> exp.Select | None:
    """The SELECT behind a FROM source: a subquery, or a CTE of the statement."""
    if isinstance(source, exp.Subquery):
        return source.this if isinstance(source.this, exp.Select) else None
    if not isinstance(source, exp.Table) or source.db:
        return None
    scope: exp.Expr | None = select
    while scope is not None:
        with_ = scope.args.get("with_")
        for cte in with_.expressions if with_ else []:
            if cte.alias == source.name:
                return cte.this if isinstance(cte.this, exp.Select) else None
        scope = scope.parent
    return None
