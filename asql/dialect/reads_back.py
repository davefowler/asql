"""What a plugin's hook wrote is read again before it is handed over.

A tree the ASQL parser read is written from the record the parser kept of it
(`asql.core.provenance`): the steps as they were written, which read as the
tree they were read to. No hook's word is taken for that, and nothing is read
again.

A tree with no record (SQL read from another dialect, or a tree changed
since it was parsed) is written from what it holds: each part of a SELECT by
the step that owns it, or by a step whose `recognise` hook says the part is
its own. The hooks of the language are held to that by its tests
(`tests/test_asql_output_keeps_meaning.py`), not here. A plugin's hook has no
such test, so a statement one of them wrote a part of is parsed again, and
has to read as the tree: equal as parsed, or printing the same, or compiling
to the same SQL. Otherwise it is refused (`ERR-STEP-PRINT-HOOK`).

Only what says a text is not a query is caught here: it does not parse, or
it is refused when compiled. Anything else raised while reading back is a
defect, in this package or in a plugin, and leaves as it is.
"""

from __future__ import annotations

import re
import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, SqlglotError

from asql.core.checked import is_hook_failure
from asql.core.context import Context
from asql.core.passes import run_passes
from asql.core.provenance import SETTINGS_META, WRITTEN_META
from asql.dialect import diagnostics as dx, language
from asql.dialect.staging import HIDES_HELPERS_OF, ORDER_OF_STAGE
from asql.errors import ASQLCompilationError, ASQLError
from asql.expressions import Definition

if t.TYPE_CHECKING:
    from asql.core import Registry
    from asql.core.hooks import StepDef

# The target both sides are compiled for when their trees differ as parsed.
_TARGET = "duckdb"
_ALIAS_CTE = re.compile(r"_alias\d+_(\d+)")


def of_the_language(step: StepDef) -> bool:
    """Whether `step` is one of ASQL's own, not a plugin's."""
    return language.installed().registry.steps.get(step.keyword) is step


def reading_dialect(writer: Dialect) -> Dialect:
    """A dialect to read the written text with: the writer's ASQL, with the
    settings the query was read with where `asql.compile` gave them
    (`reads_with`), else the writer's own. A new instance: a `SET` or a
    warning of the reading stays out of the caller's. A writer made with
    no dialect of ASQL (a generator built by hand) is read with ASQL."""
    from asql.dialect.dialect import ASQL

    kind: t.Any = getattr(type(writer), "ASQL_DIALECT", type(writer))
    if not issubclass(kind, ASQL):
        kind = ASQL
    settings = getattr(writer, "reads_with", None) or writer.settings
    reader: Dialect = kind()
    reader.settings.update(settings)
    return reader


def _read(text: str, writer: Dialect, registry: Registry) -> _Read:
    reader = reading_dialect(writer)
    try:
        statements = [
            statement
            for statement in reader.parse(text)
            if statement is not None and not isinstance(statement, Definition)
        ]
    except (SqlglotError, ASQLError) as error:
        if is_hook_failure(error):
            raise  # a bug in a hook, not a text that reads differently
        return _Read(why=f"it does not parse ({_first_line(error)})")
    if len(statements) != 1:
        return _Read(why=f"it reads as {len(statements)} statements")
    return _Read(statements[0], reader, registry)


def reads_as(tree: exp.Expr, text: str, writer: Dialect, registry: Registry) -> str:
    """Why `text` does not read as `tree`; "" when it does: the same tree
    as parsed (or one that prints the same: a tree read from SQL holds a
    join or an alias another way), or, compiled, the same SQL."""
    read = _read(text, writer, registry)
    if read.tree is None:
        return read.why
    # Two trees that are equal, or print the same, are one query when they
    # also read the same stages in their order: that is recorded beside the
    # tree, and written as an ORDER BY when it is compiled.
    if _orders_read(read.tree) == _orders_read(tree) and (
        read.tree == tree or _printed(read.tree) == _printed(tree)
    ):
        return ""
    expected = _Read(
        tree, read.reader, registry, read_as_asql=WRITTEN_META in tree.meta
    )
    if read.same_sql(expected):
        return ""
    return read.why or expected.why or "it compiles to another query"


class _Read:
    """A text as read: its tree, and the SQL it compiles to when asked."""

    def __init__(
        self,
        tree: exp.Expr | None = None,
        reader: Dialect | None = None,
        registry: Registry | None = None,
        read_as_asql: bool = True,
        why: str = "",
    ) -> None:
        self.tree = tree
        self.reader = reader
        self.registry = registry
        self.read_as_asql = read_as_asql
        # Why there is no SQL for it.
        self.why = why
        self._sql: exp.Expr | None = None

    @property
    def sql(self) -> exp.Expr | None:
        """The SQL it compiles to, less what carries no meaning; None (and
        `why`) when it does not parse or is refused."""
        if self._sql is None and not self.why:
            assert self.tree is not None
            assert self.reader is not None
            assert self.registry is not None
            self._sql, self.why = _compiled(
                self.tree, self.reader, self.registry, self.read_as_asql
            )
        return self._sql

    def same_sql(self, other: _Read) -> bool:
        return self.sql is not None and self.sql == other.sql


def _orders_read(tree: exp.Expr) -> list[tuple[t.Any, t.Any]]:
    """For each SELECT of `tree`, the stage whose order it reads its rows
    in and the stage whose helper columns it leaves out (`staging`): what
    the parser records of a query that is not in the tree's nodes."""
    return [
        (select.meta.get(ORDER_OF_STAGE), select.meta.get(HIDES_HELPERS_OF))
        for select in tree.find_all(exp.Select)
    ]


def _first_line(error: Exception) -> str:
    lines = str(error).strip().splitlines()
    return lines[0] if lines else type(error).__name__


def _printed(tree: exp.Expr) -> str:
    """`tree` as it stands, printed: two trees that print the same differ
    in nothing a pass or a target reads."""
    return tree.sql(
        dialect=_TARGET, comments=False, unsupported_level=ErrorLevel.IGNORE
    )


def _compiled(
    tree: exp.Expr, reader: Dialect, registry: Registry, read_as_asql: bool
) -> tuple[exp.Expr | None, str]:
    """`tree` as the SQL it is for a target, parsed and less what carries
    no meaning; (None, why) when it is refused. A tree the ASQL parser read
    goes through the compile-stage passes. One read from SQL is that SQL,
    with the names ASQL gives the columns the SQL left unnamed."""
    try:
        context = Context.from_dialect(reader, target=_TARGET)
        if read_as_asql:
            tree = run_passes(tree.copy(), registry.passes, "compile", context)
        else:
            tree = language.installed().name_columns(tree.copy(), context.compile)
        sql = tree.sql(dialect=_TARGET, unsupported_level=ErrorLevel.RAISE)
        return sqlglot.parse_one(sql, read=_TARGET).transform(_cosmetic), ""
    except (SqlglotError, ASQLError) as error:
        if is_hook_failure(error):
            raise
        return None, f"it does not compile ({_first_line(error)})"


def _cosmetic(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.Paren):
        return node.this
    if isinstance(node, exp.Identifier) and _ALIAS_CTE.fullmatch(node.this):
        # The alias-reuse pass numbers its CTEs from a counter of the process.
        return exp.Identifier(this=_ALIAS_CTE.sub(r"_alias_\1", node.this))
    if isinstance(node, exp.Star) and node.args.get("except_"):
        # EXCLUDE (a, b) is a set.
        node.set("except_", sorted(node.args["except_"], key=lambda c: c.sql()))
    if isinstance(node, exp.Join) and not (
        node.args.get("kind") or node.args.get("side")
    ):
        node.set("kind", "INNER")
    if isinstance(node, exp.Day):
        # ASQL writes the SQL function DAY(x) as EXTRACT(DAY FROM x).
        return exp.Extract(this=exp.var("DAY"), expression=node.this)
    if isinstance(node, exp.Ordered) and isinstance(node.this, exp.Rand):
        node.set("nulls_first", None)
    if isinstance(node, exp.Select) and _every_tables_star(node):
        # ASQL writes `*` over a join as `t.*, u.*`.
        node.set("expressions", [exp.Star()])
    return node


def _every_tables_star(select: exp.Select) -> bool:
    """The projection is `t.*, u.*, ...`: the star of each table of the
    FROM and its joins, in their order, and the joins merge no column."""
    joins = select.args.get("joins") or []
    from_ = select.args.get("from_")
    if not joins or from_ is None or any(join.args.get("using") for join in joins):
        return False
    tables = [from_.this.alias_or_name, *(join.this.alias_or_name for join in joins)]
    stars = [
        column.table
        for column in select.expressions
        if isinstance(column, exp.Column) and isinstance(column.this, exp.Star)
    ]
    return len(stars) == len(select.expressions) and stars == tables and all(tables)


def check(
    tree: exp.Expr,
    text: str,
    steps: t.Sequence[str],
    writer: Dialect,
    registry: Registry,
    with_settings: bool = True,
) -> None:
    """Refuse `text`, written for `tree` with the hooks of the plugins'
    steps `steps`, unless it reads as `tree`. `with_settings`: the text
    leaves out the statement's `SET`s."""
    if not steps:
        return
    if with_settings:
        written = tree.meta.get(SETTINGS_META) or ()
        text = "".join(f"{line};\n" for _, line in written) + text
    why = reads_as(tree, text, writer, registry)
    if why:
        raise ASQLCompilationError.from_code(
            dx.STEP_PRINT_HOOK,
            node=tree,
            step="`, `".join(name.lower() for name in steps),
            why=f"what it wrote does not read as the query it was written for: {why}",
        )
