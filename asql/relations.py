"""What a SELECT reads and returns, and when two names are one.

The one place the passes ask. It is a thin layer over sqlglot: scopes
(`sqlglot.optimizer.scope`) say which stage a table name reads, the
target's `Dialect.normalize_identifier` says whether `Big` and `big` are one
name, and `sqlglot.helper.find_new_name` makes a name nothing else has.

    relations = Relations(ast, ctx.target, ctx.schema)   # once per pass run
    relations.outputs(select)        # the identifiers it returns, or None
    relations.expand_stars(select)   # `* EXCLUDE (a)` as the columns it means

`None` always means "not known from the statement and the schema", never
"no columns".
"""

from __future__ import annotations

import itertools
import typing as t
from functools import lru_cache

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, NormalizationStrategy
from sqlglot.errors import OptimizeError
from sqlglot.helper import find_new_name
from sqlglot.optimizer.scope import Scope, build_scope

if t.TYPE_CHECKING:
    from asql.schema import Schema

STAR_MODIFIERS = ("except_", "rename", "replace")


@lru_cache(maxsize=64)
def _dialect(target: str) -> Dialect | None:
    try:
        return Dialect.get_or_raise(target)
    except ValueError:
        return None  # a target sqlglot does not know: its names are not ours to fold


def name_key(name: exp.Expr | str, target: str | None = None) -> str:
    """`name` (an identifier, or a column, table or alias for its own name)
    as `target` reads it: two names are one there when their keys are equal.

    Without a target (the parse stage) two unquoted names that differ only
    in case are one, as on every target, and a quoted name is itself alone:
    whether `"a"` is `a` is the target's to say."""
    identifier: t.Any = name
    if isinstance(name, exp.Alias):
        identifier = name.args.get("alias")
    elif isinstance(name, exp.Expr) and not isinstance(name, exp.Identifier):
        identifier = name.this
    if not isinstance(identifier, exp.Identifier):
        text = identifier.name if isinstance(identifier, exp.Expr) else str(identifier)
        identifier = exp.Identifier(this=text, quoted=False)
    dialect = _dialect(target) if target else None
    if dialect is None:
        text = identifier.this
        return f'"{text}"' if identifier.quoted else text.lower()
    same = exp.Identifier(this=identifier.this, quoted=identifier.quoted)
    return str(dialect.normalize_identifier(same).this)


def same_name(a: exp.Expr | str, b: exp.Expr | str, target: str | None = None) -> bool:
    return name_key(a, target) == name_key(b, target)


def fresh_name(tree: exp.Expr, base: str, schema: Schema | None = None) -> str:
    """A name for the compiler's own use in `tree`'s statement: `base`, or
    `base_2`, ... It is no name written anywhere in the statement (a table,
    a column, an alias), nor, with a schema, a column of a table it reads."""
    root = tree.root()
    taken = {identifier.name.lower() for identifier in root.find_all(exp.Identifier)}
    if schema is not None:
        for table in root.find_all(exp.Table):
            known = schema.table_of(table)
            taken.update(known.columns if known is not None else ())
    return find_new_name(taken, base)


def sources(select: exp.Expr) -> list[exp.Expr]:
    """What `select`'s FROM and joins read, in order."""
    from_ = select.args.get("from_")
    found = [from_.this] if from_ is not None else []
    return found + [join.this for join in select.args.get("joins") or []]


def innermost_first(tree: exp.Expr, kind: type[exp.Expr]) -> t.Iterator[t.Any]:
    """Every `kind` node of `tree` in source order, a nested one before the
    node that holds it: what a pass that rewrites each one walks."""
    for child in tree.iter_expressions():
        yield from innermost_first(child, kind)
    if isinstance(tree, kind):
        yield tree


def star_of(projection: exp.Expr) -> exp.Star | None:
    """The `*` of a projection written `*` or `t.*`."""
    if isinstance(projection, exp.Star):
        return projection
    if isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
        return projection.this
    return None


def read_by(source: exp.Expr) -> exp.Identifier | None:
    """The name a source is read by: its alias, else a table's own name."""
    alias = source.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else alias
    if not isinstance(name, exp.Identifier) and isinstance(source, exp.Table):
        name = source.this
    return name if isinstance(name, exp.Identifier) else None


def schema_identifier(spelling: str, target: str | None) -> exp.Identifier:
    """The identifier of a column the schema spells `spelling` and the
    query does not name: as spelled and quoted, so that a reserved word,
    capitals and a space all name the column the database has. On a target
    that reads unquoted names in upper case a lower-case spelling is taken
    as what an unquoted name reads there (`id` is `"ID"`)."""
    dialect = _dialect(target) if target else None
    if dialect is None:
        return exp.to_identifier(spelling)
    upper = dialect.NORMALIZATION_STRATEGY is NormalizationStrategy.UPPERCASE
    if upper and spelling.islower() and spelling.isidentifier():
        return exp.to_identifier(spelling.upper(), quoted=True)
    return exp.to_identifier(spelling, quoted=True)


class Relations:
    """The relations of one statement, for one target and schema."""

    def __init__(
        self, tree: exp.Expr, target: str | None = None, schema: t.Any = None
    ) -> None:
        self.tree = tree
        self.target = target or None
        self.schema: Schema | None = schema if hasattr(schema, "table_of") else None
        self._scopes: dict[int, Scope] | None = None
        self._open: set[int] = set()

    def key(self, name: exp.Expr | str) -> str:
        return name_key(name, self.target)

    def scope(self, query: exp.Expr) -> Scope | None:
        """sqlglot's scope of `query`; the statement's are built once."""
        if self._scopes is None:
            try:
                root = build_scope(self.tree.root())
            except OptimizeError:
                root = None
            self._scopes = (
                {id(each.expression): each for each in root.traverse()} if root else {}
            )
        return self._scopes.get(id(query))

    def source(self, select: exp.Expr, name: exp.Expr | str) -> exp.Expr | None:
        """The source of `select` read by `name`."""
        key = self.key(name)
        return next(
            (
                each
                for each in sources(select)
                if (by := read_by(each)) is not None and self.key(by) == key
            ),
            None,
        )

    def stage(self, table: exp.Expr) -> exp.CTE | None:
        """The CTE `table` reads, as the target folds its name."""
        if not isinstance(table, exp.Table) or table.db:
            return None
        query = table.find_ancestor(exp.Query)
        scope = self.scope(query) if query is not None else None
        if scope is None:
            return None
        found = scope.sources.get(table.alias_or_name)
        if not isinstance(found, Scope):
            # sqlglot matches a stage's name as spelled: `Big` and `big`.
            key = self.key(table)
            found = next(
                (
                    each
                    for each in reversed(list(scope.cte_sources.values()))
                    if isinstance(each.expression.parent, exp.CTE)
                    and self.key(each.expression.parent.args["alias"]) == key
                ),
                None,
            )
        cte = found.expression.parent if isinstance(found, Scope) else None
        return cte if isinstance(cte, exp.CTE) else None

    def columns(
        self, source: exp.Expr, as_written: bool = True
    ) -> list[exp.Identifier] | None:
        """The columns of a source of a FROM or a join: a subquery's or a
        stage's outputs, a table's as the schema has them; under the
        column names of its alias (`t AS e (a, b)`) where it has them."""
        names: list[exp.Identifier] | None = None
        renamed = list(source.args["alias"].columns) if source.args.get("alias") else []
        if isinstance(source, exp.Subquery):
            names = self.outputs(source.this)
        elif isinstance(source, exp.Table) and not source.args.get("pivots"):
            stage = self.stage(source)
            known = self.schema.table_of(source) if self.schema is not None else None
            if stage is not None:
                names = self.outputs(stage.this)
                renamed = renamed or list(stage.args["alias"].columns)
            elif known is not None:
                written = self._written(source) if as_written else {}
                names = [
                    written.get(column.name)
                    or schema_identifier(column.spelling, self.target)
                    for column in known.columns.values()
                ]
        if names is None or not renamed:
            return names
        return [
            new or old
            for old, new in itertools.zip_longest(names, renamed)
            if old is not None
        ]

    def resolve(self, column: exp.Column) -> exp.Expr | None:
        """The source `column` is a column of: the one its qualifier names,
        in its own SELECT or (a correlated reference) the nearest around
        it; unqualified, its SELECT's only source, or the only one that
        has the name where every source's columns are known. None when
        that is not known."""
        select = column.find_ancestor(exp.Select)
        table = column.args.get("table")
        if select is None or column.args.get("db"):
            return None
        if table is None:
            found = sources(select)
            if len(found) > 1:
                # As the schema matches names: without case.
                name, having = column.name.lower(), []
                for source in found:
                    names = self.columns(source, as_written=False)
                    if names is None:
                        return None
                    having += [source] * (name in {each.name.lower() for each in names})
                found = having
            return found[0] if len(found) == 1 else None
        scope: exp.Select | None = select
        while scope is not None:
            owner = self.source(scope, table)
            if owner is not None:
                return owner
            scope = scope.parent.find_ancestor(exp.Select) if scope.parent else None
        return None

    def _written(self, source: exp.Expr) -> dict[str, exp.Identifier]:
        """The identifier the query itself names each column of the table
        `source` with, by the schema's (lower-case) name. A list of its
        columns names them the same way, so that one statement never has
        one column under two spellings."""
        select = source.find_ancestor(exp.Select)
        written: dict[str, exp.Identifier] = {}
        for column in select.find_all(exp.Column) if select is not None else ():
            if (
                isinstance(column.this, exp.Identifier)
                and self.resolve(column) is source
            ):
                written.setdefault(column.name.lower(), column.this)
        return written

    def star_sources(
        self, select: exp.Select, table: exp.Expr | None
    ) -> list[exp.Expr] | None:
        """The sources whose columns `table.*`, or `*` (`table` None),
        returns; None where that is not every column of each."""
        if table is not None:
            found = self.source(select, table)
            return None if found is None else [found]
        for join in select.args.get("joins") or []:
            if (
                join.args.get("using")
                or join.kind in ("SEMI", "ANTI")
                or (join.method or "").upper() == "NATURAL"
            ):
                return None  # a USING column is returned once, a semi join's none
        return sources(select) or None

    def star_columns(
        self, select: exp.Select, projection: exp.Expr
    ) -> list[exp.Expr] | None:
        """What the star `projection` of `select` returns, as projections:
        each column qualified as the star was, less its `EXCLUDE`, with its
        `REPLACE` and `RENAME` applied."""
        star = t.cast(exp.Star, star_of(projection))
        table = projection.args.get("table")
        found = self.star_sources(select, table)
        gone = {self.key(each) for each in star.args.get("except_") or []}
        replaced = {self.key(each): each for each in star.args.get("replace") or []}
        renamed = {
            self.key(each.this): each.args["alias"]
            for each in star.args.get("rename") or []
        }
        listed: list[exp.Expr] = []
        for source in found or []:
            names = self.columns(source)
            by = read_by(source) if table or len(found or []) > 1 else None
            if not names or len({self.key(name) for name in names}) < len(names):
                return None  # not known, or two of one name: not readable by name
            for name in names:
                key = self.key(name)
                if key in gone:
                    continue
                column: exp.Expr = exp.Column(
                    this=name.copy(), table=by.copy() if by is not None else None
                )
                column = replaced[key].copy() if key in replaced else column
                if key in renamed:
                    column = exp.alias_(column.unalias(), renamed[key].copy())
                listed.append(column)
        return listed if found else None

    def outputs(self, query: exp.Expr) -> list[exp.Identifier] | None:
        """The identifiers of the columns `query` returns, in order, as it
        wrote them; None when a projection has no name or a `*` reads a
        relation whose columns are not known."""
        if not isinstance(query, exp.Select) or id(query) in self._open:
            return None  # (a recursive stage reading itself is not known)
        self._open.add(id(query))
        try:
            return self._outputs(query)
        finally:
            self._open.discard(id(query))

    def _outputs(self, query: exp.Select) -> list[exp.Identifier] | None:
        names: list[exp.Identifier] = []
        for projection in query.expressions:
            listed = (
                self.star_columns(query, projection)
                if star_of(projection) is not None
                else [projection]
            )
            if listed is None:
                return None
            for each in listed:
                name = each.args.get("alias") if isinstance(each, exp.Alias) else None
                if name is None and isinstance(each, exp.Column):
                    name = each.this
                if isinstance(name, str):  # an alias a pass set as text
                    name = exp.to_identifier(name)
                if not isinstance(name, exp.Identifier) or not name.name:
                    return None
                names.append(name)
        return names

    def expand_stars(self, select: exp.Select, modified_only: bool = True) -> bool:
        """Write each `*` of `select` (only those with an `EXCLUDE`,
        `REPLACE` or `RENAME`, unless told otherwise) as the columns it
        returns. All or nothing: False, and `select` as it was, when one is
        not known."""
        expressions: list[exp.Expr] = []
        for projection in select.expressions:
            star = star_of(projection)
            if star is None or (
                modified_only and not any(star.args.get(m) for m in STAR_MODIFIERS)
            ):
                expressions.append(projection)
                continue
            listed = self.star_columns(select, projection)
            if listed is None:
                return False
            expressions.extend(listed)
        select.set("expressions", expressions)
        return True
