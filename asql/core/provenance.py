"""What the user wrote, kept on the node it expanded to.

Sugar parses straight to its expansion: `days_since(x)` to `DATEDIFF(...)`,
`name contains 'x'` to `name LIKE '%x%'`. The framework records the written
form on the expansion as an `Origin`, for every function call and word
operator, whichever plugin defined it. The printers that give ASQL back
(SQL → ASQL, the visual editor) read it to spell what was written.

A pipeline step is recorded the same way, as a `StepOrigin` on each clause
it filled (`asql.core.steps` says which those are): `sample 5` is an ORDER BY
and a LIMIT that both say they were written as one `sample` step.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

ORIGIN_META = "asql_origin"

# On a statement: the source text of every `def` in scope for it, so a printer
# that spells calls back can emit the definitions they need.
DEFINITIONS_META = "asql_definitions"

# On a statement: the `SET` statements in effect for it, in order, each as
# (number of `def`s read before it, its source text). They are not SQL and
# leave no node, yet a printer has to give them back for the statement to
# mean the same.
SETTINGS_META = "asql_settings"

# On a statement the ASQL parser read: the keywords of the steps that ran
# for it and are not the language's own (a plugin's), in order. A writer
# checks what it wrote against the statement when there are any: such a step
# may have changed the query in a way nothing else records.
STATEMENT_META = "asql_statement"

Kind = t.Literal["call", "infix", "prefix"]


@dataclass(frozen=True)
class Origin:
    """A written form: `name(args)`, `left name right` or `name operand`."""

    kind: Kind
    name: str
    args: tuple[exp.Expr, ...]

    def __deepcopy__(self, memo: dict[int, t.Any]) -> Origin:
        """A copied node shares its origin: an origin is never changed.

        The arguments kept here are copies of nodes that carry origins of
        their own, as the live nodes do. Were copying a node to copy its
        origin too, each level of `f(f(f(x)))` would hold the levels below
        twice over (once live, once in the arguments), and again inside each
        of those: the tree would double with every level of nesting.
        """
        return self

    def spell(self, sql: t.Callable[[exp.Expr], str]) -> str:
        """The ASQL text, given a printer for the arguments."""
        written = [sql(arg) for arg in self.args]
        if self.kind == "call":
            return f"{self.name}({', '.join(written)})"
        if self.kind == "infix":
            return f"{written[0]} {self.name} {written[1]}"
        return f"{self.name} {written[0]}"


def remember(
    node: exp.Expr, kind: Kind, name: str, args: t.Sequence[t.Any]
) -> exp.Expr:
    """Record on `node` that it was written as `kind` / `name` / `args`.

    Only when every argument is a plain expression (not a keyword argument).
    An origin the node already has is replaced: the outermost call is what
    was written (`def f(x) = month(x)` used as `f(d)` builds the node of
    `month(d)`, and was written `f(d)`).
    """
    if all(isinstance(arg, exp.Expr) for arg in args):
        node.meta[ORIGIN_META] = Origin(
            kind, name.lower(), tuple(a.copy() for a in args)
        )
    return node


def remember_call(name: str, args: t.Sequence[t.Any], node: exp.Expr) -> exp.Expr:
    """Tag `node` as the expansion of `name(*args)`."""
    return remember(node, "call", name, args)


def origin_of(node: exp.Expr, kind: Kind | None = None) -> Origin | None:
    """The node's origin, optionally only if it is of `kind`."""
    origin = node.meta.get(ORIGIN_META)
    if isinstance(origin, Origin) and (kind is None or origin.kind == kind):
        return origin
    return None


# On a clause node (Where, Order, Join, ...): the step that put it there.
STEP_META = "asql_step"

# On a Select: the step that set its projection, which has no node of its own.
PROJECTION_STEP_META = "asql_projection_step"


@dataclass(frozen=True, eq=False)
class StepOrigin:
    """A pipeline step as written, kept on every clause it filled.

    - `keyword`: the step, as the registry names it (`SAMPLE`).
    - `text`: the step's source text (`sample 5`), or None where the text
      alone would not say what the step did: it came out of a `def`'s body,
      or its operands call a `def` of the query.
    - `slots`: the parts of the stage it filled (see `asql.core.steps.SLOTS`).
    - `whole`: the text says all the step did: it filled only parts that
      were empty. A step that added to a clause another step wrote (`where
      a` then `where b` is one WHERE) is not its text alone.
    - `args`: the operands read for a step registered with a `shape`
      (`asql.core.shapes`), by name, as copies.
    - `shared`: the slots among `slots` that held something before the
      step: there the clause is this step's and another's.
    - `closed`: the step closed the stage it was given into a CTE itself
      and filled the SELECT that reads it, so its text stands where that
      stage ends.
    """

    keyword: str
    text: str | None
    slots: tuple[str, ...]
    whole: bool
    args: t.Mapping[str, t.Any] | None = None
    shared: frozenset[str] = frozenset()
    closed: bool = False

    def __deepcopy__(self, memo: dict[int, t.Any]) -> StepOrigin:
        """A copied clause shares its origin, as a copied call does."""
        return self
