"""A writer reads what it wrote before it hands it over.

A step is written by its spelling (`except a`, `sample 5`, a plugin's
`newest x`) where a hook or the parser's record says the query holds one.
Whether that text builds the same query again depends on everything around
it: the clauses beside it, the stage before it, what another step did to the
same nodes. The hooks check what they can see. The guarantee is here: the
text is parsed again, and the tree it gives is compared with the tree being
written.

When they differ:

- the stages where the language wrote something by a spelling are written
  as their clauses instead (`select * EXCEPT (a)`, `order by a DESC`), which
  is checked the same way, and each such stage gets its spelling back where
  the text still reads as the query with it;
- a plugin's step is not written another way. Where the text reads as
  something else once every plugin step is written as the clauses it
  built, the step is the reason: `ERR-STEP-NOT-WRITTEN` when one with no
  `print` hook ran, `ERR-STEP-PRINT-HOOK` otherwise;
- anything else is `ERR-ASQL-NOT-READ-BACK`, which says what differs and
  names no step: the text would be another query, and is not handed over.

A query nothing of which is written by a spelling, and that no plugin's
step ran for, is not read again: its text is its clauses, written as they
are.

Only what says a text is not the query is caught here: it does not parse,
or it is refused when compiled. Anything else raised while reading back is
a defect, in this package or in a plugin, and leaves as it is.
"""

from __future__ import annotations

import re
import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, SqlglotError

from asql.core.passes import run_passes
from asql.core.provenance import SETTINGS_META, STATEMENT_META
from asql.errors import ASQLCompilationError, ASQLError
from asql.expressions import Definition

if t.TYPE_CHECKING:
    from asql.core import Registry
    from asql.core.hooks import StepDef

_W = t.TypeVar("_W")

# The target both sides are compiled for when their trees differ as parsed.
_TARGET = "duckdb"
_ALIAS_CTE = re.compile(r"_alias\d+_(\d+)")


class Spelled:
    """What one writer wrote by a spelling, and what it is told to leave.

    - `stages`: the SELECTs (by id) where the language wrote something
      that is not the plain clause: a step other than the one that owns
      its part of the SELECT, or a spelling inside a clause (`-key`);
    - `plugin`: the plugins' steps that were written, by keyword;
    - `plain`: the SELECTs to write as their clauses;
    - `as_built`: write every plugin step as the clauses it built, too.
    """

    def __init__(self) -> None:
        self.stages: set[int] = set()
        self.plugin: list[str] = []
        self.plain: set[int] = set()
        self.as_built = False

    def note(self, stage: int, step: StepDef | None, keyword: str) -> None:
        """A step was written in `stage`. `step` is None for one the
        registry does not hold (a `def` of a plugin)."""
        if step is not None and of_the_language(step):
            if not owns_its_clause(step):
                self.stages.add(stage)
        elif keyword not in self.plugin:
            self.plugin.append(keyword)

    def skip(self, stage: int) -> t.Callable[[StepDef], bool] | None:
        """`Stage.skip` for `stage`: the steps a writer leaves out there."""
        if self.as_built:
            return lambda step: not of_the_language(step) or as_clauses(step)
        return as_clauses if stage in self.plain else None


def of_the_language(step: StepDef) -> bool:
    """Whether `step` is one of ASQL's own, not a plugin's."""
    from asql.stdlib import REGISTRY

    return REGISTRY.steps.get(step.keyword) is step


def owns_its_clause(step: StepDef) -> bool:
    """Whether `step` is the plain clause of the part it writes (`where`
    for a WHERE): registered for it, and asked without a `recognise`."""
    return step.recognise is None and bool(step.slots)


def as_clauses(step: StepDef) -> bool:
    """`Stage.skip` for a stage written as its clauses: the language's
    steps that do not own the part they write are left out."""
    return (
        of_the_language(step) and step.print is not None and not owns_its_clause(step)
    )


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


class _Reading:
    """One statement being written, and texts compared with it."""

    def __init__(
        self, tree: exp.Expr, writer: Dialect, registry: Registry, with_settings: bool
    ) -> None:
        self.tree = tree
        self.writer = writer
        self.registry = registry
        # The `SET`s in effect for the statement, where the text has none.
        self.prefix = ""
        if with_settings:
            written = tree.meta.get(SETTINGS_META) or ()
            self.prefix = "".join(f"{text};\n" for _, text in written)
        self._compiled: tuple[exp.Expr | None, str] | None = None
        self._printed: str | None = None
        # Why the last text given to `same` is not the statement, and the
        # SQL it compiled to (None: it did not get that far).
        self.why = ""
        self.read: exp.Expr | None = None

    def parsed(self, text: str) -> tuple[exp.Expr, Dialect] | None:
        """The one statement `text` is, and the dialect that read it; None
        (and `why`) when it does not parse, or is not one statement."""
        reader = reading_dialect(self.writer)
        try:
            statements = [
                statement
                for statement in reader.parse(self.prefix + text)
                if statement is not None and not isinstance(statement, Definition)
            ]
        except (SqlglotError, ASQLError) as error:
            self.why = f"what was written does not parse ({_first_line(error)})"
            return None
        if len(statements) != 1:
            self.why = f"what was written reads as {len(statements)} statements"
            return None
        return statements[0], reader

    def same(self, text: str) -> bool:
        """Whether `text` reads as the statement: the same tree as parsed
        (or one that prints the same: a tree read from SQL holds a join or
        an alias another way), or, compiled, the same SQL."""
        self.read = None
        found = self.parsed(text)
        if found is None:
            return False
        again, reader = found
        if again == self.tree:
            return True
        if self._printed is None:
            self._printed = _printed(self.tree)
        if _printed(again) == self._printed:
            return True
        if self._compiled is None:
            self._compiled = _compiled(
                self.tree, reader, self.registry, STATEMENT_META in self.tree.meta
            )
        expected, expected_sql = self._compiled
        compiled, sql = _compiled(again, reader, self.registry, True)
        self.read = compiled
        if compiled is None:
            self.why = f"what was written does not compile ({sql})"
        elif expected is None:
            self.why = f"the query has no SQL to compare with ({expected_sql})"
        elif compiled != expected:
            self.why = (
                f"what was written compiles to `{_short(sql)}`, and the query "
                f"is `{_short(expected_sql)}`"
            )
        else:
            return True
        return False


def _first_line(error: Exception) -> str:
    lines = str(error).strip().splitlines()
    return lines[0] if lines else type(error).__name__


def _short(sql: str, limit: int = 300) -> str:
    return sql if len(sql) <= limit else f"{sql[:limit]}..."


def _printed(tree: exp.Expr) -> str:
    """`tree` as it stands, printed: two trees that print the same differ
    in nothing a pass or a target reads."""
    return tree.sql(
        dialect=_TARGET, comments=False, unsupported_level=ErrorLevel.IGNORE
    )


def _compiled(
    tree: exp.Expr, reader: Dialect, registry: Registry, read_as_asql: bool
) -> tuple[exp.Expr | None, str]:
    """`tree` as the SQL it is for a target: parsed and less what carries
    no meaning, and as text. A tree the ASQL parser read goes through the
    compile-stage passes; one read from SQL is that SQL. (None, why) when
    it is refused."""
    from asql.core import Context

    try:
        if read_as_asql:
            context = Context.from_dialect(reader, target=_TARGET)
            tree = run_passes(tree.copy(), registry.passes, "compile", context)
        sql = tree.sql(dialect=_TARGET, unsupported_level=ErrorLevel.RAISE)
    except (SqlglotError, ASQLError) as error:
        return None, _first_line(error)
    return sqlglot.parse_one(sql, read=_TARGET).transform(_cosmetic), sql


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


def checked(
    tree: exp.Expr,
    write: t.Callable[[], _W],
    text: t.Callable[[_W], str],
    spelled: Spelled,
    writer: Dialect,
    registry: Registry,
    with_settings: bool = True,
) -> _W:
    """What `write()` gives for `tree`, checked to read back as it.

    `write` writes the statement, noting in `spelled` what it wrote by a
    spelling and leaving out what `spelled.skip` says; `text` is the ASQL
    of what it returns. `with_settings`: that text leaves out the
    statement's `SET`s.
    """
    spelled.stages, spelled.plugin, spelled.plain = set(), [], set()
    spelled.as_built = False
    written = write()
    ran: tuple[str, ...] = tree.meta.get(STATEMENT_META) or ()
    stages = set(spelled.stages)
    plugin = [*spelled.plugin, *(name for name in ran if name not in spelled.plugin)]
    if not stages and not plugin:
        return written
    reading = _Reading(tree, writer, registry, with_settings)
    if reading.same(text(written)):
        return written
    why, read = reading.why, reading.read

    def attempt() -> _W | None:
        try:
            return write()
        except ASQLCompilationError:
            return None  # the writer has no clause for something there

    if stages:
        spelled.plain = set(stages)
        clauses = attempt()
        if clauses is not None and reading.same(text(clauses)):
            # Each stage gets its spelling back where the query still
            # reads the same with it.
            for stage in sorted(stages) if len(stages) > 1 else ():
                spelled.plain.discard(stage)
                again = attempt()
                if again is not None and reading.same(text(again)):
                    clauses = again
                else:
                    spelled.plain.add(stage)
            return clauses
        if clauses is not None:
            why, read = reading.why, reading.read
    if plugin:
        # With every plugin step as the clauses it built: does the text
        # read as something else? Then the step is the reason.
        noted = list(spelled.plugin)
        spelled.as_built = True
        built = attempt()
        spelled.as_built = False
        if (
            built is None
            or reading.same(text(built))
            or (reading.read != read if read and reading.read else reading.why != why)
        ):
            spelled.plugin = noted
            raise _refusal(plugin, ran, spelled, registry, tree)
    from asql.stdlib.diagnostics import reverse as dx

    raise ASQLCompilationError.from_code(dx.ASQL_NOT_READ_BACK, node=tree, why=why)


def _refusal(
    plugin: list[str],
    ran: tuple[str, ...],
    spelled: Spelled,
    registry: Registry,
    tree: exp.Expr,
) -> ASQLCompilationError:
    from asql.stdlib.diagnostics import reverse as dx

    def hookless(keyword: str) -> bool:
        step = registry.steps.get(keyword)
        return step is None or not step.written

    # A step that ran and is nowhere in what was written is the likeliest
    # to have changed what another step built.
    unseen = [name for name in ran if hookless(name) and name not in spelled.plugin]
    without_hook = unseen or [name for name in plugin if hookless(name)]
    if without_hook:
        return ASQLCompilationError.from_code(
            dx.STEP_NOT_WRITTEN,
            node=tree,
            step=without_hook[0].lower(),
            why=(
                "the query written with its text does not read back as the "
                "query: the step changed the query in a way its text does "
                "not say where it is written"
            ),
        )
    return ASQLCompilationError.from_code(
        dx.STEP_PRINT_HOOK,
        node=tree,
        step="`, `".join(name.lower() for name in plugin),
        why="what it wrote does not read back as the query",
    )
