"""Join condition inference and FK shorthand expansion.

Handles two cases:
1. FK shorthand: `ON user_id` → `ON orders.user_id = users.id`
2. Auto-join: No ON clause → infer from schema relationships or convention
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from asql.errors import ASQLResolutionError
from asql.stdlib.rewrites.join_inference import (
    JoinCondition,
    resolve_join_condition,
)

if TYPE_CHECKING:
    from asql.config import CompileSettings
    from asql.schema import Schema


def transform_fk_shorthand(
    stmt: exp.Expr, settings: CompileSettings | None = None
) -> exp.Expr:
    """Expand FK shorthand and auto-infer missing join conditions.

    FK shorthand: `ON user_id` → `ON orders.user_id = users.id`
    Auto-join: No ON clause → infer from schema or convention (if infer_join_keys=True),
    else raise ASQLResolutionError
    """
    # NOTE: Join inference depends on relationship/PK information. Today we take this from ASQL's schema
    # object (`asql.schema.Schema`) because SQLGlot's Schema is table/column/type-focused and does not
    # currently expose FK relationships as a first-class API.
    schema = settings.schema if settings else None
    infer_join_keys = settings.infer_join_keys if settings else False

    # Each select (CTE, subquery, union branch) resolves only its own joins
    # against its own FROM.
    for select in stmt.find_all(exp.Select):
        _resolve_select_joins(select, schema, infer_join_keys)
    return stmt


@dataclass(frozen=True)
class _Source:
    """A table in a select's FROM/JOIN chain.

    `table` is the name the schema knows it by; `alias` is the name the query
    refers to it by (the same when the table is not aliased).
    """

    alias: str
    table: str


def _source(node: exp.Expr) -> _Source | None:
    if isinstance(node, exp.Table):
        return _Source(alias=node.alias_or_name, table=node.name) if node.name else None
    # A subquery has no schema table: its alias is the only name it has.
    alias = node.alias_or_name
    return _Source(alias=alias, table=alias) if alias else None


def _resolve_select_joins(
    select: exp.Select, schema: Schema | None, infer_join_keys: bool
) -> None:
    from_clause = select.args.get("from_")
    if not from_clause or not isinstance(from_clause.this, (exp.Table, exp.Subquery)):
        return

    # An unaliased subquery has no name to qualify a condition with.
    first = _source(from_clause.this)
    # Every table a join can attach to, nearest (most recently joined) first.
    scope: list[_Source] = [first] if first else []

    # A nested FROM-first query attaches its joins to the FROM table itself.
    joins = [
        *(from_clause.this.args.get("joins") or []),
        *(select.args.get("joins") or []),
    ]
    for join in joins:
        right = _source(join.this) if isinstance(join.this, exp.Table) else None
        on_cond = join.args.get("on")
        # CROSS joins need no ON condition. Only ASQL joins carry a kind, so a
        # plain SQL `JOIN`/comma join is passed through unless it uses the
        # `on <column>` shorthand (a bare column is not a join condition in
        # any dialect's SQL).
        if (join.kind and "CROSS" in join.kind.upper()) or (
            not join.kind and not isinstance(on_cond, exp.Column)
        ):
            if right:
                scope.insert(0, right)
            continue

        if not right:
            if join.kind and on_cond is None and not join.args.get("using"):
                raise ASQLResolutionError(
                    "Cannot infer the join condition for a subquery: write it, "
                    "e.g. `& (from users ...) as u on u.id = orders.user_id`."
                )
            continue

        if not scope and (on_cond is None or isinstance(on_cond, exp.Column)):
            raise ASQLResolutionError(
                f"Cannot infer the join condition for '{right.alias}': the FROM "
                "subquery has no alias. Alias it, e.g. "
                f"`from (from orders ...) as o & {right.alias} on ...`, or write "
                "the full condition."
            )

        if isinstance(on_cond, exp.Column):
            # Case 1: FK shorthand - single column like `ON user_id`
            _expand_fk_shorthand(
                join, on_cond.name, scope, right, schema, infer_join_keys
            )

        elif on_cond is None:
            # Case 2: No ON clause - try to auto-infer
            _auto_infer_join_condition(join, scope, right, schema, infer_join_keys)

        scope.insert(0, right)


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _resolve(
    left: _Source,
    right: _Source,
    schema: Schema | None,
    hint_column: str | None,
) -> JoinCondition | None:
    """`resolve_join_condition` by table name, answered in the query's aliases.

    None too when the schema lists the columns of a table and the column the
    condition needs is not among them.
    """
    if _same(left.table, right.table):
        # A self join: the schema cannot say which of the two aliases holds
        # the key and which the reference.
        return None
    found = resolve_join_condition(left.table, right.table, schema, hint_column)
    if found is None:
        return None
    if schema:
        for table, column in (
            (found.left_table, found.left_column),
            (found.right_table, found.right_column),
        ):
            known = schema.get_table(table)
            if known and known.columns and not known.has_column(column):
                return None

    def alias(table: str) -> str:
        return left.alias if _same(table, left.table) else right.alias

    return JoinCondition(
        left_table=alias(found.left_table),
        left_column=found.left_column,
        right_table=alias(found.right_table),
        right_column=found.right_column,
        source=found.source,
    )


_RELATIONSHIPS = ("explicit", "inferred")


def _from_schema(
    scope: list[_Source],
    right: _Source,
    schema: Schema,
    hint_column: str | None,
    sources: tuple[str, ...],
) -> JoinCondition | None:
    """The condition the schema gives for joining `right` to a table in scope.

    The previous table in the chain is tried first (`from a & b & c` reads as
    a chain); when the schema has nothing for it, the earlier tables are
    tried, and two of them qualifying is an error rather than a guess.
    """
    found: list[JoinCondition] = []
    for position, left in enumerate(scope):
        condition = _resolve(left, right, schema, hint_column)
        if condition is None or condition.source not in sources:
            continue
        if position == 0:
            return condition
        found.append(condition)
    if len(found) > 1:
        options = " or ".join(f"`on {condition.as_sql()}`" for condition in found)
        raise ASQLResolutionError(
            f"Cannot tell which table '{right.alias}' joins to: write the "
            f"condition, {options}."
        )
    return found[0] if found else None


def _from_convention(
    scope: list[_Source],
    right: _Source,
    schema: Schema | None,
    hint_column: str | None,
) -> JoinCondition | None:
    """The `{table}_id` guess, for the nearest table the schema does not rule out."""
    for left in scope:
        condition = _resolve(left, right, schema, hint_column)
        if condition:
            return condition
    return None


def _on_clause(condition: JoinCondition) -> exp.EQ:
    return exp.EQ(
        this=exp.column(condition.left_column, condition.left_table),
        expression=exp.column(condition.right_column, condition.right_table),
    )


def _expand_fk_shorthand(
    join: exp.Join,
    fk_col: str,
    scope: list[_Source],
    right: _Source,
    schema: Schema | None,
    infer_join_keys: bool,
) -> None:
    """Expand FK shorthand: `ON user_id` → `ON orders.user_id = users.id`.

    The left side is whichever table already in the chain the schema says the
    key belongs to, the previous one first. Without a schema the column is
    only resolved by naming convention, which is opt-in via `infer_join_keys`
    and reads the join as a chain (the previous table is the left side).
    """
    condition = None
    if schema:
        condition = _from_schema(
            scope, right, schema, fk_col, (*_RELATIONSHIPS, "column_detection")
        )
    if condition is None and (schema or infer_join_keys):
        condition = _from_convention(scope, right, schema, fk_col)
    if condition is None:
        left = scope[0]
        raise ASQLResolutionError(
            f"Cannot expand `on {fk_col}` to join '{left.alias}' to "
            f"'{right.alias}': "
            "no schema relationship or column metadata identifies the key, and "
            "the column name does not match exactly one of the two tables. "
            "Write the full condition, e.g. "
            f"`on {left.alias}.{fk_col} = {right.alias}.id`, "
            "provide a schema, or enable `infer_join_keys` "
            "(`SET infer_join_keys = true`) to use the `{table}_id` naming convention."
        )
    join.set("on", _on_clause(condition))


def _auto_infer_join_condition(
    join: exp.Join,
    scope: list[_Source],
    right: _Source,
    schema: Schema | None,
    infer_join_keys: bool,
) -> None:
    """Infer the join condition when no ON clause is provided.

    Resolution order: schema relationship (explicit, then inferred) with a
    table already in the chain, then the `{table}_id` naming convention if
    `infer_join_keys` is on. Anything else is an error: a join with no
    condition would silently become a cross join.
    """
    condition = None
    if schema:
        condition = _from_schema(scope, right, schema, None, _RELATIONSHIPS)
    if condition is None and infer_join_keys:
        condition = _from_convention(scope, right, schema, None)

    if condition is None:
        left = scope[0]
        guess = resolve_join_condition(left.table, right.table, schema=None)
        assert guess is not None  # convention always yields a candidate
        example = (
            f"{left.alias}.{guess.left_column} = {right.alias}.{guess.right_column}"
        )
        raise ASQLResolutionError(
            f"Cannot infer how to join '{left.alias}' to '{right.alias}': no `on` "
            "clause, and no relationship between the tables in the schema. "
            f"Add one, e.g. `join {right.alias} on {example}`, "
            "or define the relationship in your schema. To guess keys from the "
            f"`{{table}}_id` naming convention instead, enable `infer_join_keys` "
            f"(`SET infer_join_keys = true`). For a cartesian product use `* {right.alias}`."
        )
    join.set("on", _on_clause(condition))
