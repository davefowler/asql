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
  spell names, `r.expression(node)` an expression node; `r.text(x)`,
  `r.items(x)`, `r.node(x)` and `r.flag(x)` read a field as text, a list,
  an object or a switch, and refuse a value of another kind
  (`ERR-JSON-WRONG-VALUE`). `r.nothing(x)`: the field is absent or empty
  text (`0` is a value). A reader that needs a value says what it is
  (`r.name(x, "a column")`, `r.expression(x, "a condition")`), and an empty
  one is refused: a step is never written without a part of it, or left out.
  `raise r.wrong(x, "what is read there")` refuses a value the same way.
  Any other exception a reader raises is taken for a defect in it.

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
        # An ascending `-x` would read as `x`, descending.
        return f"({key})" if key.startswith("-") else str(key)
    # `--x` would start a comment
    return f"-({key})" if key.startswith("-") else f"-{key}"


def entry_name(column: t.Any) -> t.Any:
    """A column entry of the JSON, which is a name or a dict with one; for
    `r.name`, which refuses what is not a name."""
    return column.get("name", "") if isinstance(column, dict) else column
