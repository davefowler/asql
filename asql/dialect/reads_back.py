"""A writer reads what it wrote before it hands it over.

A step is written by its spelling (`except a`, `sample 5`, a plugin's
`newest x`) where a hook or the parser's record says the query holds one.
Whether that text builds the same query again depends on everything around
it: the clauses beside it, the stage before it, what another step did to the
same nodes. The hooks check what they can see. The guarantee is here: the
text is parsed again, and the tree it gives is compared with the tree being
written.

When they differ:

- the stages where a step of the language was written by its spelling are
  written as their clauses instead (`select * EXCEPT (a)`), which is checked
  the same way, and each such stage gets its spelling back where the text
  still reads as the query with it;
- a plugin's step is not written another way: the writer raises
  `ERR-STEP-NOT-WRITTEN` when a step with no `print` hook ran, and
  `ERR-STEP-PRINT-HOOK` otherwise.

A query none of whose steps is written by a spelling, and that no plugin's
step ran for, is not read again: its text is its clauses, written as they
are.
"""

from __future__ import annotations

import re
import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel

from asql.core.passes import run_passes
from asql.core.provenance import SETTINGS_META, STATEMENT_META
from asql.errors import ASQLCompilationError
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

    - `stages`: the SELECTs (by id) where a step of the language was
      written by its spelling and not as its clause;
    - `plugin`: the plugins' steps that were written, by keyword;
    - `plain`: the SELECTs to write as their clauses.
    """

    def __init__(self) -> None:
        self.stages: set[int] = set()
        self.plugin: list[str] = []
        self.plain: set[int] = set()

    def note(self, stage: int, step: StepDef | None, keyword: str) -> None:
        """A step was written by its spelling in `stage`. `step` is None
        for one the registry does not hold (a `def` of a plugin)."""
        if step is not None and of_the_language(step):
            if step.recognise is not None:
                self.stages.add(stage)
        elif keyword not in self.plugin:
            self.plugin.append(keyword)


def of_the_language(step: StepDef) -> bool:
    """Whether `step` is one of ASQL's own, not a plugin's."""
    from asql.stdlib import REGISTRY

    return REGISTRY.steps.get(step.keyword) is step


def as_clauses(step: StepDef) -> bool:
    """`Stage.skip` for a stage written as its clauses: the language's
    steps that are found by what a SELECT looks like are left out."""
    return step.recognise is not None and of_the_language(step)


def reading_dialect(writer: Dialect) -> Dialect:
    """A dialect to read the written text with: the writer's ASQL, with the
    settings the query was read with where `asql.compile` gave them
    (`reads_with`), else the writer's own. A new instance: a `SET` or a
    warning of the reading stays out of the caller's."""
    kind: t.Any = getattr(type(writer), "ASQL_DIALECT", type(writer))
    settings = getattr(writer, "reads_with", None) or writer.settings
    reader: Dialect = kind()
    reader.settings.update(settings)
    return reader


class _Reading:
    """One statement being written, and texts compared with it."""

    def __init__(self, tree: exp.Expr, writer: Dialect, with_settings: bool) -> None:
        self.tree = tree
        self.writer = writer
        # The `SET`s in effect for the statement, where the text has none.
        self.prefix = ""
        if with_settings:
            written = tree.meta.get(SETTINGS_META) or ()
            self.prefix = "".join(f"{text};\n" for _, text in written)
        self._compiled: exp.Expr | None | bool = False
        self._printed: str | None | bool = False

    def parsed(self, text: str) -> tuple[exp.Expr, Dialect] | None:
        """The one statement `text` is, and the dialect that read it; None
        when it does not parse, or is not one statement."""
        reader = reading_dialect(self.writer)
        try:
            statements = [
                statement
                for statement in reader.parse(self.prefix + text)
                if statement is not None and not isinstance(statement, Definition)
            ]
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 (whatever a step or pass raises)
            return None
        return (statements[0], reader) if len(statements) == 1 else None

    def same(self, text: str) -> bool:
        """Whether `text` reads as the statement: the same tree as parsed
        (or one that prints the same: a tree read from SQL holds a join or
        an alias another way), or, compiled, the same SQL."""
        found = self.parsed(text)
        if found is None:
            return False
        again, reader = found
        if again == self.tree:
            return True
        if self._printed is False:
            self._printed = _printed(self.tree)
        if self._printed is not None and _printed(again) == self._printed:
            return True
        if self._compiled is False:
            self._compiled = _compiled(
                self.tree, reader, STATEMENT_META in self.tree.meta
            )
        if self._compiled is None:
            return False
        return _compiled(again, reader, True) == self._compiled


def _printed(tree: exp.Expr) -> str | None:
    """`tree` as it stands, printed: two trees that print the same differ
    in nothing a pass or a target reads. None when it does not print."""
    try:
        return tree.sql(dialect=_TARGET, comments=False)
    except RecursionError:
        raise
    except Exception:  # noqa: BLE001 (whatever a step or pass raises)
        return None


def _compiled(tree: exp.Expr, reader: Dialect, read_as_asql: bool) -> exp.Expr | None:
    """`tree` as the SQL it is for a target, parsed and less what carries
    no meaning; None when it has none. A tree the ASQL parser read goes
    through the compile-stage passes; one read from SQL is that SQL."""
    from asql.core import Context

    registry: Registry = type(reader).REGISTRY  # type: ignore[attr-defined]
    try:
        if read_as_asql:
            context = Context.from_dialect(reader, target=_TARGET)
            tree = run_passes(tree.copy(), registry.passes, "compile", context)
        sql = tree.sql(dialect=_TARGET, unsupported_level=ErrorLevel.RAISE)
        normal = sqlglot.parse_one(sql, read=_TARGET).transform(_cosmetic)
    except RecursionError:
        raise
    except Exception:  # noqa: BLE001 (whatever a step or pass raises)
        return None
    return normal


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
    return node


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
    spelling and leaving the stages in `spelled.plain` as their clauses;
    `text` is the ASQL of what it returns. `with_settings`: that text
    leaves out the statement's `SET`s.
    """
    spelled.stages, spelled.plugin, spelled.plain = set(), [], set()
    written = write()
    ran: tuple[str, ...] = tree.meta.get(STATEMENT_META) or ()
    stages = set(spelled.stages)
    plugin = [*spelled.plugin, *(name for name in ran if name not in spelled.plugin)]
    if not stages and not plugin:
        return written
    reading = _Reading(tree, writer, with_settings)
    if reading.same(text(written)):
        return written

    plain: _W | None = None
    if stages:
        spelled.plain = set(stages)
        try:
            plain = write()
        except ASQLCompilationError:
            plain = None
    if plain is not None and reading.same(text(plain)):
        # Each stage gets its spelling back where the query still reads
        # the same with it.
        for stage in sorted(stages) if len(stages) > 1 else ():
            spelled.plain.discard(stage)
            attempt = write()
            if reading.same(text(attempt)):
                plain = attempt
            else:
                spelled.plain.add(stage)
        return plain
    if plugin:
        raise _refusal(plugin, ran, spelled, registry, tree)
    if plain is None:
        return written
    # Neither reads as the statement (a part no step stands for is written
    # as something else). The spelling is kept where it is not the reason.
    with_spelling, as_plain = reading.parsed(text(written)), reading.parsed(text(plain))
    if with_spelling and as_plain and with_spelling[0] == as_plain[0]:
        return written
    return plain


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
