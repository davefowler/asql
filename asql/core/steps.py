"""Stages, and finding the steps that wrote them.

A *stage* is one SELECT, read as the *slots* its clauses fill. Whatever
writes a SELECT back (ASQL text, the visual JSON) walks a stage's slots in
order and asks the registry which step each one is, so a step is written
the way its registration says and no writer knows a step by name.

Which step a slot is:

1. a step registered for the slot with a `recognise` hook that says yes
   (`CROSS JOIN UNNEST(a) AS x(x)` is `explode a as x` by its shape);
2. else the step registered for the slot without one: its owner (`where` for
   the WHERE clause).

A query the ASQL parser read has its pipeline (`asql.core.pipeline`), and
nothing is looked for: each step is written by its own registration, from
the stage that step lowers to by itself.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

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
        # The step this stage is what lowers to by itself, when it is
        # written for a step of a pipeline (its keyword).
        self.step: str | None = None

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
            if key == "joins" or self.is_taken(node)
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

    def written_as(self, keyword: str) -> bool:
        """Whether the stage is what the step `keyword` lowers to."""
        return self.step == keyword.upper()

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


def lines(written: str | t.Sequence[str] | None) -> list[str]:
    """A `print` hook's result as lines."""
    if written is None:
        return []
    return [written] if isinstance(written, str) else list(written)
