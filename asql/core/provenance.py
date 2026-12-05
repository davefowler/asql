"""What the user wrote, kept on the node it expanded to.

Sugar parses straight to its expansion: `days_since(x)` to `DATEDIFF(...)`,
`name contains 'x'` to `name LIKE '%x%'`. The framework records the written
form on the expansion as an `Origin`, for every function call and word
operator, whichever plugin defined it. The printers that give ASQL back
(SQL → ASQL, the visual editor) read it to spell what was written.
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

Kind = t.Literal["call", "infix", "prefix"]


@dataclass(frozen=True)
class Origin:
    """A written form: `name(args)`, `left name right` or `name operand`."""

    kind: Kind
    name: str
    args: tuple[exp.Expr, ...]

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
        origin = Origin(kind, name.lower(), tuple(a.copy() for a in args))
        # The origin's arguments say how everything below `node` was written,
        # and a printer that spells the origin never looks below it. Left on
        # both, each level of nesting would carry its arguments' origins
        # twice, and `f(f(f(...)))` would double in size with every level.
        for below in node.walk():
            below.meta.pop(ORIGIN_META, None)
        node.meta[ORIGIN_META] = origin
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
