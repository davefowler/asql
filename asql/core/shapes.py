"""A step described once: how it is parsed, printed and kept in the visual JSON.

Most steps are a keyword followed by words and operands in a fixed order:

    top 5 by -revenue                 "<n:number> by <key:ordered>"
    bucket price into 10 as band      "<value:expression> into <n:number> [as <name:name>]"

`plugin.step("top", shape="<n:number> by <key:ordered>")` reads that for the
step: the function it decorates is called with the operands by name
(`top(p, query, n, key)`) and only builds the query. What was written is kept
on the query (`StepOrigin.args`), so the step prints back as written and goes
into the visual JSON as a transform of its own, `{"type": "top", "n": "5",
"key": "-revenue"}`, which reads back.

A shape is words, operands `<name:kind>` and optional groups `[...]`, each
group starting with a word. The kinds (`expressions` is the standard
library's, `asql/stdlib/shapes.py`: its `as` is ASQL's):

    expression    one expression                 amount * 2
    expressions   expressions with aliases       amount * 2 as double, tax
    column        a column                       region
    columns       columns                        region, city
    ordered       a sort key                     -revenue
    ordering      sort keys                      -revenue, id
    number        a number                       5
    name          a name                         band
"""

from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass

from sqlglot import exp


@dataclass(frozen=True)
class Kind:
    """One kind of operand: how it is read, and what to call it when it is
    missing. `several`: a comma-separated list of them."""

    read: t.Callable[[t.Any], t.Any]
    what: str
    several: bool = False


KINDS: dict[str, Kind] = {
    "expression": Kind(lambda p: p._parse_assignment(), "an expression"),
    "column": Kind(lambda p: p._parse_column(), "a column"),
    "columns": Kind(lambda p: p._parse_column(), "one or more columns", several=True),
    "ordered": Kind(lambda p: p._parse_ordered(), "a column to order by"),
    "ordering": Kind(
        lambda p: p._parse_ordered(), "one or more columns to order by", several=True
    ),
    "number": Kind(lambda p: p._parse_number(), "a number"),
    "name": Kind(lambda p: p._parse_id_var(), "a name"),
}


@dataclass(frozen=True)
class Operand:
    name: str
    kind: str


@dataclass(frozen=True)
class Optional:
    parts: tuple[str | Operand, ...]


def kind(name: str, read: t.Callable[[t.Any], t.Any], what: str, several: bool) -> None:
    """Add a kind of operand. The language's own are added by its standard
    library (`asql/stdlib/shapes.py`): what an operand is written as is
    syntax, and this module has none."""
    KINDS[name] = Kind(read, what, several)


Part = str | Operand | Optional

_TOKEN = re.compile(r"\[|\]|<[^<>\s]+>|[^\s\[\]<>]+")
_OPERAND = re.compile(r"<([A-Za-z_][A-Za-z0-9_]*):([a-z]+)>")


class Shape:
    """A step's operands and the words between them, after its keyword."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.parts: tuple[Part, ...] = tuple(self._read(text))
        names = [operand.name for operand in self.operands]
        repeated = {name for name in names if names.count(name) > 1}
        if repeated:
            raise ValueError(f"shape {text!r} names {sorted(repeated)} twice")

    @staticmethod
    def _read(text: str) -> t.Iterator[Part]:
        group: list[str | Operand] | None = None
        for token in _TOKEN.findall(text):
            part: str | Operand
            if token == "[":
                if group is not None:
                    raise ValueError(f"shape {text!r}: a `[` inside a `[...]`")
                group = []
                continue
            if token == "]":
                if not group or not isinstance(group[0], str):
                    raise ValueError(
                        f"shape {text!r}: an optional `[...]` starts with a word"
                    )
                yield Optional(tuple(group))
                group = None
                continue
            if token.startswith("<"):
                found = _OPERAND.fullmatch(token)
                if found is None or found[2] not in KINDS:
                    raise ValueError(
                        f"shape {text!r}: {token} is not `<name:kind>` with a "
                        f"kind of {', '.join(KINDS)}"
                    )
                part = Operand(found[1], found[2])
            else:
                part = token.lower()
            if group is None:
                yield part
            else:
                group.append(part)
        if group is not None:
            raise ValueError(f"shape {text!r}: a `[` is never closed")

    @property
    def operands(self) -> list[Operand]:
        found: list[Operand] = []
        for part in self.parts:
            inner = part.parts if isinstance(part, Optional) else (part,)
            found += [each for each in inner if isinstance(each, Operand)]
        return found

    # -- parsing ------------------------------------------------------------

    def read(self, p: t.Any, keyword: str) -> dict[str, t.Any]:
        """Consume the step's tokens after its keyword: operand name → what
        was read (a node, or a list of them), None for one left out."""
        read: dict[str, t.Any] = {operand.name: None for operand in self.operands}
        written = [keyword.lower()]
        for part in self.parts:
            if isinstance(part, Optional):
                if p._match_text_seq(t.cast(str, part.parts[0]).upper()):
                    written.append(t.cast(str, part.parts[0]))
                    self._read_parts(p, part.parts[1:], read, written)
            else:
                self._read_parts(p, (part,), read, written)
        return read

    @staticmethod
    def _read_parts(
        p: t.Any,
        parts: t.Sequence[str | Operand],
        read: dict[str, t.Any],
        written: list[str],
    ) -> None:
        for part in parts:
            after = " ".join(written)
            if isinstance(part, str):
                p.expect_word(part, after=after)
                written.append(part)
                continue
            kind = KINDS[part.kind]
            if kind.several:
                value: t.Any = [v for v in p._parse_csv(lambda k=kind: k.read(p)) if v]
            else:
                value = kind.read(p)
            read[part.name] = p.expect(value or None, kind.what, after=after)
            written.append(f"<{part.name}>")

    # -- writing ------------------------------------------------------------

    def texts(self, args: t.Mapping[str, t.Any], w: t.Any) -> dict[str, t.Any]:
        """Each operand that was written, as ASQL text (a list of texts for
        a kind that takes several)."""
        texts: dict[str, t.Any] = {}
        for operand in self.operands:
            value = args.get(operand.name)
            if value is None:
                continue
            if isinstance(value, list):
                texts[operand.name] = [w.sql(each) for each in value]
            else:
                texts[operand.name] = w.sql(value)
        return texts

    def missing(self, texts: t.Mapping[str, t.Any]) -> list[str]:
        """The operands outside every `[...]` that `texts` has nothing for."""
        return [
            part.name
            for part in self.parts
            if isinstance(part, Operand) and texts.get(part.name) in (None, "", [])
        ]

    def spell(self, keyword: str, texts: t.Mapping[str, t.Any]) -> str:
        """The step as ASQL, from its operands' texts (as `texts` gives them,
        or as a transform of the visual JSON holds them)."""
        written = [keyword.lower()]
        for part in self.parts:
            inner = part.parts if isinstance(part, Optional) else (part,)
            if isinstance(part, Optional) and any(
                isinstance(each, Operand) and texts.get(each.name) in (None, "", [])
                for each in inner
            ):
                continue
            for each in inner:
                if isinstance(each, str):
                    written.append(each)
                    continue
                value = texts.get(each.name)
                if isinstance(value, (list, tuple)):
                    written.append(", ".join(str(v).strip() for v in value))
                else:
                    written.append("" if value is None else str(value).strip())
        return " ".join(word for word in written if word)


def kept(args: t.Mapping[str, t.Any]) -> dict[str, t.Any]:
    """Copies of a step's operands, to keep as what was written."""

    def copy(value: t.Any) -> t.Any:
        if isinstance(value, list):
            return [copy(each) for each in value]
        return value.copy() if isinstance(value, exp.Expr) else value

    return {name: copy(value) for name, value in args.items()}
