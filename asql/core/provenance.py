"""What the user wrote, kept on the node it expanded to.

A function such as `days_since(x)` parses straight to its expansion
(`DATEDIFF(...)`). The written call is recorded in the node's `meta` so the
paths that print ASQL back (SQL → ASQL, the visual editor) can spell the call
instead of the expansion.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

# (name, [argument nodes]) of the function call a node was built from.
CALL_META = "asql_call"

# On a statement: the source text of every `def` in scope for it, so a printer
# that spells calls back can emit the definitions they need.
DEFINITIONS_META = "asql_definitions"


def remember_call(name: str, args: list[t.Any], node: exp.Expr) -> exp.Expr:
    """Tag `node` as the expansion of `name(*args)` (plain-expression args only)."""
    if all(isinstance(a, exp.Expr) for a in args):
        node.meta.setdefault(CALL_META, (name.lower(), [a.copy() for a in args]))
    return node
