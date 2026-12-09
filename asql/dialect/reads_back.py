"""A writer reads what it wrote before it hands it over.

A step is written back by its spelling (`except a`, `sample 5`, a plugin's
`top 3 by -x`) where a hook says the SELECT is that step. A hook sees one
part of one SELECT, and a spelling is right only if the text builds the same
query again. So a statement written with a spelling is parsed again and
compared.

What a spelling owes is the query the plain clauses give: a spelling never
changes what the plain form of the same tree would have meant. The plain
form is the text with every step written as the clause that owns its part
of the SELECT. Whatever the plain clauses themselves say differently from
the tree (`= NULL` read as a null test) is the plain writer's, is the same
with and without the spelling, and is no reason to refuse.

The texts: S, as first written, with the spellings; Q, the stages where the
language used a spelling written as their clauses; B, every plugin step
written as the clauses it built, too. "Is the tree": reads as the statement
(equal as parsed, printing the same, or compiling to the same SQL, the
names ASQL gives unnamed columns included). "Same": both compile, to the
same SQL.

    The language's spellings                       what is written
    --------------------------------------------   ---------------------
    1  no spelling written, no plugin step ran     S, not read again
    2  S is the tree                               S
    3  S and Q are the same                        S
    4  Q compiles, S is another query or none      Q (*)
    5  Q does not parse or compile                 Q, as the clauses fail

    (*) with more than one such stage, each gets its spelling back where
    the text stays the same as Q.

    A plugin's steps, for W, the text rows 1-5 gave
    --------------------------------------------   ---------------------
    6  W is the tree (also where S was not and
       Q made it so)                               W
    7  a step with no `print` hook ran and is
       not in W                                    ERR-STEP-NOT-WRITTEN
    8  B does not parse or compile                 ERR-STEP-NOT-VERIFIED
    9  W and B are the same, every step that
       ran is in W                                 W
    10 W and B are the same, a step that ran
       is not in W                                 ERR-STEP-NOT-VERIFIED
    11 W is not B, B is not the tree, every
       step that ran is in W                       ERR-STEP-NOT-VERIFIED
    12 W is not B otherwise                        ERR-STEP-NOT-WRITTEN for
                                                   a step with no hook,
                                                   else ERR-STEP-PRINT-HOOK

    Either table, where the writer has no text at all
    --------------------------------------------   ---------------------
    13 Q or B cannot be written (the writer has
       no clause for what is there)                the writer's own error

No row refuses a statement no plugin's step ran for, and row 5 writes
what a writer with no spellings would: a text that fails when it is read,
for a query the plain clauses cannot say. Row 5 does not raise the error
the text fails with, though it is known here: a statement with no
spelling in it is not read again (row 1) and its text fails only when it
is read, and a query would then be refused or written depending on
whether a writer chose a spelling for some other part of it; the error
would also point into a text the caller has not seen. Rows 7 and 10: the text is what
the step built, as clauses, and they are not the query (a named window the
step set, a CTE it added); nothing else can be said for it.
`ERR-STEP-NOT-VERIFIED` does not call a hook wrong: there is nothing right
to hold the step's text to. Row 13: the writer's error says what it has
no text for (`ERR-STAR-MODIFIER` for a `* REPLACE` a step built, in the
JSON), which is more than "not verified" would.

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
from asql.core.provenance import SETTINGS_META, STATEMENT_META
from asql.dialect import diagnostics as dx, language
from asql.dialect.staging import HIDES_HELPERS_OF, ORDER_OF_STAGE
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
    return language.installed().registry.steps.get(step.keyword) is step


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
        self._expected: _Read | None = None
        self._printed: str | None = None
        self._texts: dict[str, _Read] = {}

    def read(self, text: str) -> _Read:
        """`text` parsed and compiled (once for a text)."""
        if text not in self._texts:
            self._texts[text] = self._read(text)
        return self._texts[text]

    def _read(self, text: str) -> _Read:
        reader = reading_dialect(self.writer)
        try:
            statements = [
                statement
                for statement in reader.parse(self.prefix + text)
                if statement is not None and not isinstance(statement, Definition)
            ]
        except (SqlglotError, ASQLError) as error:
            if is_hook_failure(error):
                raise  # a bug in a hook, not a text that reads differently
            return _Read(why=f"it does not parse ({_first_line(error)})")
        if len(statements) != 1:
            return _Read(why=f"it reads as {len(statements)} statements")
        return _Read(statements[0], reader, self.registry)

    def is_the_tree(self, text: str) -> bool:
        """Whether `text` reads as the statement itself: the same tree as
        parsed (or one that prints the same: a tree read from SQL holds a
        join or an alias another way), or, compiled, the same SQL."""
        read = self.read(text)
        if read.tree is None:
            return False
        # Two trees that are equal, or print the same, are one query when
        # they also read the same stages in their order: that is recorded
        # beside the tree, and written as an ORDER BY when it is compiled.
        if _orders_read(read.tree) == _orders_read(self.tree):
            if read.tree == self.tree:
                return True
            if self._printed is None:
                self._printed = _printed(self.tree)
            if _printed(read.tree) == self._printed:
                return True
        if self._expected is None:
            self._expected = _Read(
                self.tree,
                read.reader,
                self.registry,
                read_as_asql=STATEMENT_META in self.tree.meta,
            )
        return read.same_sql(self._expected)

    def same_sql(self, text: str, other: str) -> bool:
        """Whether the two texts compile to the same SQL."""
        return self.read(text).same_sql(self.read(other))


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


def checked(
    tree: exp.Expr,
    write: t.Callable[[], _W],
    text: t.Callable[[_W], str],
    spelled: Spelled,
    writer: Dialect,
    registry: Registry,
    with_settings: bool = True,
) -> _W:
    """What `write()` gives for `tree`, with every spelling in it checked
    against the plain clauses of the same tree (see the module).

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
    noted = list(spelled.plugin)
    plugin = [*noted, *(name for name in ran if name not in noted)]
    if not stages and not plugin:
        return written
    reading = _Reading(tree, writer, registry, with_settings)
    if reading.is_the_tree(text(written)):
        return written

    if stages:
        spelled.plain = set(stages)
        clauses = write()
        if reading.same_sql(text(written), text(clauses)):
            spelled.plain = set()  # row 3
        else:
            # Rows 4 and 5.
            written = clauses
            # Where Q does not compile no text is the same as it (row 5),
            # and every stage stays as its clauses.
            for stage in sorted(stages) if len(stages) > 1 else ():
                spelled.plain.discard(stage)
                again = write()
                if reading.same_sql(text(again), text(clauses)):
                    written = again
                else:
                    spelled.plain.add(stage)
            if plugin and reading.is_the_tree(text(written)):
                return written  # row 6, where S was not and W is
    if not plugin:
        return written
    spelled.plugin = noted
    # A step that ran and is nowhere in the text: the text is what it
    # built, as clauses, and they are not the query (a named window the
    # step set, a CTE it added). Nothing else can be said for the text.
    unseen = [name for name in ran if name not in noted]
    if any(_hookless(name, registry) for name in unseen):
        raise _refusal(plugin, ran, spelled, registry, tree)
    # With every plugin step as the clauses it built: the text with the
    # steps has to compile to the same.
    spelled.as_built = True
    try:
        built = write()
    finally:
        spelled.as_built = False
    spelled.plugin = noted
    as_built = reading.read(text(built))
    if as_built.sql is None:
        raise _not_verified(plugin, tree, f"written as plain clauses, {as_built.why}")
    same = reading.read(text(written)).same_sql(as_built)
    if same and not unseen:
        return written
    if same or (not unseen and not reading.is_the_tree(text(built))):
        # The plain clauses are not the query either: no telling which of
        # the two texts a step is to answer for.
        raise _not_verified(
            plugin,
            tree,
            "written as plain clauses the query reads as another query "
            "too, so there is nothing to hold the step's text to",
        )
    raise _refusal(plugin, ran, spelled, registry, tree)


def _not_verified(plugin: list[str], tree: exp.Expr, why: str) -> ASQLCompilationError:
    return ASQLCompilationError.from_code(
        dx.STEP_NOT_VERIFIED,
        node=tree,
        step="`, `".join(name.lower() for name in plugin),
        why=why,
    )


def _hookless(keyword: str, registry: Registry) -> bool:
    step = registry.steps.get(keyword)
    return step is None or not step.written


def _refusal(
    plugin: list[str],
    ran: tuple[str, ...],
    spelled: Spelled,
    registry: Registry,
    tree: exp.Expr,
) -> ASQLCompilationError:
    def hookless(keyword: str) -> bool:
        return _hookless(keyword, registry)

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
        why=("what it wrote compiles to another query than the clauses the step built"),
    )
