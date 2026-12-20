"""What a SELECT reads and returns, and when two names are one.

The one place the passes ask. It is a thin layer over sqlglot: scopes
(`sqlglot.optimizer.scope`) say which stage a table name reads, and the
target's `Dialect.normalize_identifier` how it reads a name.

    relations = Relations(ast, ctx.target, ctx.schema)   # once per pass run
    relations.outputs(select)        # the identifiers it returns, or None
    relations.expand_stars(select)   # `* EXCLUDE (a)` as the columns it means

`None` always means "not known from the statement and the schema", never
"no columns".

When two names are one (`name_key`, `same_name`) depends on the target and
on the kind of name:

- `"table"`: a table, a stage (CTE) or an alias of one. The target's own
  rule, as sqlglot has it: PostgreSQL reads an unquoted name in lower case,
  Snowflake and Oracle in upper case, and each a quoted name as written;
  DuckDB, SQLite, SQL Server, Trino, Spark, Databricks, Redshift and
  BigQuery (for a name with no dataset before it) take no name's case into
  account; MySQL and ClickHouse keep the case of every name.
- `"column"`: a column or the alias of a projection. The same rule, but
  for MySQL, which reads a column or an alias without its case whatever
  the table rule of the server (sqlglot calls MySQL case-sensitive for its
  tables' sake).
- no target (the passes that run while the query is parsed, before one
  is chosen): two unquoted names of the statement that differ only in
  case are one, and a quoted name is itself alone.

Which table of a schema a query's table is (`table_in`) follows the
`"table"` rule, so no pass takes the columns of `orders` for `Orders` on a
target that tells them apart. With no target the table is found without
regard to case, quoted or not: before a target is chosen that is the only
reading that is not wrong on one that takes no name's case into account,
DuckDB among them, and where a target keeps the case the passes that run
for it apply its rule.

A name the compiler makes up (`fresh_name`) differs from every name of the
statement without regard to case or kind, so it is new on every target.
"""

from __future__ import annotations

import itertools
import re
import typing as t
from functools import lru_cache

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, NormalizationStrategy
from sqlglot.dialects.mysql import MySQL
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.scope import Scope, build_scope

if t.TYPE_CHECKING:
    from asql.schema import Schema, Table as SchemaTable

STAR_MODIFIERS = ("except_", "rename", "replace")
_Node = t.TypeVar("_Node", bound=exp.Expr)


@lru_cache(maxsize=64)
def _dialect(target: str) -> Dialect | None:
    try:
        return Dialect.get_or_raise(target)
    except ValueError:
        return None  # a target sqlglot does not know: its names are not ours to fold


Kind = t.Literal["table", "column"]


def name_key(
    name: exp.Expr | str, target: str | None = None, kind: Kind = "column"
) -> str:
    """`name` as `target` reads a name of its `kind`: two names are one
    there when their keys are equal (the rule is in the module docstring).

    `name` is an identifier, a string (an unquoted name), or a column,
    table or alias, for the name it has."""
    held: object = name
    if isinstance(name, exp.Alias):
        held = name.args.get("alias")
    elif isinstance(name, exp.Expr) and not isinstance(name, exp.Identifier):
        held = name.this
    if isinstance(held, exp.Identifier):
        identifier = held
    else:
        text = held.name if isinstance(held, exp.Expr) else str(held)
        identifier = exp.Identifier(this=text, quoted=False)
    dialect = _dialect(target) if target else None
    if dialect is None:
        text = identifier.this
        return f'"{text}"' if identifier.quoted else text.lower()
    if kind == "column" and isinstance(dialect, MySQL):
        return str(identifier.this).lower()
    same = exp.Identifier(this=identifier.this, quoted=identifier.quoted)
    # (sqlglot looks at what holds the identifier: BigQuery's tables keep
    # their case and its columns do not.)
    holder = exp.Table(this=same) if kind == "table" else exp.Column(this=same)
    return str(dialect.normalize_identifier(holder.this).this)


def same_name(
    a: exp.Expr | str,
    b: exp.Expr | str,
    target: str | None = None,
    kind: Kind = "column",
) -> bool:
    return name_key(a, target, kind) == name_key(b, target, kind)


def fresh_name(tree: exp.Expr, base: str, schema: Schema | None = None) -> str:
    """A name for the compiler's own use in `tree`'s statement: `base`, or
    `base_2`, ... No name of the statement (a table, a stage, an alias, a
    column) is it in any case, which no target's rule tells apart; nor,
    with a schema, is a table of the schema or a column of one."""
    taken = {each.name.lower() for each in tree.root().find_all(exp.Identifier)}
    if schema is not None:
        for name, table in schema.tables.items():
            taken.update(name.split("."), table.columns)
    return next(
        name
        for name in itertools.chain([base], (f"{base}_{n}" for n in itertools.count(2)))
        if name.lower() not in taken
    )


def table_in(
    schema: Schema, table: exp.Table, target: str | None = None
) -> SchemaTable | None:
    """The table of `schema` that a query's `table` names, as `target`
    reads the names of tables: the one the schema lists under its dotted
    name (`raw.orders`); else, for a dotted name, the one table it lists
    with the last name (`orders`). Two of that name (`orders` and
    `old.orders`) are not told apart, and neither is it.

    A schema spells a name without saying whether the database has it
    quoted: the name is matched as it reads unquoted and as written. With
    no target it is matched without its case, quoted or not (the module
    docstring says why).
    """
    want = [name_key(part, target, "table") for part in table.parts]

    def named(listed: SchemaTable, last: int) -> bool:
        parts = listed.spelling.split(".")[-last:]
        return len(parts) == last and (
            not target
            or all(
                key
                in {
                    name_key(exp.to_identifier(part, quoted=q), target, "table")
                    for q in (False, True)
                }
                for part, key in zip(parts, want[-last:], strict=True)
            )
        )

    whole = schema.tables.get(".".join(part.name.lower() for part in table.parts))
    if whole is not None and named(whole, len(want)):
        return whole
    if len(want) < 2:
        return None
    last = [
        each
        for name, each in schema.tables.items()
        if name.split(".")[-1] == table.name.lower() and named(each, 1)
    ]
    return last[0] if len(last) == 1 else None


def sources(select: exp.Expr) -> list[exp.Expr]:
    """What `select`'s FROM and joins read, in order."""
    from_ = select.args.get("from_")
    found = [from_.this] if from_ is not None else []
    return found + [join.this for join in select.args.get("joins") or []]


def innermost_first(tree: exp.Expr, kind: type[_Node]) -> t.Iterator[_Node]:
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


# On an identifier `schema_identifier` raised: how the schema spells it.
SPELLED = "asql_schema_spelling"


def schema_identifier(spelling: str, target: str | None) -> exp.Identifier:
    """The identifier of a column the schema spells `spelling` and the
    query does not name: as spelled and quoted, so that a reserved word,
    capitals and a space all name the column the database has. On a target
    that reads unquoted names in upper case a lower-case spelling is taken
    as what an unquoted name reads there (`id` is `"ID"`)."""
    if reads_upper(target) and re.fullmatch(r"[a-z_][a-z0-9_]*", spelling):
        raised = exp.to_identifier(spelling.upper(), quoted=True)
        raised.meta[SPELLED] = spelling  # for a message that says so
        return raised
    return exp.to_identifier(spelling, quoted=True)


def reads_upper(target: str | None) -> bool:
    """Whether `target` reads an unquoted name in upper case."""
    dialect = _dialect(target) if target else None
    return (
        dialect is not None
        and dialect.NORMALIZATION_STRATEGY is NormalizationStrategy.UPPERCASE
    )


class Relations:
    """The relations of one statement, for one target and schema."""

    def __init__(
        self,
        tree: exp.Expr,
        target: str | None = None,
        schema: Schema | None = None,
    ) -> None:
        self.tree = tree
        self.target = target or None
        self.schema = schema
        self._scopes: dict[int, Scope] | None = None
        self._open: set[int] = set()
        self._known: dict[int, list[set[str] | None]] = {}
        self._spelled: dict[int, dict[int, dict[str, exp.Identifier]]] = {}

    def key(self, name: exp.Expr | str, kind: Kind = "column") -> str:
        return name_key(name, self.target, kind)

    def table(self, source: exp.Expr) -> SchemaTable | None:
        """The schema's table a source of a FROM or a join reads; None for
        a stage, a subquery, or a table the schema does not list."""
        if (
            self.schema is None
            or not isinstance(source, exp.Table)
            or self.stage(source) is not None
        ):
            return None
        return table_in(self.schema, source, self.target)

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
        key = self.key(name, "table")
        return next(
            (
                each
                for each in sources(select)
                if (by := read_by(each)) is not None and self.key(by, "table") == key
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
            key = self.key(table, "table")
            found = next(
                (
                    each
                    for each in reversed(list(scope.cte_sources.values()))
                    if isinstance(each.expression.parent, exp.CTE)
                    and self.key(each.expression.parent.args["alias"], "table") == key
                ),
                None,
            )
        cte = found.expression.parent if isinstance(found, Scope) else None
        return cte if isinstance(cte, exp.CTE) else None

    def columns(
        self, source: exp.Expr, as_written: bool = True
    ) -> list[exp.Identifier] | None:
        """The columns of a source of a FROM or a join: a subquery's or a
        stage's outputs, a table's as the schema has them. None under an
        alias that names the columns itself (`t AS e (a, b)`, `WITH s (a,
        b) AS`): those are not the names it wrote or the schema has."""
        alias = source.args.get("alias")
        if isinstance(alias, exp.TableAlias) and alias.columns:
            return None
        if isinstance(source, exp.Subquery):
            return self.outputs(source.this)
        if not isinstance(source, exp.Table) or source.args.get("pivots"):
            return None
        stage = self.stage(source)
        if stage is not None:
            return None if stage.args["alias"].columns else self.outputs(stage.this)
        known = self.table(source)
        if known is None:
            return None
        written = self._written(source) if as_written else {}
        return [
            written.get(column.name) or schema_identifier(column.spelling, self.target)
            for column in known.columns.values()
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
                known = self._names(select)
                name = column.name.lower()
                found = (
                    []
                    if None in known
                    else [
                        source
                        for source, names in zip(found, known, strict=True)
                        if names is not None and name in names
                    ]
                )
            return found[0] if len(found) == 1 else None
        scope: exp.Select | None = select
        while scope is not None:
            owner = self.source(scope, table)
            if owner is not None:
                return owner
            scope = scope.parent.find_ancestor(exp.Select) if scope.parent else None
        return None

    def _names(self, select: exp.Select) -> list[set[str] | None]:
        """The column names of each source of `select`, in lower case; found
        once for a SELECT."""
        if id(select) not in self._known:
            listed = [self.columns(each, as_written=False) for each in sources(select)]
            self._known[id(select)] = [
                None if names is None else {name.name.lower() for name in names}
                for names in listed
            ]
        return self._known[id(select)]

    def _written(self, source: exp.Expr) -> dict[str, exp.Identifier]:
        """The identifier the query itself names each column of the table
        `source` with, by the schema's (lower-case) name. A list of its
        columns names them the same way, so that one statement never has
        one column under two spellings. Each SELECT is read once."""
        select = source.find_ancestor(exp.Select)
        if select is None:
            return {}
        if id(select) not in self._spelled:
            spelled: dict[int, dict[str, exp.Identifier]] = {}
            for column in select.find_all(exp.Column):
                owner = self.resolve(column)
                if owner is not None and isinstance(column.this, exp.Identifier):
                    spelled.setdefault(id(owner), {}).setdefault(
                        column.name.lower(), column.this
                    )
            self._spelled[id(select)] = spelled
        return self._spelled[id(select)].get(id(source), {})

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
        self, select: exp.Select, projection: exp.Expr, qualified: bool = False
    ) -> list[exp.Expr] | None:
        """The columns the star `projection` of `select` returns, less its
        `EXCLUDE`: each qualified as the star was, or (`qualified`) with
        the name its source is read by. None where they are not known: an
        unknown source, a source with two columns of one name, or a star
        with a `REPLACE` or a `RENAME`."""
        star = star_of(projection)
        if star is None or star.args.get("replace") or star.args.get("rename"):
            return None
        table = projection.args.get("table")
        found = self.star_sources(select, table)
        gone = {self.key(each) for each in star.args.get("except_") or []}
        listed: list[exp.Expr] = []
        for source in found or []:
            names = self.columns(source)
            by = read_by(source) if qualified else table
            if not names or len({self.key(name) for name in names}) < len(names):
                return None
            listed.extend(
                exp.Column(
                    this=name.copy(), table=by.copy() if by is not None else None
                )
                for name in names
                if self.key(name) not in gone
            )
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

    def expand_stars(
        self, select: exp.Select, modified_only: bool = True, qualified: bool = False
    ) -> bool:
        """Write each `*` of `select` (only those with an `EXCLUDE`,
        `REPLACE` or `RENAME`, unless told otherwise) as the columns it
        returns (`star_columns`). All or nothing: False, and `select` as it
        was, when one is not known."""
        expressions: list[exp.Expr] = []
        for projection in select.expressions:
            star = star_of(projection)
            if star is None or (
                modified_only and not any(star.args.get(m) for m in STAR_MODIFIERS)
            ):
                expressions.append(projection)
                continue
            listed = self.star_columns(select, projection, qualified)
            if listed is None:
                return False
            expressions.extend(listed)
        select.set("expressions", expressions)
        return True
