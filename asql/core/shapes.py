"""A step's operands, described once.

Most steps are a keyword followed by words and operands in a fixed order:

    top 5 by -revenue                 "<n:number> by <key:ordered>"
    bucket price into 10 as band      "<value:expression> into <n:number> [as <name:name>]"
    recurse(manager_id, 5)            "( <key:column> [, <depth:number>] )"

`plugin.step("top", shape="<n:number> by <key:ordered>")` says what the step
is made of. The parser reads it into a record (`Operands`: `operands.n`,
`operands.key`), which the step's `apply` half is given; the same record is
printed back as ASQL (`spell`) and is the step's transform in the visual
JSON, so a step with a shape has no code for either.

A shape is words, punctuation (`(`, `)`, `,`), operands `<name:kind>`
and optional groups `[...]`. An operand whose kind is words with `|` between
them is one of those words, kept as text (`<keep:first|last>`). A group is
read when what it starts with is there: a word, a punctuation mark or one of
the words of a choice. The kinds (the standard library adds its own,
`asql/stdlib/shapes.py`):

    expression    one expression                 amount * 2
    column        a column                       region
    columns       columns                        region, city
    ordered       a sort key                     -revenue
    ordering      sort keys                      -revenue, id
    number        a number                       5
    name          a name                         band
"""

from __future__ import annotations

import dataclasses
import re
import typing as t
from dataclasses import dataclass
from types import SimpleNamespace


class Operands(SimpleNamespace):
    """What a step's shape read: an attribute for each operand, holding a
    node, a list of nodes, a word of a choice, or None for one left out."""


def record(operands: t.Any) -> dict[str, t.Any] | None:
    """The fields of a record of operands (a dataclass, or `Operands`);
    None for anything else."""
    if dataclasses.is_dataclass(operands) and not isinstance(operands, type):
        return {f.name: getattr(operands, f.name) for f in dataclasses.fields(operands)}
    if isinstance(operands, SimpleNamespace):
        return dict(vars(operands))
    return None


@dataclass(frozen=True)
class Kind:
    """One kind of operand: how it is read, and what to call it when it is
    missing. `several`: a comma-separated list of them. `name`: it is a
    name, quoted where it has to be when it comes from the visual JSON.
    `number`: it is a number (which error a missing one is). `many`: what
    `read` returns is a list already."""

    read: t.Callable[[t.Any], t.Any]
    what: str
    several: bool = False
    name: bool = False
    number: bool = False
    many: bool = False

    @property
    def is_list(self) -> bool:
        return self.several or self.many

    @property
    def missing(self) -> str:
        return "name" if self.name else "number" if self.number else "expression"


KINDS: dict[str, Kind] = {
    "expression": Kind(lambda p: p._parse_assignment(), "an expression"),
    "column": Kind(lambda p: p._parse_column(), "a column", name=True),
    "columns": Kind(
        lambda p: p._parse_column(), "one or more columns", several=True, name=True
    ),
    "ordered": Kind(lambda p: p._parse_ordered(), "a column to order by"),
    "ordering": Kind(
        lambda p: p._parse_ordered(), "one or more columns to order by", several=True
    ),
    "number": Kind(lambda p: p._parse_number(), "a number", number=True),
    "name": Kind(lambda p: p._parse_id_var(), "a name", name=True),
}


def kind(
    name: str,
    read: t.Callable[[t.Any], t.Any],
    what: str,
    several: bool = False,
    is_name: bool = False,
    is_number: bool = False,
    many: bool = False,
) -> None:
    """Add a kind of operand. The language's own are added by its standard
    library (`asql/stdlib/shapes.py`): what an operand is written as is
    syntax, and this module has none."""
    KINDS[name] = Kind(read, what, several, is_name, is_number, many)


@dataclass(frozen=True)
class Operand:
    name: str
    kind: str


@dataclass(frozen=True)
class Choice:
    """An operand that is one of `words` (each a word or several)."""

    name: str
    words: tuple[str, ...]


@dataclass(frozen=True)
class Optional:
    parts: tuple[str | Operand | Choice, ...]


Part = str | Operand | Choice | Optional

_PUNCTUATION = "(),"
_TOKEN = re.compile(r"\[|\]|<[^<>]+>|[(),]|[^\s\[\]<>(),]+")
_OPERAND = re.compile(r"<([A-Za-z_][A-Za-z0-9_]*):([^<>]+)>")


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
    def _read(text: str) -> list[Part]:
        parts: list[t.Any] = []
        group: list[str | Operand | Choice] | None = None
        for token in _TOKEN.findall(text):
            part: str | Operand | Choice
            if token == "[":
                if group is not None:
                    raise ValueError(f"shape {text!r}: a `[` inside a `[...]`")
                group = []
                continue
            if token == "]":
                if not group or isinstance(group[0], Operand):
                    raise ValueError(
                        f"shape {text!r}: an optional `[...]` starts with a word"
                    )
                parts.append(Optional(tuple(group)))
                group = None
                continue
            if token.startswith("<"):
                found = _OPERAND.fullmatch(token)
                if found is None:
                    raise ValueError(f"shape {text!r}: {token} is not `<name:kind>`")
                if found[2] in KINDS:
                    part = Operand(found[1], found[2])
                elif "|" in found[2] or not found[2].isidentifier():
                    words = tuple(w.strip().lower() for w in found[2].split("|"))
                    part = Choice(found[1], words)
                else:
                    raise ValueError(
                        f"shape {text!r}: {token} is not `<name:kind>` with a "
                        f"kind of {', '.join(KINDS)}, or words with `|` between"
                    )
            else:
                part = token.lower()
            into = parts if group is None else group
            if (
                isinstance(part, str)
                and part not in _PUNCTUATION
                and into
                and isinstance(into[-1], str)
                and into[-1] not in _PUNCTUATION
            ):
                # Words that follow each other are one part: a token may
                # hold two of them (`ORDER BY`).
                into[-1] = f"{into[-1]} {part}"
            else:
                into.append(part)
        if group is not None:
            raise ValueError(f"shape {text!r}: a `[` is never closed")
        return parts

    @property
    def operands(self) -> list[Operand | Choice]:
        found: list[Operand | Choice] = []
        for part in self.parts:
            inner = part.parts if isinstance(part, Optional) else (part,)
            found += [each for each in inner if not isinstance(each, str)]
        return found

    # -- parsing ------------------------------------------------------------

    def read(self, p: t.Any, keyword: str) -> Operands:
        """Consume the step's tokens after its keyword: the record of what
        was read."""
        read: dict[str, t.Any] = {operand.name: None for operand in self.operands}
        start = p._index

        def after() -> str:
            """The step as written so far, for an error about what is next."""
            # (No text for the tokens of a `def` body.)
            text = p._find_sql(p._tokens[start], p._prev) if p._index > start else ""
            if not text:
                return keyword.lower()
            return f"{keyword.lower()}{'' if text[0] in _PUNCTUATION else ' '}{text}"

        for part in self.parts:
            if isinstance(part, Optional):
                if self._starts(p, part.parts[0], read):
                    self._read_parts(p, part.parts[1:], read, after)
            else:
                self._read_parts(p, (part,), read, after)
        return Operands(**read)

    @staticmethod
    def _word(p: t.Any, word: str) -> bool:
        """Consume `word` (one word or several) if the parser stands on it.
        A token may hold two of the words (`ORDER BY` is one)."""
        start = p._index
        left = word.upper().split()
        while left:
            token = p._curr
            text = " ".join(token.text.upper().split()) if token else ""
            if not token or token.token_type.name == "STRING":
                break
            if text == left[0]:
                left = left[1:]
            elif len(left) > 1 and text == " ".join(left[:2]):
                left = left[2:]
            else:
                break
            p._advance()
        if left:
            p._retreat(start)
        return not left

    def _starts(
        self, p: t.Any, first: str | Operand | Choice, read: dict[str, t.Any]
    ) -> bool:
        """Whether an optional group is there: its first part, consumed."""
        if isinstance(first, str):
            return self._word(p, first)
        assert isinstance(first, Choice)
        for word in first.words:
            if self._word(p, word):
                read[first.name] = word
                return True
        return False

    def _read_parts(
        self,
        p: t.Any,
        parts: t.Sequence[str | Operand | Choice],
        read: dict[str, t.Any],
        after: t.Callable[[], str],
    ) -> None:
        for part in parts:
            if isinstance(part, str):
                if not self._word(p, part):
                    # The words that are there are read: the error names
                    # the first that is missing, after them.
                    words = part.split()
                    while len(words) > 1 and self._word(p, words[0]):
                        words = words[1:]
                    p.expect_word(" ".join(words), after=after())
                continue
            if isinstance(part, Choice):
                if not self._starts(p, part, read):
                    p.expect_word(" or ".join(part.words), after=after())
                continue
            kind = KINDS[part.kind]
            said = after()
            if kind.several:
                value: t.Any = [v for v in p._parse_csv(lambda k=kind: k.read(p)) if v]
                if value and p._prev is not None and p._prev.text == ",":
                    p.trailing_comma()
            else:
                value = kind.read(p)
            read[part.name] = p.expect(
                value or None, kind.what, after=said, missing=kind.missing
            )

    # -- writing ------------------------------------------------------------

    def wrong(self, operands: t.Any) -> str | None:
        """What `operands` would have to be, when they are not a record of
        this shape's operands; None when they are."""
        names = [part.name for part in self.operands]
        found = record(operands)
        if (
            found is None
            or set(found) - set(names)
            or self.missing(SimpleNamespace(**found))
        ):
            listed = ", ".join(f"`{name}`" for name in names)
            return f"`asql.Operands` with the step's operands ({listed})"
        if miscounted := self.miscounted(found):
            name, wanted = miscounted
            return f"`{name}` as {wanted}"
        return None

    def miscounted(self, found: t.Mapping[str, t.Any]) -> tuple[str, str] | None:
        """The first operand given as a list where the shape takes one
        value, or the other way round, and what it takes."""
        for part in self.operands:
            value = found.get(part.name)
            if value is None or isinstance(part, Choice):
                continue
            several = KINDS[part.kind].is_list
            if isinstance(value, (list, tuple)) is not several:
                return part.name, "a list" if several else "one value, not a list"
        return None

    def missing(self, operands: t.Any) -> list[str]:
        """The operands outside every `[...]` that `operands` has nothing for."""
        return [
            part.name
            for part in self.parts
            if not isinstance(part, (str, Optional))
            and getattr(operands, part.name, None) in (None, "", [])
        ]

    def spell(self, keyword: str, operands: t.Any, w: t.Any) -> str:
        """The step as ASQL. `w.sql(x)` writes an operand and `w.name(x)` one
        that is a name: the ASQL generator for operands the parser read,
        the reader of the visual JSON for a transform's fields."""
        written = [keyword.lower()]
        for part in self.parts:
            inner = part.parts if isinstance(part, Optional) else (part,)
            if isinstance(part, Optional) and any(
                not isinstance(each, str)
                and getattr(operands, each.name, None) in (None, "", [])
                for each in inner
            ):
                continue
            for each in inner:
                if isinstance(each, str):
                    written.append(each)
                    continue
                value = getattr(operands, each.name, None)
                if isinstance(each, Choice):
                    written.append(w.word(value, each.words))
                    continue
                kind = KINDS[each.kind]
                write = w.name if kind.name else w.sql
                if isinstance(value, (list, tuple)) is not kind.is_list:
                    raise TypeError(
                        f"`{each.name}` is "
                        + ("a list" if kind.is_list else "one value, not a list")
                    )
                if isinstance(value, (list, tuple)):
                    written.append(", ".join(str(write(v)).strip() for v in value))
                else:
                    written.append(str(write(value)).strip())
        return _joined(written)


def _joined(words: list[str]) -> str:
    """Words a space apart, punctuation where it is written: `f(a, b)`."""
    text = ""
    for index, word in enumerate(words):
        if not word:
            continue
        attached = (
            word in "),"
            or text.endswith("(")
            # `recurse(`: a parenthesis straight after the keyword
            or (word == "(" and index == 1)
        )
        text += word if attached or not text else f" {word}"
    return text
