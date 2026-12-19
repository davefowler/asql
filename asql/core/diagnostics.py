"""Errors and warnings as data.

A `DiagnosticDef` declares one thing the compiler can say: a code, what went
wrong and what to write instead. A `Diagnostic` is one occurrence of it, with
the names from the query filled in and the place it happened.

    no_limit = plugin.diagnostic(
        "WARN-ACME-NO-LIMIT",
        title="Query has no limit",
        message="The query reads all of {table}",
        fix="Add `limit 1000` as the last step.",
        doc="Unbounded queries are slow on the Acme warehouse.",
    )

    ctx.warn(no_limit, node=table, table=table.name)            # a warning
    raise ASQLCompilationError.from_code(banned, table="events")  # an error

A parser method has no node yet; it raises at the token it stands on:

    p.raise_coded(missing_number, after="limit")   # an ASQLSyntaxError

which is also a sqlglot `ParseError` (see `asql.errors.ASQLSyntaxError`).

Warnings are collected on the `Context` and come back from `asql.compile()`
with the SQL; a warning can be silenced by code (`ignore_diagnostics`). Errors
are raised, carry their `Diagnostic`, and cannot be silenced.

Writing a message:

- Say what is wrong in the message and what to write in the fix. A reader who
  sees only the message still knows the condition; one who sees only the fix
  can act.
- Use the names from the query (`{table}`, `{column}`), not placeholders.
- Lead with what failed, not with the compiler's internals.
- Never describe a silent workaround: if the compiler changed the query, the
  message says so.
"""

from __future__ import annotations

import html
import re
import string
import typing as t
from dataclasses import dataclass, field

from sqlglot import exp

from asql.core.settings import SettingError

if t.TYPE_CHECKING:
    from sqlglot.tokens import Token

Level = t.Literal["error", "warning"]

_CODE = re.compile(r"(ERR|WARN)-[A-Z0-9]+(-[A-Z0-9]+)*")
_LEVELS: dict[str, Level] = {"ERR": "error", "WARN": "warning"}


@dataclass(frozen=True)
class Span:
    """Where in the query text, 1-based."""

    line: int
    column: int

    def to_dict(self) -> dict[str, int]:
        return {"line": self.line, "column": self.column}


def span_of(node: exp.Expr | None) -> Span | None:
    """The position of the first token under `node` the parser recorded.

    Nodes a pass built have no position; a node moved by a pass keeps the one
    it was written at.
    """
    if node is None:
        return None
    for part in node.walk():
        meta = part.meta
        if SPAN_META in meta:
            # A token over several lines, placed by the parser, which has the
            # query text.
            line, column = meta[SPAN_META]
            return Span(line=line, column=column)
        if "line" in meta and "col" in meta:
            # sqlglot records the column a token ends on.
            width = meta.get("end", 0) - meta.get("start", 0)
            return Span(line=meta["line"], column=max(1, meta["col"] - width))
    return None


class Declared:
    """A module of declarations, imported when first used.

    For a module the declaring package itself imports, which so cannot import
    it at the top. Under `TYPE_CHECKING` import the real module under the same
    name, so a misspelled definition is a type error:

        if t.TYPE_CHECKING:
            from acme.diagnostics import parsing as dx
        else:
            dx = Declared("acme.diagnostics.parsing")
    """

    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, name: str) -> t.Any:
        import importlib

        return getattr(importlib.import_module(self._module), name)


# On a node whose token spans lines: (line, column) of the token's start.
SPAN_META = "asql_span"


def span_at(sql: str, offset: int) -> Span:
    """The line and column of the character at `offset` in `sql`."""
    return Span(
        line=sql.count("\n", 0, offset) + 1,
        column=offset - sql.rfind("\n", 0, offset),
    )


def span_of_token(token: Token, sql: str = "") -> Span:
    """The position a token starts at.

    sqlglot records the line and column a token *ends* on. For a token on one
    line the start follows from its width; one that spans lines (a string or
    a quoted name with a line break in it) needs the text, `sql`.
    """
    if sql and 0 <= token.start < len(sql) and "\n" in sql[token.start : token.end]:
        return span_at(sql, token.start)
    return Span(line=token.line, column=max(1, token.col - (token.end - token.start)))


@dataclass(frozen=True)
class DiagnosticDef:
    """One declared error or warning.

    `code` is `ERR-...` or `WARN-...`; the prefix is the level. `message` and
    `fix` are templates over the fields a site passes (`{table}`); the fix may
    use only fields the message uses. `title` names the diagnostic in the
    reference, where `doc` explains when it happens and why it matters.
    """

    code: str
    title: str
    message: str
    fix: str = ""
    doc: str = ""
    # Where this code is explained. `plugin.diagnostic` fills it from the
    # plugin's `docs_url` template; empty when the plugin publishes no page.
    docs_url: str = ""

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise ValueError(
                f"diagnostic code {self.code!r} must be ERR-... or WARN-... in "
                "capitals, digits and hyphens (ERR-ACME-BANNED-TABLE)"
            )
        if self.level == "warning" and not self.fix:
            raise ValueError(
                f"warning {self.code} needs a fix: what the reader should write"
            )

    @property
    def level(self) -> Level:
        return _LEVELS[self.code.split("-", 1)[0]]

    def format(self, node: exp.Expr | None = None, **fields: t.Any) -> Diagnostic:
        """One occurrence: the templates filled in, at `node`'s position."""
        return Diagnostic(
            code=self.code,
            level=self.level,
            title=self.title,
            message=self._fill(self.message, fields),
            fix=self._fill(self.fix, fields),
            span=span_of(node),
            fields=dict(fields),
            docs_url=self.docs_url,
        )

    def _fill(self, template: str, fields: dict[str, t.Any]) -> str:
        wanted = {name for _, name, _, _ in string.Formatter().parse(template) if name}
        missing = sorted(wanted - set(fields))
        if missing:
            raise ValueError(
                f"{self.code} was reported without {', '.join(missing)}, which its "
                "text uses"
            )
        return template.format(**fields)


@dataclass(frozen=True)
class Diagnostic:
    """One error or warning about one query."""

    code: str
    level: Level
    title: str
    message: str
    fix: str = ""
    span: Span | None = None
    # Not part of a diagnostic's identity: two reports that read the same
    # are the same report, and a dict would make this unhashable.
    fields: dict[str, t.Any] = field(default_factory=dict, compare=False)
    docs_url: str = ""

    def render(self, excerpt: t.Sequence[str] = ()) -> str:
        """The text form, one diagnostic per block:

        warning[WARN-CODE]: what is wrong
          Fix: what to write
          At: line 3, column 9
            from orders wher total > 5
                        ^^^^
          Docs: https://...

        `excerpt` is the lines shown under the position: the query's line
        and the mark under the token, from who has the query text.
        """
        lines = [f"{self.level}[{self.code}]: {self.message}"]
        if self.fix:
            lines.append(f"  Fix: {self.fix}")
        if self.span:
            lines.append(f"  At: line {self.span.line}, column {self.span.column}")
            lines.extend(f"    {line}" for line in excerpt)
        if self.docs_url:
            lines.append(f"  Docs: {self.docs_url}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, t.Any]:
        """JSON-ready; field values are given as text."""
        return {
            "code": self.code,
            "level": self.level,
            "title": self.title,
            "message": self.message,
            "fix": self.fix,
            "span": self.span.to_dict() if self.span else None,
            "fields": {name: str(value) for name, value in self.fields.items()},
            "docs_url": self.docs_url,
        }


def ignored_codes(
    value: t.Any, declared: t.Mapping[str, DiagnosticDef]
) -> frozenset[str]:
    """The codes an `ignore_diagnostics` value names, checked against the
    registry: only a declared warning can be ignored."""
    if not value:
        return frozenset()
    names = value.split(",") if isinstance(value, str) else list(value)
    codes = frozenset(str(name).strip().upper() for name in names if str(name).strip())
    for code in sorted(codes):
        if code not in declared:
            raise SettingError(
                f"ignore_diagnostics names {code}, which no loaded plugin declares"
            )
        if declared[code].level == "error":
            raise SettingError(
                f"ignore_diagnostics names {code}, an error: only warnings can be "
                "ignored"
            )
    return codes


def _markdown_text(text: str) -> str:
    """`text` for a Markdown page: `<table>` in a message is text, not a tag.
    Code spans are left alone; Markdown shows their contents as written."""
    parts = text.split("`")
    for index in range(0, len(parts), 2):
        parts[index] = html.escape(parts[index], quote=False)
    return "`".join(parts)


def render_reference(declared: t.Iterable[DiagnosticDef], level: Level) -> str:
    """The Markdown reference for every code of `level`, in code order."""
    blocks = []
    for definition in sorted(declared, key=lambda d: d.code):
        if definition.level != level:
            continue
        block = [
            f"### {definition.title} {{ #{definition.code.lower()} }}",
            "",
            f"`{definition.code}`",
            "",
            _markdown_text(definition.doc),
            "",
            f"**Message:** {_markdown_text(definition.message)}",
        ]
        if definition.fix:
            block += ["", f"**Fix:** {_markdown_text(definition.fix)}"]
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)


# --- what the framework itself reports ------------------------------------------
#
# Calling a registered function or a definition with the wrong arguments is
# found here, in `asql.core`, whatever plugin registered it, and so is a
# plugin's hook that misbehaves (`asql/core/checked.py`). The standard
# library lists these with its own (`asql/stdlib/diagnostics/calls.py`).

ARGUMENT_COUNT = DiagnosticDef(
    code="ERR-ARGUMENT-COUNT",
    title="A call with the wrong number of arguments",
    message="{name}() takes {wanted} ({parameters}), got {count}",
    fix="Call {name}() with {wanted}: {name}({parameters}).",
    doc=(
        "A function, or a `def`, was called with more or fewer arguments "
        "than it declares. The message lists its parameters in order."
    ),
)

ARGUMENT_EMPTY = DiagnosticDef(
    code="ERR-ARGUMENT-EMPTY",
    title="An argument with nothing in it",
    message="{name}(): no value given for `{parameter}`",
    fix="Write a value for `{parameter}` in the call to {name}().",
    doc=(
        "A step made with `def` was called with an empty argument, as in "
        "`recent(, 5)`. Each argument is put into the step's body in place "
        "of its parameter, and an empty one would leave a hole there."
    ),
)

ARGUMENTS_REFUSED = DiagnosticDef(
    code="ERR-ARGUMENTS-REFUSED",
    title="A function that cannot take these arguments",
    message="{name}() cannot be called with these arguments",
    fix=(
        "Check what {name}() takes in the function reference: an argument "
        "is missing, or is of a kind the function does not accept."
    ),
    doc=(
        "The function exists and has no reading for the arguments it was "
        "given: a call with no arguments to a function that needs one, or "
        "a column where a literal is required."
    ),
)

DEFINITION_RECURSION = DiagnosticDef(
    code="ERR-DEF-RECURSION",
    title="A definition that calls itself",
    message="`{name}` calls itself: a definition cannot call itself",
    fix="Remove the call to `{name}` from its own body.",
    doc=(
        "A definition is expanded in place where it is used, so one that "
        "uses itself would expand without end."
    ),
)

DEFINITION_EXPANSION_LIMIT = DiagnosticDef(
    code="ERR-DEF-EXPANSION-LIMIT",
    title="Definitions that expand to more than the limit",
    message=(
        "{name}(): the definitions used here expand to more than {limit} "
        "{unit} (the `{setting}` setting)"
    ),
    fix=(
        "A definition that uses another one several times multiplies in "
        "size at every level: use fewer levels, or compute the shared value "
        "once in an earlier step (`extend ... as name`) and pass the column."
    ),
    doc=(
        "A definition is expanded in place where it is used. One that uses "
        "another several times is that many times its size, and a few "
        "levels of that make a query too large to compile in reasonable "
        "time. What the definitions of one statement expand to is counted, "
        "and the statement is refused past the limit. The limit is a "
        "setting of the caller's, not of the query: a `SET` cannot raise it."
    ),
)

DEFINITION_TOO_DEEP = DiagnosticDef(
    code="ERR-DEF-TOO-DEEP",
    title="Definitions that stand on too many levels of other definitions",
    message=(
        "def {name}: definitions that use other definitions go more than "
        "{levels} levels deep here"
    ),
    fix=(
        "Use fewer levels: write the repeated part once, or compute it in "
        "an earlier step (`extend ... as name`) and pass the column."
    ),
    doc=(
        "A definition that uses another grows a little with each level, and "
        "every level is copied again by the next. Past a fixed number of "
        "levels the expanded query is deeper than can be compiled."
    ),
)

NESTED_TOO_DEEPLY = DiagnosticDef(
    code="ERR-NESTED-TOO-DEEPLY",
    title="A query nested too deeply to compile",
    message=(
        "The query is nested too deeply to compile: too many levels of "
        "parentheses, of nested calls, or of definitions that use other "
        "definitions"
    ),
    fix=(
        "Compute the inner part in an earlier step (`extend ... as name`) "
        "and use the column."
    ),
    doc=(
        "A query is read and printed one level of nesting inside another, "
        "and there is a limit to how many levels fit: several hundred "
        "parentheses or calls inside each other, or a sum of a thousand "
        "terms. The same applies to SQL given for translation and to the "
        "visual JSON."
    ),
)

HOOK_RESULT = DiagnosticDef(
    code="ERR-PLUGIN-HOOK-RESULT",
    title="A plugin's hook that returned the wrong kind of thing",
    message="The {hook} of the plugin `{plugin}` returned {returned}, not {wanted}",
    fix=(
        "This is a mistake in the plugin `{plugin}`, not in the query: have "
        "the {hook} return {wanted}."
    ),
    doc=(
        "What a plugin's hook returns is checked where it is called: a step "
        "returns the query, a pass a query or `None` (the query as it is), "
        "a function, an operator or a syntax layer an expression, a spelling "
        "text. Anything else (a column from a step, text from a function, "
        "`None` from a function that forgot its `return`) would be compiled "
        "into SQL that is not the query, or fail somewhere unrelated, so it "
        "is refused here, with the plugin and the hook by name. The query "
        "is not at fault."
    ),
)

HOOK_RAISED = DiagnosticDef(
    code="ERR-PLUGIN-HOOK-RAISED",
    title="A plugin's hook that raised an exception",
    message="The {hook} of the plugin `{plugin}` raised {error}",
    fix=(
        "This is a mistake in the plugin `{plugin}`, not in the query. The "
        "exception is this error's `__cause__`. A hook that means to refuse "
        "a query raises `ASQLCompilationError`."
    ),
    doc=(
        "A hook of a plugin (a function, a step, an operator, a pass, a "
        "syntax layer, a spelling, a setting's `validate`) raised an "
        "exception that is neither an ASQL error nor a sqlglot one: a "
        "`KeyError`, a `ZeroDivisionError`. The error names the plugin and "
        "the hook, and carries the exception as its `__cause__`. An ASQL "
        "error a hook raises (`ASQLCompilationError`, or a code the plugin "
        "declared) is how it refuses a query, and is reported as it is."
    ),
)

TARGET_NOT_COVERED = DiagnosticDef(
    code="ERR-TARGET-NOT-COVERED",
    title="ASQL does not know how the target dialect does this",
    message=(
        "{what} cannot be compiled for {target}: ASQL has an entry for how "
        "{known} do it, and none for {target}"
    ),
    fix="Compile for one of {known}, or write that part in {target}'s own SQL.",
    doc=(
        "What a query means is the same on every database, and the SQL that "
        "gives that meaning is not: one database's `LIKE` ignores case, "
        "another's date difference counts the boundaries crossed, a third's "
        "week number starts on Sunday. For each such construct ASQL "
        "holds a table of how each target dialect does it. A dialect with "
        "no entry gets the form the SQL standard defines, where there is "
        "one (`LIKE ... ESCAPE`, `EXTRACT(MONTH FROM d)`). Where there is "
        "none (a week number, a date difference, a regular expression) it "
        "is refused: the SQL another database gets could run there and "
        "return different rows."
    ),
)

FRAMEWORK_DIAGNOSTICS = (
    ARGUMENT_COUNT,
    ARGUMENT_EMPTY,
    ARGUMENTS_REFUSED,
    DEFINITION_EXPANSION_LIMIT,
    DEFINITION_RECURSION,
    DEFINITION_TOO_DEEP,
    HOOK_RAISED,
    HOOK_RESULT,
    NESTED_TOO_DEEPLY,
    TARGET_NOT_COVERED,
)
