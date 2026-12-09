"""Join condition inference and FK shorthand expansion.

Handles two cases:
1. FK shorthand: `ON user_id` → `ON orders.user_id = users.id`
2. Auto-join: No ON clause → infer from schema relationships or convention
"""

from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlglot import exp

from asql.errors import ASQLResolutionError
from asql.inflection import plural_forms, singular_forms, singularize
from asql.stdlib.diagnostics.joins import (
    JOIN_AMBIGUOUS_LEFT,
    JOIN_AMBIGUOUS_RELATIONSHIP,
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
    r"""A table in a select's FROM/JOIN chain.

    `table` is the name the schema knows it by; `alias` is the name the query
    refers to it by (the same when the table is not aliased), and `name`
    that name as the query wrote it: the identifier a condition names the
    table with, so that `users as \`Buyer\`` is `"Buyer"` there too.
    `written` is the source as a join of the query writes it (`users as
    \`Buyer\``), for a message that offers one.
    """

    alias: str
    table: str
    name: exp.Identifier | None = field(default=None, compare=False)
    written: str = field(default="", compare=False)


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _ticked(text: str, identifier: exp.Expr | None = None) -> str:
    """`text`, the name of a table, an alias or a column, as ASQL has to
    write it: in backticks where the query wrote it so, or where it is not
    one word (a key named after `my users` is `my user_id`). Every name a
    join message prints as code goes through here, so that what it offers
    can be written."""
    quoted = isinstance(identifier, exp.Identifier) and identifier.args.get("quoted")
    return f"`{text}`" if quoted or not _WORD.fullmatch(text) else text


def _said(source: _Source) -> str:
    """The name a table is read by, as the query has to write it."""
    return _ticked(source.alias, source.name)


def _source(node: exp.Expr) -> _Source | None:
    given = node.args.get("alias")
    name = given.this if isinstance(given, exp.TableAlias) else given
    if isinstance(node, exp.Table):
        if not node.name:
            return None
        # With its schema: `analytics.users` is not the table `users`.
        written = ".".join(_ticked(part.name, part) for part in node.parts)
        if isinstance(name, exp.Identifier):
            written += f" as {_ticked(name.name, name)}"
        else:
            name = node.this if isinstance(node.this, exp.Identifier) else None
        return _Source(node.alias_or_name, node.name, name, written)
    # A subquery has no schema table: its alias is the only name it has.
    alias = node.alias_or_name
    if not isinstance(name, exp.Identifier):
        name = None
    if not alias:
        return None
    return _Source(alias, alias, name, _ticked(alias, name))


def _subquery_condition(scope: list[_Source], join: exp.Join) -> tuple[str, str]:
    """What a joined subquery lacks besides its condition, and a condition
    for it in the names the query has: the nearest table's and the
    subquery's alias. A side that has no name is given one (`a`, `s`), and
    the example says where."""
    right = _source(join.this)
    named = _said(right) if right else "s"
    if not scope:
        return (
            ", and the subquery in `from` has no alias to name its columns by",
            f"from (...) as a & (...) as {named} on a.<column> = {named}.<column>",
        )
    left = _said(scope[0])
    if right is None:
        return "", f"& (...) as s on {left}.<column> = s.<column>"
    return "", f"on {left}.<column> = {named}.<column>"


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
                lacks, example = _subquery_condition(scope, join)
                raise ASQLResolutionError.from_code(
                    JOIN_SUBQUERY_NEEDS_ON,
                    node=join,
                    why=f"it has no `on`{lacks}",
                    example=example,
                )
            if isinstance(on_cond, exp.Column) and not on_cond.table:
                # `on user_id`: the shorthand of a key, which is found per
                # table of the schema. Left as it is, the column would be
                # the join's whole condition.
                lacks, example = _subquery_condition(scope, join)
                raise ASQLResolutionError.from_code(
                    JOIN_SUBQUERY_NEEDS_ON,
                    node=join,
                    why=(
                        f"`on {_ticked(on_cond.name, on_cond.this)}` names a "
                        "key, and which table has it is known for a table of "
                        f"the schema only{lacks}"
                    ),
                    example=example,
                )
            continue

        if not scope and (on_cond is None or isinstance(on_cond, exp.Column)):
            raise ASQLResolutionError.from_code(
                JOIN_SOURCE_NEEDS_ALIAS, node=join, table=right.written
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
    said = {left.table: _said(left), right.table: _said(right)}
    found = resolve_join_condition(left.table, right.table, schema, hint_column, said)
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
        said = {source.alias: _said(source) for source in (*scope, right)}
        options = " or ".join(
            f"`on {said[condition.left_table]}.{condition.left_column} = "
            f"{said[condition.right_table]}.{condition.right_column}`"
            for condition in found
        )
        raise ASQLResolutionError.from_code(
            JOIN_AMBIGUOUS_LEFT, table=_said(right), options=options
        )
    return found[0] if found else None


def _role(source: _Source) -> str | None:
    """The singular of the name a table was given in the query, when it was
    given one: `users as owners` plays the role `owner`. The table's own
    name in another number (`users as user`) is no name of a role: `user_id`
    is the table's key, and the chain rule asks for that."""
    alias, table = source.alias.lower(), source.table.lower()
    if alias == table or _one_word(alias, table) or _one_word(table, alias):
        return None
    return singularize(alias)


def _one_word(one: str, other: str) -> bool:
    """Whether `one` is a singular or a plural of `other` (`user` of
    `users`, `datum` of `data`, `people` of `person`)."""
    return one in singular_forms(other) or one in plural_forms(other)


def _is_short_form(short: str, table: str) -> bool:
    """Whether an alias only shortens its table's name (`u`, `usr`, `user`
    for `users`; `oi`, `items` for `order_items`): its letters are letters of
    the name, in order, from the first letter of one of the name's words."""
    short, table = short.lower(), table.lower()
    starts = [0, *(at + 1 for at, letter in enumerate(table) if letter == "_")]
    for start in starts:
        rest = iter(table[start:])
        if short and table[start : start + 1] == short[0]:
            if all(letter in rest for letter in short):
                return True
    return False


def _reads_as_a_role(alias: str, table: str) -> bool:
    """Whether an alias says what a table is there for, where no schema can
    say: a word of three letters or more, without digits, that does not
    shorten the table's name. `owner` and `manager` do; `u`, `usr`, `c`,
    `u2` and `t1` only tell two tables apart."""
    return (
        len(alias) >= 3
        and alias.replace("_", "").isalpha()
        and not _is_short_form(alias, table)
    )


def _lists(schema: Schema | None, table: str) -> bool:
    """Whether the schema lists `table`'s columns."""
    known = schema.get_table(table) if schema else None
    return bool(known and known.columns)


def _lacks(schema: Schema | None, table: str, column: str) -> bool:
    """Whether the schema lists `table`'s columns and `column` is not one."""
    known = schema.get_table(table) if schema else None
    return bool(known and known.columns and not known.has_column(column))


def _points_elsewhere(
    schema: Schema | None, source: str, column: str, target: str
) -> bool:
    """Whether the schema relates `source.column` to a table, and never to
    `target`: the column is a key, and not one into `target`."""
    if schema is None:
        return False
    targets = {
        relationship.to_table
        for relationship in schema.relationships
        if relationship.from_table == source.lower()
        and relationship.from_column == column.lower()
    }
    return bool(targets) and target.lower() not in targets


def _role_key(left: _Source, right: _Source, schema: Schema | None) -> str | None:
    """The column of `left` named after the role `right`'s alias gives it,
    `<role>_id`, when the alias is a role.

    With a schema that lists `left`'s columns, it is one when the column
    exists; without, when the alias reads as one. Never when the schema says
    the column is a key into another table.
    """
    role = _role(right)
    if role is None:
        return None
    key = f"{role}_id"
    if _points_elsewhere(schema, left.table, key, right.table):
        return None
    if _lists(schema, left.table):
        return None if _lacks(schema, left.table, key) else key
    return key if _reads_as_a_role(right.alias, right.table) else None


def _table_keys(left: _Source, right: _Source, schema: Schema | None) -> list[str]:
    """The columns of `left` named after `right`'s table, `<table>_id`,
    under each singular the name has (`data`: `data_id`, `datum_id`), the
    usual one first. A schema that lists `left`'s columns says which there
    are; without one it is the usual one. A table joined to itself has
    none: `users.user_id = manager.id` would be read as each row's own id."""
    if _same(left.table, right.table):
        return []
    keys = [f"{singular}_id" for singular in singular_forms(right.table.lower())]
    if not _lists(schema, left.table):
        return keys[:1]
    return [key for key in keys if not _lacks(schema, left.table, key)]


def _table_key(left: _Source, right: _Source, schema: Schema | None) -> str | None:
    """The one column of `left` named after `right`'s table. Two of them
    (`data_id` and `datum_id`) are two ways to join, and neither is taken."""
    keys = _table_keys(left, right, schema)
    if len(keys) > 1:
        raise ASQLResolutionError.from_code(
            JOIN_AMBIGUOUS_RELATIONSHIP,
            from_table=_said(left),
            to_table=_said(right),
            names=", ".join(keys),
        )
    return keys[0] if keys else None


def _guessed(
    scope: list[_Source],
    right: _Source,
    schema: Schema | None,
    key_of: t.Callable[[_Source, _Source, Schema | None], str | None],
) -> JoinCondition | None:
    """The naming convention's condition on `key_of`, for the nearest table
    it gives a key for."""
    if _lacks(schema, right.table, "id"):
        return None
    for left in scope:
        key = key_of(left, right, schema)
        if key:
            return JoinCondition(left.alias, key, right.alias, "id", "convention")
    return None


def _declared_on_role(
    scope: list[_Source], right: _Source, schema: Schema
) -> JoinCondition | None:
    """A relationship the schema has on `<role>_id`, or under the role's
    name, to `right`'s table, from the nearest table that has one. A table
    joined to itself is read here too: the role is the side referred to."""
    role = _role(right)
    if role is None:
        return None
    for left in scope:
        for relationship in schema.find_all_relationships(left.table, right.table):
            if relationship.from_column == f"{role}_id" or relationship.alias == role:
                return JoinCondition(
                    left.alias,
                    relationship.from_column,
                    right.alias,
                    relationship.to_column,
                    relationship.source,
                )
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
    return _hinted_by_role(scope, right, schema, fk_col)


def _hinted_by_role(
    scope: list[_Source], right: _Source, schema: Schema | None, fk_col: str
) -> JoinCondition | None:
    """`on manager_id` where a table has the role `manager`: the column of
    the nearest other table that has it, to that table's `id`."""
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


def _on_clause(condition: JoinCondition, sources: list[_Source]) -> exp.EQ:
    """`condition` as an expression, each table named by the identifier the
    query gave it (`_Source.name`), quoting and all."""

    def column(name: str, table: str) -> exp.Column:
        written = next(
            (source.name for source in sources if source.alias == table), None
        )
        return exp.Column(
            this=exp.to_identifier(name),
            table=written.copy() if written is not None else exp.to_identifier(table),
        )

    return exp.EQ(
        this=column(condition.left_column, condition.left_table),
        expression=column(condition.right_column, condition.right_table),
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
    if (
        any(_same(left.table, right.table) for left in scope)
        and fk_col.lower() == f"{_role(right)}_id"
        and (schema or infer_join_keys)
    ):
        # A table that is in the query already, and the column named after
        # the role it was given: the role's, before any table in the chain
        # is asked whose key it could be (`_auto_infer_join_condition` says
        # why). Not where the schema says the column refers elsewhere.
        condition = _hinted_by_role(
            [
                left
                for left in scope
                if not _points_elsewhere(schema, left.table, fk_col, right.table)
            ],
            right,
            schema,
            fk_col,
        )
    if condition is None and schema:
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
            column=_ticked(fk_col),
            left=_said(left),
            right=_said(right),
        )
    join.set("on", _on_clause(condition, [*scope, right]))


def _auto_infer_join_condition(
    join: exp.Join,
    scope: list[_Source],
    right: _Source,
    schema: Schema | None,
    infer_join_keys: bool,
) -> None:
    """Infer the join condition when no ON clause is provided.

    Without a role alias the rule is one:

    - a relationship of the schema, declared or inferred alike, with the
      previous table in the chain; when it has none, with an earlier table,
      and two earlier tables having one is an error, not a choice
      (`_from_schema`);
    - then, with `infer_join_keys`, the column `<table>_id` of the nearest
      table that has one (`_table_key`).

    A role alias (`& users as buyer`) adds its own column on top of that:

    - a relationship of the schema on `buyer_id`, or under the role's name,
      is the condition, before the rule above is asked;
    - with `infer_join_keys`, the column `buyer_id` is a guess: it never
      replaces a relationship the schema declares, and comes before one the
      schema only inferred, or an ambiguity.

    A table that is in the query already (`& users & users as manager`) is
    asked for the role's column only: a relationship to the table, or a
    `<table>_id` column, of whichever table in the chain, is what its first
    copy joined on, and a second join on it would return the first again.

    Anything else is an error: a join with no condition would silently
    become a cross join.
    """
    copy_of = next((left for left in scope if _same(left.table, right.table)), None)
    condition = _declared_on_role(scope, right, schema) if schema else None
    if copy_of is not None:
        if condition is None and infer_join_keys:
            condition = _guessed(scope, right, schema, _role_key)
        if condition is None:
            raise _no_relationship(join, copy_of, right, schema, infer_join_keys)
        join.set("on", _on_clause(condition, [*scope, right]))
        return
    related: JoinCondition | None = None
    ambiguous: ASQLResolutionError | None = None
    if condition is None and schema:
        try:
            related = _from_schema(scope, right, schema, None, _RELATIONSHIPS)
        except ASQLResolutionError as error:
            ambiguous = error
        if related is not None and related.source == "explicit":
            condition = related
    if condition is None and infer_join_keys:
        condition = _guessed(scope, right, schema, _role_key)
    if condition is None and ambiguous:
        raise ambiguous
    if condition is None:
        condition = related
    if condition is None and infer_join_keys:
        condition = _guessed(scope, right, schema, _table_key)

    if condition is None:
        raise _no_relationship(join, scope[0], right, schema, infer_join_keys)
    join.set("on", _on_clause(condition, [*scope, right]))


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
    example = f"{_said(left)}.<column> = {_said(right)}.<column>"
    setting = ""
    role = _role(right)
    keys = [
        key
        for key in (_role_key(left, right, schema), *_table_keys(left, right, schema))
        if key
    ]
    if _lacks(schema, right.table, "id"):
        reason = (
            f"the naming convention joins on `{_said(right)}.id`, and "
            f"'{right.table}' has no `id` column"
        )
    elif keys:
        example = f"{_said(left)}.{_ticked(keys[0])} = {_said(right)}.id"
        # The key the convention would give is the role's or the table's.
        convention = (
            f"`{_ticked(keys[0])}`, after the role '{_said(right)}'"
            if role and keys[0] == f"{role}_id"
            else "the `<table>_id` naming convention"
        )
        reason = f"the naming convention would give `{example}`"
        if not infer_join_keys:
            reason += ", and `infer_join_keys` is off"
            setting = (
                f" To guess the key from the name instead ({convention}), "
                "enable `infer_join_keys` (`SET infer_join_keys = true`)."
            )
    elif _same(left.table, right.table):
        example = f"{_said(left)}.<column> = {_said(right)}.id"
        reason = (
            f"'{left.table}' is joined to itself, and nothing says which "
            "column refers to the other row"
        )
    else:
        example = f"{_said(left)}.<column> = {_said(right)}.id"
        tried = [f"{role}_id"] if role else []
        tried += [f"{each}_id" for each in singular_forms(right.table.lower())]
        tried = list(dict.fromkeys(tried))
        elsewhere = [
            key
            for key in tried
            if _points_elsewhere(schema, left.table, key, right.table)
        ]
        if elsewhere:
            reason = (
                f"the schema says `{left.table}.{elsewhere[0]}` refers to "
                f"another table than '{right.table}'"
            )
        else:
            names = " or ".join(f"`{key}`" for key in tried)
            reason = (
                "the naming convention joins on a foreign key named after the "
                f"joined table, and '{left.table}' has no {names} column"
            )
    return ASQLResolutionError.from_code(
        JOIN_NO_RELATIONSHIP,
        node=join,
        left=_said(left),
        right=right.written,
        reason=reason,
        example=example,
        setting=setting,
    )
