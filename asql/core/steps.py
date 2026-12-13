"""Stages, and finding the steps that wrote them.

The parser merges steps into SELECTs: `where a order by b limit 5` is one
SELECT with three clauses filled. A *stage* is one such SELECT, read as the
*slots* its steps filled. Everything that writes a query back (ASQL text, the
visual JSON) walks a stage's slots in order and asks the registry which step
each one is, so a step is written the way its registration says and no writer
knows a step by name.

Which step a slot is, for a tree that is not being written from its record
(SQL read from another dialect, or a tree changed since it was parsed):

1. a step registered for the slot with a `recognise` hook that says yes
   (`CROSS JOIN UNNEST(a) AS x(x)` is `explode a as x` by its shape);
2. else the step registered for the slot without one: its owner (`where` for
   the WHERE clause).

A tree the ASQL parser read, and nothing changed since, is written from the
record the parser kept (`asql.core.provenance.Pipeline`): its steps in the
order they were written, each as its text, or by its own hook where the
clauses it filled are its alone (`Stage.written_by`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.provenance import PROJECTION_STEP_META, STEP_META, StepOrigin

if t.TYPE_CHECKING:
    from asql.core.hooks import StepDef
    from asql.core.plugin import Registry

# The parts of a stage, in the order they are written back (a writer may
# give a stage another order: `Stage.slot_order`). `sample` and
# `pivots` sit on the FROM source and `joins` holds the source's joins and the
# SELECT's; `expressions` is the projection when it is more than a plain `*`;
# the rest are the SELECT's clauses under sqlglot's names.
SLOTS: tuple[str, ...] = (
    "sample",
    "pivots",
    "joins",
    "where",
    "group",
    "having",
    "expressions",
    "distinct",
    "qualify",
    "order",
    "limit",
    "offset",
)
# Slots that hold several nodes, each a step of its own.
_LISTS = frozenset({"pivots", "joins"})
# Slots on the FROM source: a step found there may change what the source is.
SOURCE_SLOTS = frozenset({"sample", "pivots"})
# The stage's name, when it is the body of a CTE: `stash as name`.
NAME_SLOT = "name"
# The transform type of the visual JSON that is ASQL text as it is: what a
# step without a transform of its own is carried as. No step reads it.
RAW_TRANSFORM = "raw"


def _plain_star(select: exp.Expr) -> bool:
    expressions = select.expressions
    return (
        len(expressions) == 1
        and isinstance(expressions[0], exp.Star)
        and not any(expressions[0].args.values())
    )


def _source(select: exp.Expr) -> exp.Expr | None:
    from_ = select.args.get("from_")
    return from_.this if from_ is not None else None


def slot_nodes(select: exp.Expr) -> dict[str, list[exp.Expr]]:
    """The nodes in each slot of `select`; an empty slot has none.

    The projection has no node of its own: its slot holds the SELECT.
    """
    source = _source(select)
    found: dict[str, list[exp.Expr]] = {slot: [] for slot in SLOTS}
    if isinstance(source, exp.Table) and source.args.get("sample"):
        found["sample"] = [source.args["sample"]]
    if isinstance(source, (exp.Table, exp.Subquery)):
        found["pivots"] = list(source.args.get("pivots") or [])
    if isinstance(source, exp.Table):
        found["joins"] = list(source.args.get("joins") or [])
    found["joins"] += list(select.args.get("joins") or [])
    for slot in SLOTS:
        if slot in ("sample", "pivots", "joins", "expressions"):
            continue
        node = select.args.get(slot)
        if node is not None:
            found[slot] = [node]
    if select.expressions and not _plain_star(select):
        found["expressions"] = [select]
    return found


class Stage:
    """One SELECT of a pipeline, as the slots its steps filled.

    A hook is handed the stage and the node of the slot it is asked about. It
    reads the rest of the SELECT through `stage.select`, and `take`s every
    other slot it writes as part of the same step (`sample 5` is found at
    the ORDER BY and takes the LIMIT), so no other step writes that too.

    - `name`: the CTE this SELECT is the body of, if any;
    - `known`: the CTEs defined before it in the statement;
    - `source`: the FROM source. A hook on a source slot may replace it
      (a pivot over a subquery unfolds to the table inside).
    """

    def __init__(
        self,
        select: exp.Select,
        registry: Registry,
        name: str | None = None,
        known: frozenset[str] = frozenset(),
    ) -> None:
        self.select = select
        self.registry = registry
        self.name = name
        self.known = known
        self.source: exp.Expr | None = _source(select)
        self._nodes = slot_nodes(select)
        self._taken: set[int] = set()
        # What the hooks running now took: the nodes a writer's comments
        # are collected from.
        self.touched: list[exp.Expr] = []
        # The stage is written from the record of its pipeline: what a
        # clause says of the step that wrote it holds.
        self.recorded = False

    def pieces(self) -> list[tuple[str, exp.Expr]]:
        """Every filled slot with its node, in the order they are written."""
        return [
            (slot, node) for slot in self.slot_order() for node in self._nodes[slot]
        ]

    def slot_order(self) -> list[str]:
        """The slots in the order this stage's are written: `SLOTS`. Where
        the steps of a language fill a SELECT in another order, its writers
        make their stages of a subclass that says so
        (`asql.dialect.staging.PipelineStage`)."""
        return list(SLOTS)

    def get(self, slot: str) -> t.Any:
        """The node in `slot` if no step has written it yet, else None. (The
        first, for a slot of several.)"""
        for node in self._nodes[slot]:
            if id(node) not in self._taken:
                return node
        return None

    def filled(self, slot: str) -> bool:
        """Whether `slot` holds anything, written already or not."""
        return bool(self._nodes[slot])

    def take(self, slot: str) -> t.Any:
        """`get(slot)`, now written by the step that asks."""
        node = self.get(slot)
        if node is not None:
            self.take_node(node)
        return node

    def take_node(self, node: exp.Expr) -> None:
        self._taken.add(id(node))
        self.touched.extend(
            node.expressions if isinstance(node, exp.Select) else [node]
        )

    def release(self, node: exp.Expr) -> None:
        """Undo `take_node`: no step writes `node` after all."""
        self._taken.discard(id(node))

    def is_taken(self, node: exp.Expr) -> bool:
        return id(node) in self._taken

    def source_left(self) -> exp.Expr | None:
        """The FROM source without its joins, and without the sample or
        pivot a step took from it. What no step took stays on it."""
        source = self.source
        if not isinstance(source, (exp.Table, exp.Subquery)):
            return source
        on_source = {
            key: nodes if isinstance(nodes, list) else [nodes]
            for key in ("joins", "pivots", "sample")
            if (nodes := source.args.get(key))
        }
        # Its joins are steps of the stage, each written as one.
        gone = [
            node
            for key, nodes in on_source.items()
            for node in nodes
            if key == "joins"
            or self.is_taken(node)
            # A step of the record wrote it, and is written for it.
            or (self.recorded and node.meta.get(STEP_META) is not None)
        ]
        if not gone:
            return source
        left = source.copy()
        for key, nodes in on_source.items():
            kept = [i for i, node in enumerate(nodes) if node not in gone]
            if key == "sample":
                left.set(key, left.args[key] if kept else None)
            else:
                left.set(key, [left.args[key][i] for i in kept] or None)
        return left

    def origin(self, slot: str, node: exp.Expr | None = None) -> StepOrigin | None:
        """The step that filled `slot` (that put `node` there), as parsed."""
        if node is None:
            nodes = self._nodes[slot]
            node = nodes[0] if nodes else None
        if node is None:
            return None
        key = PROJECTION_STEP_META if slot == "expressions" else STEP_META
        origin = node.meta.get(key)
        return origin if isinstance(origin, StepOrigin) else None

    def written_as(self, slot: str, keyword: str) -> bool:
        """Whether `slot` was filled by the step `keyword`, and by it alone,
        in a stage that is written from its record."""
        origin = self.origin(slot)
        return (
            self.recorded
            and origin is not None
            and origin.whole
            and origin.keyword == keyword.upper()
        )

    def written_by(self, origin: StepOrigin) -> list[tuple[str, exp.Expr]]:
        """The filled slots that point back to the step `origin`."""
        return [
            (slot, node)
            for slot, node in self.pieces()
            if self.origin(slot, node) is origin
        ]

    # -- which step ---------------------------------------------------------

    def steps_for(self, slot: str, node: exp.Expr) -> t.Iterator[StepDef]:
        """The steps `node` in `slot` may be, most specific first."""
        for step in self.registry.steps_at(slot):
            if self.is_step(step, slot, node):
                yield step

    def is_step(self, step: StepDef, slot: str, node: exp.Expr) -> bool:
        """Whether `step` says `node`, in `slot`, is its own."""
        if step.recognise is not None:
            hook = self.registry.hook(step).of("`recognise` hook")
            return bool(hook.call(step.recognise, self, node))
        return slot in step.slots or not step.slots


# -- recording, as a query is parsed ------------------------------------------

# For each slot, every node in it: the node (by id), what it holds (a step
# may change a clause in place) and the step it points back to.
Snapshot = dict[str, tuple[tuple[int, int, StepOrigin | None], ...]]


def snapshot(query: exp.Expr) -> Snapshot:
    """What fills each slot of `query` now, to compare after a step ran."""
    if not isinstance(query, exp.Select):
        return {}
    taken: Snapshot = {
        slot: tuple((id(node), hash(node), node.meta.get(STEP_META)) for node in nodes)
        for slot, nodes in slot_nodes(query).items()
    }
    if taken["expressions"]:
        wrote = query.meta.get(PROJECTION_STEP_META)
        taken["expressions"] = tuple((id(e), hash(e), wrote) for e in query.expressions)
    return taken


def record_step(
    origin: StepOrigin,
    query: exp.Expr,
    before: Snapshot,
    result: exp.Expr | None,
    alone: bool = True,
) -> None:
    """Point every slot the step `origin` filled back to it.

    `query` is what the step was given and `before` its `snapshot`;
    `result` is what the step returned. A step that closed the stage itself
    returns a new SELECT: what it filled is then in both. `alone` is False
    for a step out of a `def`'s body: the call is the origin of all of them.
    """
    filled: list[tuple[exp.Expr, str, list[exp.Expr]]] = []
    closes = result is not query and _reads_stage_of(result, query)
    origin.rebuilt = result is not query and not closes
    whole = alone and (result is query or closes)
    touched = False  # the step changed the SELECT it was given
    if isinstance(query, exp.Select) and before:
        now = slot_nodes(query)
        after = snapshot(query)
        for slot in SLOTS:
            if after[slot] == before[slot]:
                continue
            touched = True
            for _, _, wrote in set(before[slot]) - set(after[slot]):
                # What another step wrote is now this one's too.
                if wrote is not None and wrote is not origin:
                    wrote.taken_by = [*wrote.taken_by, origin]
            if slot in _LISTS:
                kept = {(at, holds) for at, holds, _ in before[slot]}
                fresh = [n for n in now[slot] if (id(n), hash(n)) not in kept]
                whole = whole and set(before[slot]) <= set(after[slot])
            else:
                fresh = now[slot]
                whole = whole and not before[slot]
            if fresh:
                filled.append((query, slot, fresh))
            else:
                whole = False  # it emptied a slot: no clause is left to say so
    beyond: list[tuple[exp.Expr, str, list[exp.Expr]]] = []
    if result is not query and isinstance(result, exp.Select):
        beyond = [
            (result, slot, nodes) for slot, nodes in slot_nodes(result).items() if nodes
        ]
    # Written on both sides of a stage it closed: no one place for its text.
    origin.whole = whole and not (touched and beyond)
    for select, slot, nodes in filled + beyond:
        key = PROJECTION_STEP_META if slot == "expressions" else STEP_META
        for node in [select] if slot == "expressions" else nodes:
            if node.meta.get(key) is not origin:
                node.meta[key] = origin
                origin.marked += 1


def _reads_stage_of(result: exp.Expr | None, query: exp.Expr) -> bool:
    """`result` reads the stage `query` was closed into, and nothing else:
    the step closed its own stage."""
    if not isinstance(result, exp.Select):
        return False
    with_ = result.args.get("with_")
    source = _source(result)
    return bool(
        with_
        and with_.expressions
        and with_.expressions[-1].this is query
        and isinstance(source, exp.Table)
        and source.name == with_.expressions[-1].alias
    )


def lines(written: str | t.Sequence[str] | None) -> list[str]:
    """A `print` hook's result as lines."""
    if written is None:
        return []
    return [written] if isinstance(written, str) else list(written)
