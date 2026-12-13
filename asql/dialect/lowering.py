"""Lowering: a pipeline made into SQL.

The parser reads a pipeline (`asql.core.pipeline`): a source and steps with
their operands. `Lowering.lower` runs the steps over the SELECT that reads
the source, in order, and returns the query. It is the one place that
decides where a SELECT ends and a stage begins (`STAGE_BEFORE`), what the
stage is called, and what becomes of the order of its rows; a step's `apply`
half says only what the step writes.
"""

from __future__ import annotations

import copy
import typing as t
from dataclasses import dataclass

from sqlglot import exp

from asql.core.checked import PASSES_THROUGH
from asql.core.pipeline import PIPELINE_META, Pipeline, Step
from asql.dialect import diagnostics as dx, staging
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError

if t.TYPE_CHECKING:
    from sqlglot.tokens import Token

    from asql.core.diagnostics import DiagnosticDef
    from asql.dialect.parser import ASQLParser


@dataclass
class Built:
    """What lowering knows of the SELECT being built that the SELECT does
    not say. It is the state of one stage: a new stage starts with none.

    - `group`: "bare" after a `group by k` with no block, which awaits its
      `select`; "selected" after that; "block" once an aggregate block
      fixed the grouped projection.
    - `paged_by_step`: a step other than `limit` and `offset` ran since the
      LIMIT or OFFSET was written (or wrote it), so it is no half of SQL's
      pair any more.
    - `own_stage`: it is the `select * from` a stage this pipeline closed,
      not a pipeline started `from` a stage by name.
    - `stashed`: a `stash as` left it. `stashed_as` is its SQL then, when
      that is not `select * from name` (the stage's rows are sorted by a
      helper column): while it still reads so, no step has followed.
    """

    group: str | None = None
    paged_by_step: bool = False
    own_stage: bool = False
    stashed: bool = False
    stashed_as: str | None = None


class Lowering:
    """One pipeline being lowered: what a step's `apply` half is given.

    - `pipeline`, `index`, `step`: the whole pipeline, and the step being
      applied in it;
    - `built`: what is known of the SELECT being built (`Built`);
    - `close_stage`, `stage_for`: end the SELECT built so far and read it as
      a stage;
    - `setting`, `dialect`: the settings the query is read under;
    - `raise_coded`, `coded_error`: refuse the step, at its place in the text.
    """

    def __init__(self, parser: ASQLParser, pipeline: Pipeline) -> None:
        self._parser = parser
        self.pipeline = pipeline
        self.index = -1
        self.dialect = parser.dialect
        self.registry = parser.REGISTRY
        self.built = Built()
        # The SELECTs the step being applied closed the query into, if it did.
        self._closed: list[exp.Select] = []
        # The SELECTs a step said are in no order of a stage (`no_order`).
        self._unordered: list[exp.Expr] = []

    @property
    def step(self) -> Step:
        return self.pipeline.steps[self.index]

    @property
    def word(self) -> str:
        """The step being applied, as the user wrote its keyword."""
        return self.step.word if self.index >= 0 else "step"

    def setting(self, name: str, default: t.Any = None) -> t.Any:
        """A setting as it stands for the statement being lowered."""
        return self._parser.setting(name, default)

    # -- refusing ---------------------------------------------------------------

    def coded_error(
        self,
        definition: DiagnosticDef,
        token: Token | None = None,
        error: type[ASQLError] = ASQLSyntaxError,
        **fields: t.Any,
    ) -> ASQLError:
        """The error `definition` at `token` (default: where the step ends)."""
        parser = self._parser
        if token is None and self.index >= 0:
            token = self.step.after
        if token is None and parser._tokens:
            token = parser._tokens[-1]
        return parser.coded_error(definition, token, error, **fields)

    def raise_coded(
        self,
        definition: DiagnosticDef,
        token: Token | None = None,
        error: type[ASQLError] = ASQLSyntaxError,
        **fields: t.Any,
    ) -> t.NoReturn:
        """Refuse the step with a coded error (see `coded_error`)."""
        raise self.coded_error(definition, token, error, **fields)

    def no_order(self, query: exp.Query) -> exp.Query:
        """The rows of `query` are in no order of a stage any more: a step
        sorted them, grouped them or drew a sample. Lowering does not look
        for an order to keep there."""
        staging.end_stage_order(query)
        self._unordered.append(query)
        return query

    # -- the pipeline -----------------------------------------------------------

    def lower(self, *, whole: bool = True) -> exp.Query:
        """The query the pipeline's steps make of its source. Not `whole`:
        as the steps leave it, for a reader of one step (`alone`), without
        what the end of a pipeline adds."""
        query = self.pipeline.source.copy()
        for index in range(len(self.pipeline.steps)):
            self.index = index
            query = self._apply(query, self.step)
        if whole:
            self._complete_bare_group(query)
        # A `from` after it starts another pipeline, which can read the stash.
        self.pipeline.stashed = self.built.stashed and (
            staging.passthrough_cte_name(query) is not None
            or self.built.stashed_as == query.sql()
        )
        query.meta[PIPELINE_META] = self.pipeline
        return query

    def _complete_bare_group(self, query: exp.Query) -> None:
        """`group by a` with nothing reading it: the distinct keys. (After a
        pivot the keys are the pivot's own, set by its pass.)"""
        group = query.args.get("group")
        if self.built.group != "bare" or group is None or staging.reads_a_pivot(query):
            return
        query.select(
            *(staging.unwrap_spine(key).copy() for key in group.expressions),
            append=False,
            copy=False,
        )
        self.built.group = "selected"

    def _apply(self, query: exp.Query, step: Step) -> exp.Query:
        """Run one step.

        An aggregate block fixes the grouped SELECT's projection, so steps that read
        its output as a table (WHERE, SELECT, EXTEND, joins, windows, ...) first close
        it into a CTE. Steps that act on the grouped SELECT itself (ORDER BY, LIMIT,
        HAVING, ...) stay flat. After a bare `group by k` the next `select` is that
        grouped SELECT's projection; any other reading step has nothing to read yet
        and raises.
        """
        definition = step.definition
        if not isinstance(query, exp.Select):
            # A set operation a plugin step returned: the steps after it
            # read its rows as a stage (SQL takes no WHERE or QUALIFY on a
            # UNION, nor an ORDER BY of an expression).
            query = self.close_stage(query, ordered=False)
        # A step that sorts, or whose rows are groups, takes the place of an
        # ordering the query only carries for the stage it reads.
        ends_order = bool(staging.ENDS_ORDER.intersection(definition.writes))
        blocking = staging.stage_before(query, definition.writes)
        # A `group by k` without a block awaits its `select`. (Not after a
        # pivot: the pivot makes the columns, so the grouped rows are
        # complete as they are.)
        bare = self.built.group == "bare" and not staging.reads_a_pivot(query)
        if bare and "group" in blocking and definition.keyword == "SELECT":
            self.built.group = "selected"
        elif bare and "group" in blocking:
            self.raise_coded(
                dx.STEP_AFTER_BARE_GROUP,
                step.at,
                ASQLCompilationError,
                step=definition.keyword.lower(),
            )
        elif blocking:
            # `limit 10 where x = 1` filters the ten rows, not the table.
            query = self.close_stage(query, ordered=not ends_order)
        if ends_order:
            # Not before the stage is closed: the rows it keeps may be the
            # first ones in that order (`limit 2 group by ...`).
            self.no_order(query)
        order = query.args.get("order")
        # Copies: a step may change a projection in place (`rename` the `*`).
        projection = (
            [each.copy() for each in query.expressions] if order is not None else []
        )
        carried = staging.stage_order(query)
        self._closed.clear()
        operands = copy.deepcopy(step.operands)
        # Called from this frame, not through `hook.call`: a step is on the
        # Python stack for every query nested in its operands.
        try:
            result = definition.apply(self, query, operands)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            self.registry.hook(definition).fail(error)
        if not isinstance(result, exp.Query):
            self.registry.hook(definition).query(result)
        # The rows the step read: the query, or the stage it closed it into.
        given = self._closed[-1] if self._closed else query
        if (
            (carried is not None or given is not query)
            and staging.stage_order(given) is not None
            # A step that ended the order itself (`recurse`, `sample`) has
            # nothing to keep.
            and not any(result is each for each in self._unordered)
        ):
            self._order_after_step(given, result)
        reader = result if staging.stage_order(result) else None
        if reader is not None:
            reader.meta[staging.LAST_STEP] = self.word
            self._refuse_lost_order(
                staging.positions_kept,
                t.cast(exp.Select, reader),
                self.setting("schema"),
            )
        if result is not query and not any(result is each for each in self._closed):
            self.built = Built()  # a SELECT of the step's own making
        if definition.keyword not in ("LIMIT", "OFFSET") and (
            result.args.get("limit") or result.args.get("offset")
        ):
            # `limit N offset M` is a pair when one follows the other. After
            # any other step (`limit 3 select a offset 2`, a plugin's
            # `top 2 by x offset 1`) the second reads the rows the first kept.
            self.built.paged_by_step = True
        if (
            order is not None
            # `query` itself, which a step may have closed into a stage
            # after changing its projection (`extend`).
            and query.args.get("order") is order
            and not query.args.get("group")
            and query.expressions != projection
        ):
            order.meta[staging.ORDER_BEFORE_PROJECTION] = True
            # `order by 2 select a`: the 2 counted the columns before.
            self._refuse_lost_order(
                staging.name_positions,
                order,
                query,
                projection,
                self.setting("schema"),
            )
        return result

    # -- stages -----------------------------------------------------------------

    def close_stage(
        self, query: exp.Query, name: str | None = None, ordered: bool = True
    ) -> exp.Select:
        """Close the query so far into a CTE and return `select * from` it.

        What a step does to read the rows of the steps before it when the
        query cannot take the step as it is (a `where` after a `limit`). The
        CTE is named `name`, or `__tmpN`.

        A stage has no order of its own. When the query was sorted (by an
        `order by`, or by the ordering of a stage it reads in turn), the
        SELECT returned is marked as reading the stage's rows in their
        order (`staging.ORDER_OF_STAGE`); no ORDER BY is written on it. The
        compile pass `carried_order` gives it the ordering on the finished
        tree, by name where the stage's rows have the key and through a
        column added to the stage where they do not. A key that cannot be
        carried either way is refused here (`ERR-ORDER-NOT-KEPT`).

        A random order is not carried: it would be drawn a second time.
        `ordered=False` is for a step that ends the order (a grouping, a
        sort of its own): the SELECT returned reads the stage in no order,
        and nothing is refused. The stage itself keeps the order of the
        rows it reads when what it keeps depends on it (`... limit 2 group
        by k`: the two rows are the first two).
        """
        self._complete_bare_group(query)
        if not ordered or not isinstance(query, exp.Select):
            if not staging.uses_its_order(query):
                self.no_order(query)
            return self._stage(query, name)
        schema = self.setting("schema")
        try:
            keys = staging.stage_keys(query, schema)
        except staging.OrderNotKept as refused:
            self._refuse(refused)
        if keys is None or (
            name is not None
            and not staging.AUTO_CTE_RE.fullmatch(name)
            and any(key.by_name is None for key in keys)
        ):
            # A stage the user named has the columns the user gave it, and
            # no other: the order of its rows ends there when they do not
            # have the keys (`stash` keeps it another way: see there).
            return self._stage(query, name)
        staged = self._stage(query, name)
        staged.meta[staging.ORDER_OF_STAGE] = staged.args["from_"].this.name
        return staged

    def stage_for(self, query: exp.Query, *writes: str) -> exp.Query:
        """`query`, closed into a stage first if a step that writes these
        parts of a SELECT cannot be merged into it (the names and the rule
        are `asql.dialect.staging.STAGE_BEFORE`).

        For a step that finds out what it writes from its operands: a
        `select` with an aggregate in it. A step that sorts or groups
        ("order", "group", "source": `staging.ENDS_ORDER`) takes the place
        of an ordering carried from a stage before it.
        """
        ends_order = bool(staging.ENDS_ORDER.intersection(writes))
        if staging.stage_before(query, writes):
            query = self.close_stage(query, ordered=not ends_order)
        if ends_order:
            self.no_order(query)
        return query

    def _stage(self, query: exp.Query, name: str | None) -> exp.Select:
        """`select * from` a new CTE holding `query`, which takes the WITH
        of `query` before it. The name is `name`, or the next `__tmpN` no
        CTE of the statement has (a `stash as __tmpN` may have taken one)."""
        first = query
        while isinstance(first, exp.SetOperation):
            first = first.this
        if first is not query and query.args.get("with_") is None:
            # `WITH ... SELECT ... UNION ALL SELECT ...` (a plugin's union of
            # a staged query): the WITH is the whole statement's, as SQL
            # reads it, and is hoisted with it.
            query.set("with_", first.args.get("with_"))
            first.set("with_", None)
        with_ = query.args.get("with_")
        recursive = bool(with_ and with_.args.get("recursive"))
        if name is None:
            taken = {cte.alias for cte in with_.expressions} if with_ else set()
            name = self._parser.stage_name(taken)
        ctes = with_.pop() if with_ else None
        staged = exp.select(exp.Star(), copy=False).from_(name, copy=False)
        if ctes:
            staged.set("with_", ctes)
        staged = staged.with_(name, as_=query, copy=False)
        staged.args["with_"].expressions[-1].meta[staging.STAGE] = True
        self.built = Built(own_stage=True)
        if recursive:
            staged.args["with_"].set("recursive", True)
        self._closed.append(staged)
        return staged

    # -- the order of a stage's rows --------------------------------------------

    def _refuse(self, refused: staging.OrderNotKept) -> t.NoReturn:
        key = refused.key.sql(dialect=self.dialect)
        self.raise_coded(
            dx.ORDER_NOT_KEPT,
            error=ASQLCompilationError,
            step=self.word,
            key=key,
            why=refused.why,
            remedy=refused.remedy.format(key=key, step=self.word),
        )

    def _refuse_lost_order(self, check: t.Callable[..., None], *args: t.Any) -> None:
        """Run a check of `staging` that raises `OrderNotKept`, as the coded
        error of the step being applied."""
        try:
            check(*args)
        except staging.OrderNotKept as refused:
            self._refuse(refused)

    def _order_after_step(self, query: exp.Select, result: exp.Query) -> None:
        """Where the order of a stage that `query` read its rows in goes
        once a step has run on it (see `close_stage`).

        It ends when the step sorted the rows or made groups of them. It
        stays on `query` when the step wrote onto it, and on the SELECT a
        step closed a stage into. A step that returns a new SELECT reading
        `query` as its source (a plugin's `select * from (query) as w`) is
        marked as reading that source in order. Any other SELECT has rows
        whose order cannot be said, and the `order by` the user wrote
        would be lost: that is refused.
        """
        if not isinstance(result, exp.Select):
            # A UNION (or any query but a SELECT) of the rows: they are in no
            # order, and an ORDER BY on a branch would not even parse. A
            # branch may be a copy of `query` the step changed, so every
            # SELECT in it that reads the same stage in order stops doing so.
            stage = query.meta.get(staging.ORDER_OF_STAGE)
            for select in result.find_all(exp.Select):
                if select is query or (
                    stage is not None
                    and select.meta.get(staging.ORDER_OF_STAGE) == stage
                ):
                    self.no_order(select)
            self.no_order(query)
            return
        if result is query or staging.ends_carried_order(result):
            # A new SELECT that sorts or groups the rows reads `query` as a
            # stage, which keeps its own order (it may keep the first rows).
            if result is query and staging.ends_carried_order(result):
                self.no_order(query)
            return
        if staging.stage_order(result) is not None:
            return
        source = staging.relation_reading(result, query)
        remedy = (
            f"Write the `order by` after `{self.word}`, or have the step "
            "read the query it is given from its FROM."
        )
        if source is None:
            if not staging.contains_query(result, query):
                # Rows the step did not read from the ones it was given
                # (`select 1 as one`): they have no order to keep.
                return
            self.raise_coded(
                dx.ORDER_NOT_KEPT,
                error=ASQLCompilationError,
                step=self.word,
                key=staging.written_keys(query),
                why=(
                    "the rows it returns are not the rows it was given, read "
                    "from its FROM, so their order is not known"
                ),
                remedy=remedy,
            )
        result.meta[staging.ORDER_OF_STAGE] = source
        distinct = result.args.get("distinct")
        if distinct is not None and not distinct.args.get("on"):
            # The check the `distinct` step makes (`_without_an_order_it_loses`):
            # SQL sorts distinct rows only by columns they have.
            order = staging.ordering_of(result, self.setting("schema"))
            if order is not None and not staging.distinct_keeps_order(
                order, list(result.expressions)
            ):
                self.no_order(result)
                self.raise_coded(
                    dx.ORDER_NOT_KEPT,
                    error=ASQLCompilationError,
                    step=self.word,
                    key=staging.written_keys(query),
                    why="the `distinct` rows it returns do not have the key",
                    remedy=remedy,
                )


# Meta key of a clause `alone` put on the source for a step that needs it.
GIVEN = "asql_given"


def alone(dialect: t.Any, step: Step) -> exp.Query:
    """What `step` lowers to by itself, over `select * from _`: the SELECT
    a writer hands the step's hooks, which read clauses. A step that is
    refused there because it reads groups (`having`) is given a `group by`
    to follow, marked `GIVEN`."""
    source = staging.select_all(exp.to_table("_"))
    try:
        return Lowering(dialect.parser(), Pipeline(source, [step])).lower(whole=False)
    except ASQLError:
        grouped = source.group_by("_", copy=False)
        grouped.args["group"].meta[GIVEN] = True
        lowering = Lowering(dialect.parser(), Pipeline(grouped, [step]))
        lowering.built.group = "block"
        return lowering.lower(whole=False)
