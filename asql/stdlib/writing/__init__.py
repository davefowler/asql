"""How each step is written back: as ASQL text and as the visual JSON.

A step's registration (`asql/stdlib/pipeline.py`, `steps.py`) names hooks
from here. `asql.core.steps` has the model they work in: a stage, its slots,
and which step a slot is. The hooks take:

- `print(stage, node, w)`: `w` prints an expression as ASQL with `w.sql(x)`.
  It is the ASQL generator, or the one that spells the text the JSON carries.
- `to_json(stage, node, g)`: `g` is the JSON generator. `g.expression(x)` is
  an expression node, `g.text(x)` ASQL text, `g.column_name(c)` and
  `g.alias_name(x)` the spellings a name slot holds.
- `from_json(transform, r)`: `r.name(x)`, `r.alias(x)` and `r.table(x, alias)`
  spell names, `r.expression(node)` an expression node.

A module per kind of step; each exports the keyword arguments of
`plugin.step`, one dict per step.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp


def descending(ordered: exp.Ordered, w: t.Any) -> str:
    """One key of a ranking step: `-col` or `col`."""
    key = w.sql(ordered.this)
    if not ordered.args.get("desc"):
        return str(key)
    # `--x` would start a comment
    return f"-({key})" if key.startswith("-") else f"-{key}"


def entry_name(column: t.Any) -> str:
    """A column entry of the JSON, which is a name or a dict with one."""
    return str(column.get("name", "")) if isinstance(column, dict) else str(column)
