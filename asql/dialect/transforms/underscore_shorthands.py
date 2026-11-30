"""Identifiers that spell a function call: `days_since_created_at`, `sum_amount`.

Which functions have such a spelling comes from the registry: `spoken`
functions (`days_since`) expand anywhere a column may appear; `natural`
functions (`sum`) expand in projections and keep the identifier as the alias.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp

from asql.config import CompileSettings

if t.TYPE_CHECKING:
    from asql.core import Registry

_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _registry(registry: Registry | None) -> Registry:
    if registry is None:
        from asql.stdlib import REGISTRY

        return REGISTRY
    return registry


def _single_from_table_name(stmt: exp.Expr) -> str | None:
    """Return the single FROM table name if the query is a simple single-table query."""
    query = stmt.find(exp.Query)
    if not isinstance(query, exp.Query):
        return None

    # If there are joins, table ownership becomes ambiguous (skip schema-aware logic).
    if query.find(exp.Join):
        return None

    tables = list(query.find_all(exp.Table))
    if len(tables) != 1:
        return None

    return tables[0].name


def apply_since_until_underscore_shorthands(
    stmt: exp.Expr,
    settings: CompileSettings,
    registry: Registry | None = None,
) -> exp.Expr:
    """Expand unit_since_col / unit_until_col shorthands into DateDiff expressions.

    Behavior:
    - If no schema is present: expand unconditionally (matches historical preparser behavior).
    - If schema is present and query is single-table:
        - If the full identifier exists as a column: do NOT expand.
        - Else if the base column exists: expand.
        - Else: do NOT expand (unknown column).
    - If schema is present but query is multi-table/ambiguous: do NOT expand.
    """
    schema = settings.schema
    from_table = _single_from_table_name(stmt) if schema else None
    # `days_since` → its builder; longest name first so `x_y_z` wins over `x_y`.
    spoken = sorted(
        (
            ("_".join(words).lower(), build)
            for words, build in _registry(registry).spoken_functions().items()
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

        if schema:
            if not from_table:
                # With schema but ambiguous ownership, be conservative.
                return node

            table = schema.get_table(from_table)
            if not table:
                return node

            # If the full identifier exists as a real column, leave it alone.
            if table.has_column(name):
                return node

            # Only expand if the base column exists.
            if not table.has_column(col_name):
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

    This is the compiler/AST equivalent of the legacy preparser transform
    `_transform_implicit_function_aliases`.

    Behavior:
    - Only rewrites unqualified projection columns in SELECT lists.
    - If no schema is present: expand unconditionally (matches historical behavior).
    - If schema is present and query is single-table:
        - If the full identifier exists as a column: do NOT expand.
        - Else if the base column exists: expand.
        - Else: do NOT expand.
    - If schema is present but query is multi-table/ambiguous: do NOT expand.
    """
    schema = settings.schema
    from_table = _single_from_table_name(stmt) if schema else None

    natural = _registry(registry).natural_functions()
    prefixes: list[str] = sorted(natural, key=len, reverse=True)

    def _expand_column(expr: exp.Expr) -> exp.Expr:
        if not isinstance(expr, exp.Column):
            return expr

        if expr.table:
            return expr

        name = expr.name
        if not name or "_" not in name:
            return expr

        if schema:
            if not from_table:
                return expr

            table = schema.get_table(from_table)
            if not table:
                return expr

            if table.has_column(name):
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

            if schema:
                table = schema.get_table(from_table) if from_table else None
                if not table or not table.has_column(col_name):
                    continue

            builder = natural.get(prefix)
            if not builder:
                continue

            col_expr = exp.Column(this=exp.to_identifier(col_name))
            built = builder([col_expr])
            return exp.Alias(this=built, alias=exp.to_identifier(name))

        return expr

    def _rewrite_projection(expr: exp.Expr) -> exp.Expr:
        # `sum_amount as rev`: expand the shorthand, keep the user's alias.
        if isinstance(expr, exp.Alias):
            expanded = _expand_column(expr.this)
            if isinstance(expanded, exp.Alias):
                expr.set("this", expanded.this)
            return expr
        return _expand_column(expr)

    def _rewrite_select(node: exp.Expr) -> exp.Expr:
        if not isinstance(node, exp.Select):
            return node

        # `group by country ( # as total_users ) select country, total_users`:
        # total_users is the previous stage's output, not `total(users)`.
        known = _source_output_columns(node)
        node.set(
            "expressions",
            [
                e
                if isinstance(e, exp.Column) and not e.table and e.name in known
                else _rewrite_projection(e)
                for e in node.expressions
            ],
        )
        return node

    return stmt.transform(_rewrite_select, copy=False)


def _source_output_columns(select: exp.Select) -> set[str]:
    """Names a SELECT reading a CTE of this statement is guaranteed to see.

    Only the CTE's aliased or plainly named projections count; a `*` or an
    unaliased expression makes the set empty (unknown), never partial.
    """
    from_ = select.args.get("from_")
    if from_ is None or not isinstance(from_.this, exp.Table) or from_.this.db:
        return set()
    name = from_.this.name
    scope: exp.Expr | None = select
    while scope is not None:
        with_ = scope.args.get("with_")
        for cte in with_.expressions if with_ else []:
            if cte.alias != name or not isinstance(cte.this, exp.Select):
                continue
            names: set[str] = set()
            for projection in cte.this.expressions:
                plain = isinstance(projection, exp.Column) and not isinstance(
                    projection.this, exp.Star
                )
                if not (isinstance(projection, exp.Alias) or plain):
                    return set()
                names.add(projection.alias_or_name)
            return names
        scope = scope.parent
    return set()
