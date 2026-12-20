"""A pipeline: what the parser reads, before any of it is SQL.

    from orders where amount > 10 group by region (sum(amount) as total) limit 5

is a source and three steps. Each step is its registration (`StepDef`), the
operands its `parse` half read (sqlglot expressions, in a small record of the
step's own), and where it was written. Nothing here is a SELECT: a pipeline is
*lowered* to one (`asql.dialect.lowering`), by running each step's `apply`
half over the stage built so far, with the whole pipeline in view.

The pipeline a query was lowered from rides on that query
(`PIPELINE_META`), for whoever writes the query back.
"""

from __future__ import annotations

import dataclasses
import typing as t
from dataclasses import dataclass, field

from sqlglot import exp

if t.TYPE_CHECKING:
    from sqlglot.tokens import Token

    from asql.core.hooks import StepDef


@dataclass(eq=False)
class Call:
    """A step `def` called in a pipeline: the steps of its body say they
    came from this call, which is what was written."""

    name: str
    text: str


@dataclass(eq=False)
class Step:
    """One step of a pipeline, as parsed.

    - `definition`: its registration.
    - `operands`: what its `parse` half returned.
    - `word`: its keyword as written, lowercased (`&?`, `left`).
    - `text`: the step as written, its tokens a space apart.
    - `at`: the token of its keyword, and `after` the token that followed
      the step (None at the end of the text): where a refusal made while
      lowering points.
    - `call`: the step `def` call whose body it is part of, if any.
    - `comments`: comments of the step that are on none of its operands
      (on the clause a step found in SQL was).
    """

    definition: StepDef
    operands: t.Any
    word: str
    text: str
    at: Token | None = None
    after: Token | None = None
    call: Call | None = None
    comments: tuple[str, ...] = ()

    @property
    def keyword(self) -> str:
        return self.definition.keyword

    def said(self) -> list[str]:
        """The comments written on the step, in the order written. A step
        the parser read has them from its tokens, wherever in it they were
        (after a `(` or a `,`, which no node stands for); one found in a
        query has those on its nodes, after those of its clause."""
        if self.at is not None:
            return [text for c in self.comments if (text := c.strip())]
        return comments_in(self.nodes(), self.comments)

    def nodes(self) -> t.Iterator[exp.Expr]:
        """Every expression among the operands."""
        yield from _nodes(self.operands)

    def __deepcopy__(self, memo: dict[int, t.Any]) -> Step:
        return self


def comments_in(nodes: t.Iterable[exp.Expr], own: t.Iterable[str] = ()) -> list[str]:
    """The comments written on `nodes` and anywhere inside them, after
    those in `own`, in the order written: a comment follows what it is on."""
    found = [text for c in own if (text := c.strip())]

    def collect(node: exp.Expr) -> None:
        for inner in node.iter_expressions():
            collect(inner)
        found.extend(text for c in node.comments or () if (text := c.strip()))

    for node in nodes:
        collect(node)
    return found


def _nodes(value: t.Any) -> t.Iterator[exp.Expr]:
    if isinstance(value, exp.Expr):
        yield value
    elif isinstance(value, t.Mapping):
        for each in value.values():
            yield from _nodes(each)
    elif isinstance(value, (list, tuple)):
        for each in value:
            yield from _nodes(each)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for each in dataclasses.fields(value):
            yield from _nodes(getattr(value, each.name))
    elif hasattr(value, "__dict__"):
        yield from _nodes(vars(value))


# On the query a pipeline was lowered to (and on the CTE of a `stash as`
# that a new `from` follows): its `Pipeline`.
PIPELINE_META = "asql_pipeline"


@dataclass(eq=False)
class Pipeline:
    """A source and the steps that follow it.

    - `source`: what the steps read: `select * from <table>` for a pipeline
      that starts at `from`, else the SQL query the steps follow.
    - `steps`: in the order written.
    - `from_first`: it starts at `from`.
    - `with_`: the WITH clause written before its `from`, if any. (A set
      operation written after a WITH has a pipeline that says only this:
      its `source` is the operation itself.)
    - `before`: the pipeline that ended in a `stash as` before this one's
      `from`, if any: this one can read what that one stashed.
    - `stashed`: said by its lowering: it ends as the rows a `stash as`
      named, so a `from` after it starts another pipeline.
    - `order_used`: said by its lowering: a step of it read its rows in
      the order they end in (a `limit`, a window, a `distinct on`).
    """

    source: exp.Query
    steps: list[Step] = field(default_factory=list)
    from_first: bool = True
    with_: exp.With | None = None
    before: Pipeline | None = None
    stashed: bool = False
    order_used: bool = False

    def sources(self) -> set[str]:
        """The names a column of the rows so far can be qualified with: the
        tables, aliases and stages named by the source and the steps read so
        far, lowercased."""
        names: set[str] = set()
        for node in [self.source, *(n for step in self.steps for n in step.nodes())]:
            for table in node.find_all(exp.Table):
                names.update(part.name.lower() for part in table.parts)
                names.add(table.alias_or_name.lower())
            for aliased in node.find_all(exp.Subquery, exp.CTE, exp.TableAlias):
                names.add(aliased.alias_or_name.lower())
            if isinstance(node, exp.Identifier):
                names.add(node.name.lower())
        return names

    def __deepcopy__(self, memo: dict[int, t.Any]) -> Pipeline:
        return self
