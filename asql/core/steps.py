"""Stages, and finding the steps that wrote them.

The parser merges steps into SELECTs: `where a order by b limit 5` is one
SELECT with three clauses filled. A *stage* is one such SELECT, read as the
*slots* its steps filled. Everything that writes a query back (ASQL text, the
visual JSON) walks a stage's slots in order and asks the registry which step
each one is, so a step is written the way its registration says and no writer
knows a step by name.

Which step a slot is:

1. the step whose `StepOrigin` the slot carries (the parser records one on
   whatever a step fills), when that step still recognises what is there;
2. else a step registered for the slot with a `recognise` hook that says yes
   (SQL read from another dialect carries no origin: `CROSS JOIN UNNEST(a)
   AS x(x)` is `explode a as x` by its shape);
3. else the step registered for the slot without one: its owner (`where` for
   the WHERE clause).

A step with an origin and no `print` hook is written as the text it was
parsed from, when that text is all it did (`StepOrigin.whole`); otherwise
`StepNotWritten` is raised, for the writer to report.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.provenance import PROJECTION_STEP_META, STEP_META, StepOrigin

if t.TYPE_CHECKING:
    from asql.core.hooks import StepDef
    from asql.core.plugin import Registry

# Order.meta key: the `order by` was written before a step that set the
# projection of the same SELECT (`order by created_at select amount as
# created_at`), so its names are columns of the rows read, never the aliases.
# Such an ordering is written back before the projection.
ORDER_BEFORE_PROJECTION = "asql_order_before_projection"

# The parts of a stage, in the order they are written back. `sample` and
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


class StepNotWritten(Exception):
    """A step with no `print` hook whose written text cannot stand for it."""

    def __init__(self, origin: StepOrigin, why: str) -> None:
        super().__init__(f"{origin.keyword.lower()}: {why}")
        self.origin = origin
        self.why = why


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

    def pieces(self) -> list[tuple[str, exp.Expr]]:
        """Every filled slot with its node, in the order they are written."""
        order = list(SLOTS)
        if self.ordered_before_projection():
            order.remove("order")
            order.insert(order.index("group"), "order")
        return [(slot, node) for slot in order for node in self._nodes[slot]]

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

    def ordered_before_projection(self) -> bool:
        """The ORDER BY was written before the step that set the projection,
        and is written back before it."""
        ordering = self._nodes["order"]
        return bool(ordering and ordering[0].meta.get(ORDER_BEFORE_PROJECTION))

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
        """Whether `slot` was filled by the step `keyword`."""
        origin = self.origin(slot)
        return origin is not None and origin.keyword == keyword.upper()

    # -- which step ---------------------------------------------------------

    def steps_for(self, slot: str, node: exp.Expr) -> t.Iterator[StepDef]:
        """The steps `node` in `slot` may be, most specific first."""
        registry = self.registry
        origin = self.origin(slot, node)
        written = registry.steps.get(origin.keyword) if origin else None
        if written is not None and _is_found(written, self, slot, node, True):
            yield written
        for step in registry.steps_at(slot):
            if step is not written and _is_found(step, self, slot, node, False):
                yield step

    def unwritten(self, slot: str, node: exp.Expr) -> StepOrigin | None:
        """The origin of `node` when its step says nowhere how it is written
        (no `print` hook, no `to_json`): `replay` writes such a step."""
        origin = self.origin(slot, node)
        if origin is None:
            return None
        step = self.registry.steps.get(origin.keyword)
        return origin if step is None or not step.written else None

    def replay(self, origin: StepOrigin, w: t.Any) -> str:
        """The step as it was written, standing for every slot it filled;
        those are taken. For a step with a `shape` that is its operands as
        `w` prints them, else the text it was parsed from.

        `StepNotWritten` when what was written is not all the step did, or
        is not all that is there now.
        """
        name = origin.keyword.lower()
        step = self.registry.steps.get(origin.keyword)
        shape = step.shape if step is not None else None
        if origin.args is None or shape is None:
            shape = None
            if origin.text is None:
                raise StepNotWritten(
                    origin, f"`{name}` came out of a `def`, so there is no text of it"
                )
        if not origin.whole:
            raise StepNotWritten(
                origin,
                f"`{name}` added to what another step wrote, so what was "
                "written for it alone would not say the same",
            )
        for slot in origin.slots:
            nodes = [n for n in self._nodes[slot] if self.origin(slot, n) is origin]
            if not nodes or (slot not in _LISTS and len(self._nodes[slot]) != 1):
                raise StepNotWritten(
                    origin,
                    f"a later step changed the {_SLOT_NAMES.get(slot, slot)} "
                    f"`{name}` wrote",
                )
            for node in nodes:
                self.take_node(node)
        if shape is not None and origin.args is not None:
            return shape.spell(name, shape.texts(origin.args, w))
        return t.cast(str, origin.text)


_SLOT_NAMES = {
    "expressions": "select list",
    "order": "ordering",
    "joins": "join",
    "group": "grouping",
}


def _is_found(
    step: StepDef, stage: Stage, slot: str, node: exp.Expr, written: bool
) -> bool:
    """Whether `step` may be what `node` in `slot` is. `written`: the node's
    origin names the step, which then need not be registered for a slot
    (`left join` writes a join as `join` does); one registered for other
    slots only filled this one in passing, and does not write it."""
    if step.recognise is not None:
        return bool(step.recognise(stage, node))
    return slot in step.slots or (written and not step.slots)


# -- recording, as a query is parsed ------------------------------------------

Snapshot = dict[str, tuple[int, ...]]


def snapshot(query: exp.Expr) -> Snapshot:
    """What fills each slot of `query` now, to compare after a step ran."""
    if not isinstance(query, exp.Select):
        return {}
    taken = {
        slot: tuple(id(node) for node in nodes)
        for slot, nodes in slot_nodes(query).items()
    }
    if taken["expressions"]:
        taken["expressions"] = tuple(id(e) for e in query.expressions)
    return taken


def record_step(
    keyword: str,
    text: str | None,
    query: exp.Expr,
    before: Snapshot,
    result: exp.Expr | None,
    args: t.Mapping[str, t.Any] | None = None,
) -> None:
    """Put a `StepOrigin` on every slot the step `keyword` filled.

    `query` is what the step was given and `before` its `snapshot`;
    `result` is what the step returned. A step that closed the stage itself
    returns a new SELECT: what it filled is then in both.
    `args` are the operands of a step read by its `shape`.
    """
    filled: list[tuple[exp.Expr, str, list[exp.Expr]]] = []
    whole = result is query or _reads_stage_of(result, query)
    if isinstance(query, exp.Select) and before:
        now = slot_nodes(query)
        after = snapshot(query)
        for slot in SLOTS:
            if after[slot] == before[slot]:
                continue
            if slot in _LISTS:
                fresh = [n for n in now[slot] if id(n) not in before[slot]]
                whole = whole and set(before[slot]) <= set(after[slot])
            else:
                fresh = now[slot]
                whole = whole and not before[slot]
            if fresh:
                filled.append((query, slot, fresh))
            else:
                whole = False  # it emptied a slot: no clause is left to say so
    if result is not query and isinstance(result, exp.Select):
        filled += [
            (result, slot, nodes) for slot, nodes in slot_nodes(result).items() if nodes
        ]
    if not filled:
        return
    slots = tuple(dict.fromkeys(slot for _, slot, _ in filled))
    origin = StepOrigin(keyword, text, slots, whole, args)
    for select, slot, nodes in filled:
        if slot == "expressions":
            select.meta[PROJECTION_STEP_META] = origin
            continue
        for node in nodes:
            node.meta[STEP_META] = origin


def _reads_stage_of(result: exp.Expr | None, query: exp.Expr) -> bool:
    """`result` is `select * from <stage>` and nothing more, the stage being
    `query` closed into a CTE: the step closed its own stage."""
    if not isinstance(result, exp.Select) or any(slot_nodes(result).values()):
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
