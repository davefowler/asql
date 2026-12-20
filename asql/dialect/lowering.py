"""Lowering: a pipeline made into SQL.

The parser reads a pipeline (`asql.core.pipeline`): a source and steps with
their operands. `Lowering.lower` runs the steps over the SELECT that reads
the source, in order, and returns the query. It is the one place that
decides where a SELECT ends and a stage begins (`STAGE_BEFORE`), what the
stage is called, and what becomes of the order of its rows; a step's `apply`
half says only what the step writes.

The order of the rows is the ORDER BY of the SELECT being built, and
lowering keeps it there (see "The order of the rows" in `staging`): it
takes it off when a step ends the order, and writes it again, by name, on
the SELECT that reads a stage. Nothing looks for an order afterwards.
"""

from __future__ import annotations

import copy
import typing as t
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import TokenType

from asql.core.checked import PASSES_THROUGH
from asql.core.context import Context
from asql.core.pipeline import PIPELINE_META, Pipeline, Step
from asql.dialect import diagnostics as dx, remedies, staging
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError

if t.TYPE_CHECKING:
    from sqlglot.tokens import Token

    from asql.core.diagnostics import DiagnosticDef
    from asql.dialect.parser import ASQLParser


# Set on the dialect a fix is tried with (`Lowering.compiles`): a refusal
# there builds no fix of its own.
TRIAL = "_tries_a_fix"
_SET_OPERATIONS = (TokenType.UNION, TokenType.EXCEPT, TokenType.INTERSECT)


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
    - `stashed`: a `stash as` left it: the place of that step in the
      pipeline.
    - `carried`: its ORDER BY is the order of the stage it reads, written
      on it when that stage was closed, and no `order by` of its own.
    """

    group: str | None = None
    paged_by_step: bool = False
    own_stage: bool = False
    stashed: int | None = None
    carried: bool = False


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
        # The order the rows are in, by a key they no longer have (a stage
        # was closed without its column): refused where the rows are read
        # in that order (`_refuse_an_order_read`), dropped where it ends.
        self._lost: staging.OrderNotKept | None = None
        self._lost_past: tuple[exp.Expr, ...] = ()  # the stages closed by then
        # One for the pipeline: a step of a `def` used twice warns once.
        self._context = Context.from_dialect(parser.dialect)
        # A step read the rows in the order they are in now (a `limit`, a
        # window, a `distinct on` in a stage closed since the `order by`).
        self._order_used = False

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

    def no_order(self, query: exp.Query, replaced: bool = False) -> exp.Query:
        """The rows of `query` are in no order any more: a step sorts them
        again, groups them or draws a sample. An ORDER BY that sorted them
        for the steps after it is taken off, with a warning when nothing
        read the rows in it (`WARN-ORDER-HAS-NO-EFFECT`); none when the
        step sorts them again (`replaced`), which is what it says."""
        if not replaced:
            self._warn_of_an_order_without_effect(
                query, f"`{self.word}` makes rows that have no order", f"`{self.word}`"
            )
        self._lost = None
        self._order_used = False
        self.built.carried = False
        staging.end_order(query)
        return query

    def _warn_of_an_order_without_effect(
        self, query: exp.Expr, ender: str, after: str
    ) -> None:
        """Say that the order `query` is in, which ends here, sorted the
        rows for nothing: no step read them in it."""
        order = query.args.get("order") if isinstance(query, exp.Select) else None
        if order is not None:
            if staging.uses_its_order(query) or order.find(exp.Rand):
                return
            key = order.expressions[0].this
        elif self._lost is not None:
            key = self._lost.key
        else:
            return
        if not self._order_used:
            if self.built.carried:
                # Written for the stage's reader: named as the user wrote it.
                key = key.copy()
                for column in key.find_all(exp.Column):
                    column.set("table", None)
            warn_order_has_no_effect(self._context, key, ender, after)

    # -- the pipeline -----------------------------------------------------------

    def lower(self) -> exp.Query:
        """The query the pipeline's steps make of its source."""
        query = self.pipeline.source.copy()
        self._tables_in_parentheses(query)
        for index in range(len(self.pipeline.steps)):
            self.index = index
            query = self._apply(query, self.step)
        self._complete_bare_group(query)
        # A `from` after it starts another pipeline, which can read the stash.
        self.pipeline.stashed = (
            self.built.stashed is not None and self.built.stashed == self.index
        )
        following = t.cast("Token | None", self._parser._curr)
        kind = following.token_type if following is not None else None
        if kind == TokenType.FROM and self.pipeline.stashed:
            # Only the stash is read from here on, and as a table.
            self._warn_of_an_order_without_effect(
                query,
                "a stash read by `from` is a table, which has no order",
                "the `from` that reads the stash",
            )
        elif self._lost is not None and kind == TokenType.R_PAREN:
            self._warn_of_an_order_without_effect(
                query,
                "a query in parentheses is read as a table, which has no order",
                "the parentheses",
            )
        elif self._lost is not None and kind in _SET_OPERATIONS:
            self._warn_of_an_order_without_effect(
                query, "the rows of a set operation have no order", "the set operation"
            )
        elif self._lost is not None:
            # The rows the statement returns, sorted by what they lack.
            self._refuse(self._lost, None)
        self.pipeline.order_used = self._order_used or staging.uses_its_order(query)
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
        # A step that sorts, or whose rows are groups, ends the order the
        # rows had: the ORDER BY goes, unless the query keeps rows by it
        # (`limit 2 group by ...`), and then it stays in the stage.
        ends_order = bool(staging.ENDS_ORDER.intersection(definition.writes))
        if ends_order:
            self.no_order(query, replaced="order" in definition.writes)
        blocking = staging.stage_before(query, definition.writes)
        # A `group by k` without a block awaits its `select`. (Not after a
        # pivot: the pivot makes the columns, so the grouped rows are
        # complete as they are.)
        bare = self.built.group == "bare" and not staging.reads_a_pivot(query)
        selects_group = bare and "group" in blocking and definition.keyword == "SELECT"
        if selects_group:
            self.built.group = "selected"
        elif bare and "group" in blocking:
            self.raise_coded(
                dx.STEP_AFTER_BARE_GROUP,
                step.at,
                ASQLCompilationError,
                step=definition.keyword.lower(),
            )
        elif blocking:
            if "group" in definition.writes:
                self._groups_once(query)
            # `limit 10 where x = 1` filters the ten rows, not the table.
            query = self.close_stage(query, ordered=not ends_order)
        order = query.args.get("order")
        # Copies: a step may change a projection in place (`rename` the `*`).
        projection = (
            [each.copy() for each in query.expressions] if order is not None else []
        )
        self._closed.clear()
        stages = len(_stages(query))
        operands = (copy.deepcopy(step.operands),) if definition.takes_operands else ()
        # Called from this frame, not through `hook.call`: a step is on the
        # Python stack for every query nested in its operands.
        try:
            result = definition.apply(self, query, *operands)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            self.registry.hook(definition).fail(error)
        if not isinstance(result, exp.Query):
            self.registry.hook(definition).query(result)
        if selects_group and result is query:
            result.meta[staging.GROUP_SELECTED_BY_STEP] = True
        # The rows the step read: the query, or the stage it closed it into.
        given = self._closed[-1] if self._closed else query
        if result is not given:
            self._order_of_another_query(given, result)
        self._tables_in_parentheses(result)
        if result is not query and not any(result is each for each in self._closed):
            self.built = Built()  # a SELECT of the step's own making
        if definition.keyword not in ("LIMIT", "OFFSET") and (
            result.args.get("limit") or result.args.get("offset")
        ):
            # `limit N offset M` is a pair when one follows the other. After
            # any other step (`limit 3 select a offset 2`, a plugin's
            # `top 2 by x offset 1`) the second reads the rows the first kept.
            self.built.paged_by_step = True
        # `query` itself, which a step may have closed into a stage after
        # changing its projection (`extend`), with the ORDER BY it had.
        if (
            order is not None
            and query.args.get("order") is order
            and not query.args.get("group")
            and query.expressions != projection
        ):
            # Written before the step gave the SELECT another projection: it
            # goes on sorting by the columns of the rows the SELECT reads.
            warn = self._context.warn
            try:
                staging.order_reads_rows(
                    order, query, projection, self.setting("schema"), warn
                )
            except staging.OrderNotKept as lost:
                # `order by 2 select x`: the position is of columns the
                # SELECT no longer has.
                self._lose(lost, *_stages(result))
                if staging.reads_in_order(query):
                    # `order by 2 limit 3 select x`: one SELECT, whose
                    # `limit` keeps rows by the order.
                    self._refuse(lost, f"a step before `{self.word}` reads")
                query.set("order", None)
        if self._lost is not None and any(
            # (An `extend` of a window closes the SELECT it wrote it on.)
            staging.reads_in_order(each)
            for each in (result, *_stages(result)[stages:])
            # (A stage closed before the order was lost read its own.)
            if not any(each is past for past in self._lost_past)
        ):
            self._refuse(self._lost, self.index)
        return result

    # -- stages -----------------------------------------------------------------

    def close_stage(
        self,
        query: exp.Query,
        name: str | None = None,
        ordered: bool = True,
    ) -> exp.Select:
        """Close the query so far into a CTE and return `select * from` it.

        What a step does to read the rows of the steps before it when the
        query cannot take the step as it is (a `where` after a `limit`). The
        CTE is named `name`, or `__tmpN`.

        A stage has no order of its own. When the query was sorted, its
        ORDER BY is written on the SELECT returned, in the names of the
        stage's columns (`staging.order_of_stage`), and taken off the stage
        unless the stage keeps rows by it (a `limit`, a window). A key that
        reads a column the stage does not return cannot be written there:
        the order is lost, and the query is refused (`ERR-ORDER-NOT-KEPT`)
        when a step, or the statement, reads the rows in it; a step that
        sorts them again or ends the order makes no difference of it.

        A random order is not kept: it would be drawn a second time.
        `ordered=False` is for a step that ends the order (a grouping, a
        sort of its own): the SELECT returned reads the stage in no order.
        """
        self._complete_bare_group(query)
        kept = None
        if isinstance(query, exp.Select) and query.args.get("order") is not None:
            self._order_used = self._order_used or staging.uses_its_order(query)
            if ordered:
                try:
                    kept = staging.order_of_stage(query, self.setting("schema"))
                except staging.OrderNotKept as lost:
                    self._lose(lost, query)
            staging.end_order(query)
        staged = self._stage(query, name)
        if kept is not None:
            staged.set("order", staging.read_from(kept, staged))
            self.built.carried = True
        return staged

    @property
    def order_is_lost(self) -> bool:
        """The rows are in an order by a key they no longer have."""
        return self._lost is not None

    def _lose(self, lost: staging.OrderNotKept, *stages: exp.Expr) -> None:
        """The rows are in an order they cannot be sorted by from here on.
        `stages` are closed already: the one that has the order and not a
        key's column, or those before a position stopped counting."""
        lost.at = self.index
        self._lost = lost
        self._lost_past = stages

    def stage_for(self, query: exp.Query, *writes: str) -> exp.Query:
        """`query`, closed into a stage first if a step that writes these
        parts of a SELECT cannot be merged into it (the names and the rule
        are `asql.dialect.staging.STAGE_BEFORE`).

        For a step that finds out what it writes from its operands: a
        `select` with an aggregate in it. A step that sorts or groups
        ("order", "group", "source": `staging.ENDS_ORDER`) ends the order
        the rows had.
        """
        ends_order = bool(staging.ENDS_ORDER.intersection(writes))
        if ends_order:
            self.no_order(query, replaced="order" in writes)
        if staging.stage_before(query, writes):
            query = self.close_stage(query, ordered=not ends_order)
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

    # -- the order of the rows ---------------------------------------------------

    def _refuse(
        self, lost: staging.OrderNotKept, reader: int | str | None
    ) -> t.NoReturn:
        """`ERR-ORDER-NOT-KEPT`: the step at `reader` (None: the statement;
        or as said) reads the rows in an order whose key they lost. The fix is what
        `remedies.of` built from the query and saw compile."""
        steps = self.pipeline.steps
        said = lost.key.copy()
        if not any("joins" in each.definition.writes for each in steps):
            for column in said.find_all(exp.Column):
                column.set("table", None)  # the one table, as it was written
        key = _as_written(said, self.dialect)
        step = steps[lost.at].word if 0 <= lost.at < len(steps) else self.word
        why = lost.why.format(
            step=step,
            key=key,
            part=_as_written(lost.part, self.dialect),
            column=lost.column.name if lost.column is not None else "",
        )
        if lost.staged:
            why = f"`{step}` reads the rows so far as a table, and {why}"
        offered = (
            []
            if getattr(self.dialect, TRIAL, False)
            else remedies.of(
                self._parser.sql,
                steps,
                lost,
                self.compiles,
                lambda node: _as_written(node, self.dialect),
            )
        )
        self.raise_coded(
            dx.ORDER_NOT_KEPT,
            error=ASQLCompilationError,
            key=key,
            step=step,
            reader=reader
            if isinstance(reader, str)
            else "the query returns"
            if reader is None
            else f"`{steps[reader].word}` reads",
            why=why,
            remedy=" ".join(said for said, _ in offered)
            or "Sort by a column the rows have where they are read, by its "
            "name, or take the `order by` out.",
            fixed=[query for _, query in offered],
        )

    def compiles(self, text: str) -> exp.Expr | None:
        """The last statement of `text`, read as this query is being read;
        None when it is refused. For a fix that is offered only when what
        it says to write compiles."""
        trial = type(self.dialect).standing_as(self.dialect)
        setattr(trial, TRIAL, True)
        try:
            trees = trial.parse(text)
        except (ASQLError, ParseError, TokenError):
            return None
        return trees[-1] if trees else None

    def _tables_in_parentheses(self, query: exp.Query) -> None:
        """Warn of each pipeline in parentheses that `query` reads as a
        table (its FROM, a join) and that sorts its rows for nothing."""
        from_ = query.args.get("from_")
        read = [from_, *(query.args.get("joins") or [])] if from_ is not None else []
        for table in (each.this for each in read):
            inner = table.this if isinstance(table, exp.Subquery) else None
            pipeline = inner.meta.get(PIPELINE_META) if inner is not None else None
            order = inner.args.get("order") if isinstance(inner, exp.Select) else None
            if (
                isinstance(pipeline, Pipeline)
                and order is not None
                and not pipeline.order_used
                and not order.find(exp.Rand)
            ):
                warn_order_has_no_effect(
                    self._context,
                    order.expressions[0].this,
                    "a query in parentheses is read as a table, which has no order",
                    "the parentheses",
                )

    def _order_of_another_query(self, given: exp.Select, result: exp.Query) -> None:
        """What becomes of the order of `given`, the rows a step read, when
        the step returned a query of its own making.

        A SELECT that reads `given` from its FROM (a plugin's `select *
        from (given) as w`) has its rows in that order, written on it as on
        the reader of a stage. One that sorts or groups them has its own,
        and a set operation none. Rows the step did not read have no order
        to keep; any other query of `given` would lose the order the user
        wrote, and is refused.
        """
        order = given.args.get("order")
        if order is None and self._lost is None:
            return
        if not isinstance(result, exp.Select):
            end_order_of_sides(result, self._context)
            self.no_order(given)
            return
        # `given` itself, or the copy of it the step put in its FROM.
        read = staging.query_read(result, given)
        if result.args.get("order") is not None or staging.makes_groups(result):
            self.no_order(
                read if read is not None else given,
                replaced=result.args.get("order") is not None,
            )
            return
        if read is None and not any(
            node is given or node == given for node in result.find_all(exp.Select)
        ):
            self._lost = None  # `select 1 as one`: rows the step did not read
            return
        if order is None:
            return  # still lost: the step's rows are the rows it was given
        if read is None:
            # A plugin's mistake, not the query's: said at once.
            self.raise_coded(
                dx.ORDER_NOT_KEPT,
                error=ASQLCompilationError,
                key=_as_written(order.expressions[0].this, self.dialect),
                step=self.word,
                reader=f"`{self.word}` is given",
                why=f"the rows `{self.word}` returns are not the rows it "
                "was given, read from its FROM, so their order is not known",
                remedy="Have the step read the query it is given from its FROM.",
                fixed=[],
            )
        try:
            kept = staging.order_of_stage(read, self.setting("schema"))
        except staging.OrderNotKept as lost:
            self._lose(lost, read)
            kept = None
        self._order_used = self._order_used or staging.uses_its_order(read)
        staging.end_order(read)
        if kept is None:
            return
        kept = staging.read_from(kept, result)
        distinct = result.args.get("distinct")
        if (
            distinct is None
            or distinct.args.get("on")
            or staging.distinct_keeps_order(kept, list(result.expressions))
        ):
            result.set("order", kept)

    # -- what a step reads ---------------------------------------------------------

    def _groups_once(self, query: exp.Query) -> None:
        """Refuse a `group by` after a `select` that has an aggregate, which
        folds the rows into one, beside a column of each of them (`select
        region, sum(amount) group by region`: SQL's clause order for
        `group by region (sum(amount))`)."""
        if not isinstance(query, exp.Select) or query.args.get("group"):
            return
        # (`max(a, b)` is declared an aggregate and is the larger of two
        # values of a row: only what SQL folds rows with is meant here.)
        aggregates = [
            each
            for each in query.expressions
            if staging.has_aggregate(each)
            and each.find(exp.AggFunc, exp.Anonymous) is not None
        ]
        if not aggregates:
            return
        for each in query.expressions:
            column = (
                each if each.is_star else next(staging.rows_own_columns(each), None)
            )
            if column is not None:
                self.raise_coded(
                    dx.SELECT_MIXES_AGGREGATE,
                    error=ASQLCompilationError,
                    aggregate=_as_written(aggregates[0].unalias(), self.dialect),
                    column=_as_written(column, self.dialect),
                )


def _stages(query: exp.Query) -> list[exp.Expr]:
    """The queries of the WITH of `query`, in order."""
    with_ = query.args.get("with_")
    return [each.this for each in with_.expressions] if with_ is not None else []


def _as_written(node: exp.Expr, dialect: t.Any) -> str:
    """`node` as ASQL for a message: a stage's name is not the user's, and
    functions are in lower case, as the docs write them."""
    written = node.copy()
    for column in written.find_all(exp.Column):
        if staging.AUTO_CTE_RE.fullmatch(column.table):
            column.set("table", None)
    return str(written.sql(dialect=dialect, normalize_functions="lower"))


def warn_order_has_no_effect(
    context: Context, key: exp.Expr, ender: str, after: str
) -> None:
    """`WARN-ORDER-HAS-NO-EFFECT` for the `order by` whose first key is
    `key`: `ender` says what ends it, `after` where to write it instead."""
    context.warn(
        dx.ORDER_HAS_NO_EFFECT,
        node=key,
        key=_as_written(key, "asql"),
        ender=ender,
        after=after,
    )


def end_order_of_sides(operation: exp.Expr, context: Context) -> None:
    """Take the ORDER BY off each side of a set operation whose order ends
    at it (`staging.sides_in_no_order`), with a warning when the side
    sorted its rows for nothing."""
    for side in staging.sides_in_no_order(operation):
        order = side.args.get("order") if isinstance(side, exp.Select) else None
        pipeline = side.meta.get(PIPELINE_META)
        if (
            order is not None
            and not staging.uses_its_order(side)
            and not order.find(exp.Rand)
            and not (isinstance(pipeline, Pipeline) and pipeline.order_used)
        ):
            warn_order_has_no_effect(
                context,
                order.expressions[0].this,
                "the rows of a set operation have no order",
                "the set operation",
            )
        staging.end_order(side)
