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
from asql.inflection import singularize
from asql.stdlib.diagnostics.joins import (
    JOIN_AMBIGUOUS_LEFT,
    JOIN_KEY_NOT_FOUND,
    JOIN_NO_RELATIONSHIP,
    JOIN_SOURCE_NEEDS_ALIAS,
    JOIN_SUBQUERY_NEEDS_ON,
)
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
                raise ASQLResolutionError.from_code(JOIN_SUBQUERY_NEEDS_ON)
            continue

        if not scope and (on_cond is None or isinstance(on_cond, exp.Column)):
            raise ASQLResolutionError.from_code(
                JOIN_SOURCE_NEEDS_ALIAS, node=join, table=right.alias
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
        raise ASQLResolutionError.from_code(
            JOIN_AMBIGUOUS_LEFT, table=right.alias, options=options
        )
    return found[0] if found else None


def _role(source: _Source) -> str | None:
    """The singular of the name a table was given in the query, when it was
    given one: `users as owners` plays the role `owner`."""
    if _same(source.alias, source.table):
        return None
    return singularize(source.alias.lower())


def _is_short_form(short: str, table: str) -> bool:
    """Whether an alias only shortens its table's name (`u`, `usr`, `user`
    for `users`; `oi` for `order_items`): its letters, in order, starting
    with the table's first. Any other alias names a role (`users as owner`)."""
    short, table = short.lower(), table.lower()
    if not short or short[0] != table[0]:
        return False
    rest = iter(table)
    return all(letter in rest for letter in short)


def _lists(schema: Schema | None, table: str) -> bool:
    """Whether the schema lists `table`'s columns."""
    known = schema.get_table(table) if schema else None
    return bool(known and known.columns)


def _lacks(schema: Schema | None, table: str, column: str) -> bool:
    """Whether the schema lists `table`'s columns and `column` is not one."""
    known = schema.get_table(table) if schema else None
    return bool(known and known.columns and not known.has_column(column))


def _guessed_keys(left: _Source, right: _Source, schema: Schema | None) -> list[str]:
    """The columns of `left` the naming convention would join `right` on, the
    likeliest first: `<role>_id` when the alias names a role, `<table>_id`.

    A schema that lists `left`'s columns decides whether the alias names one;
    without that, an alias that only shortens the table's name does not.
    """
    keys = [f"{singularize(right.table.lower())}_id"]
    role = _role(right)
    if role and f"{role}_id" not in keys:
        key = f"{role}_id"
        if _lists(schema, left.table):
            if not _lacks(schema, left.table, key):
                keys.insert(0, key)
        elif not _is_short_form(right.alias, right.table):
            keys.insert(0, key)
    return keys


def _from_convention(
    scope: list[_Source], right: _Source, schema: Schema | None
) -> JoinCondition | None:
    """The `<role>_id` / `<table>_id` guess, for the nearest table the schema
    does not rule out."""
    if _lacks(schema, right.table, "id"):
        return None
    for left in scope:
        if _same(left.table, right.table) and not _role(right):
            continue
        for key in _guessed_keys(left, right, schema):
            if not _lacks(schema, left.table, key):
                return JoinCondition(left.alias, key, right.alias, "id", "convention")
    return None


def _hinted_by_convention(
    scope: list[_Source], right: _Source, schema: Schema | None, fk_col: str
) -> JoinCondition | None:
    """`on owner_id` by naming convention: the column points at the table (or
    at the role an alias gives a table) it is named after."""
    for left in scope:
        condition = _resolve(left, right, schema, fk_col)
        if condition:
            return condition
    prefix = fk_col.lower().removesuffix("_id")
    for left in scope:
        right_is_target = prefix == _role(right)
        left_is_target = prefix == _role(left)
        if right_is_target == left_is_target:
            continue
        target, source = (right, left) if right_is_target else (left, right)
        if _lacks(schema, source.table, fk_col) or _lacks(schema, target.table, "id"):
            continue
        return JoinCondition(source.alias, fk_col, target.alias, "id", "convention")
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
    and reads the join as a chain (the previous table is the left side). The
    convention reads a table's alias as its role: `& users as owner on
    owner_id` points `owner_id` at `owner.id`.
    """
    condition = None
    if schema:
        condition = _from_schema(
            scope, right, schema, fk_col, (*_RELATIONSHIPS, "column_detection")
        )
    if condition is None and (schema or infer_join_keys):
        condition = _hinted_by_convention(scope, right, schema, fk_col)
    if condition is None:
        left = scope[0]
        raise ASQLResolutionError.from_code(
            JOIN_KEY_NOT_FOUND,
            node=join,
            column=fk_col,
            left=left.alias,
            right=right.alias,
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

    Resolution order: a schema relationship on the key the alias names
    (`& users as buyer` → `buyer_id`); with `infer_join_keys`, a column of
    that name; a schema relationship (explicit, then inferred) with a table
    already in the chain; with `infer_join_keys`, the `<table>_id` naming
    convention. Anything else is an error: a join with no condition would
    silently become a cross join.
    """
    condition = None
    role = _role(right)
    if schema and role:
        condition = _from_schema(scope, right, schema, f"{role}_id", _RELATIONSHIPS)
    guess = _from_convention(scope, right, schema) if infer_join_keys else None
    if condition is None and guess and guess.left_column == f"{role}_id":
        condition = guess
    if condition is None and schema:
        condition = _from_schema(scope, right, schema, None, _RELATIONSHIPS)
    if condition is None:
        condition = guess

    if condition is None:
        raise _no_relationship(join, scope[0], right, schema, infer_join_keys)
    join.set("on", _on_clause(condition))


def _no_relationship(
    join: exp.Join,
    left: _Source,
    right: _Source,
    schema: Schema | None,
    infer_join_keys: bool,
) -> ASQLResolutionError:
    """The error for a join nothing gives a condition for: why the naming
    convention did not, with an example that names no column the schema
    rules out."""
    example = f"{left.alias}.<column> = {right.alias}.<column>"
    setting = ""
    keys = _guessed_keys(left, right, schema)
    if _same(left.table, right.table) and not _role(right):
        reason = (
            f"'{left.table}' is joined to itself, and nothing says which "
            "column refers to the other row"
        )
    elif _lacks(schema, right.table, "id"):
        reason = (
            f"the naming convention joins on `{right.alias}.id`, and "
            f"'{right.table}' has no `id` column"
        )
    elif all(_lacks(schema, left.table, key) for key in keys):
        example = f"{left.alias}.<column> = {right.alias}.id"
        role = _role(right)
        tried = dict.fromkeys([*([f"{role}_id"] if role else []), *keys])
        names = " or ".join(f"`{key}`" for key in tried)
        reason = (
            "the naming convention joins on a foreign key named after the "
            f"joined table, and '{left.table}' has no {names} column"
        )
    else:
        key = next(key for key in keys if not _lacks(schema, left.table, key))
        example = f"{left.alias}.{key} = {right.alias}.id"
        reason = f"the naming convention would give `{example}`"
        if not infer_join_keys:
            reason += ", and `infer_join_keys` is off"
            setting = (
                " To guess keys from the `<table>_id` naming convention "
                "instead, enable `infer_join_keys` "
                "(`SET infer_join_keys = true`)."
            )
    return ASQLResolutionError.from_code(
        JOIN_NO_RELATIONSHIP,
        node=join,
        left=left.alias,
        right=right.alias,
        reason=reason,
        example=example,
        setting=setting,
    )
