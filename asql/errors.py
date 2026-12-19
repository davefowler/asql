"""ASQL error classes."""

from __future__ import annotations

import re
import typing as t
from dataclasses import replace

from sqlglot.errors import ParseError, TokenError

if t.TYPE_CHECKING:
    from sqlglot import exp
    from sqlglot.tokens import Token

    from asql.core.diagnostics import Diagnostic, DiagnosticDef


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# How sqlglot's messages print its own objects.
_CLASS = re.compile(r"<class '(?:[\w.]+\.)?(\w+)'>")
_TOKEN = re.compile(r"<Token token_type: [\w.]+, text: (.*?), line: \d+.*?>")


def _plain(message: str) -> str:
    """A sqlglot message without Python reprs: `<class '...Paren'>` reads
    `Paren`, a `<Token ...>` reads as its text."""
    return _TOKEN.sub(r"`\1`", _CLASS.sub(r"\1", message))


class ASQLError(Exception):
    """Base exception for ASQL errors."""

    def __init__(
        self,
        message: str,
        position: int | None = None,
        diagnostic: Diagnostic | None = None,
    ):
        """
        Initialize ASQL error.

        Args:
            message: Error message
            position: Optional character position where error occurred
            diagnostic: The coded form of this error, when it has a code
        """
        super().__init__(message)
        self.message = message
        self.position = position
        self.diagnostic = diagnostic
        # The pass that raised, filled in by the pass runner.
        self.pass_name: str | None = None

    @classmethod
    def from_code(
        cls, definition: DiagnosticDef, node: exp.Expr | None = None, **fields: t.Any
    ) -> t.Self:
        """An error with a code: `definition` filled in with `fields`, at
        `node`'s position in the query."""
        if definition.level != "error":
            raise ValueError(
                f"{definition.code} is a warning; report it with ctx.warn(...)"
            )
        diagnostic = definition.format(node, **fields)
        return cls(diagnostic.message, diagnostic=diagnostic)

    @classmethod
    def at_token(
        cls,
        definition: DiagnosticDef,
        token: Token,
        sql: str = "",
        context_length: int = 100,
        **fields: t.Any,
    ) -> t.Self:
        """An error with a code found while parsing: `definition` filled in
        with `fields`, at `token` of the query text `sql`."""
        from asql.core.diagnostics import span_of_token

        error = cls.from_code(definition, **fields)
        assert error.diagnostic is not None
        error.diagnostic = replace(error.diagnostic, span=span_of_token(token, sql))
        return error

    @classmethod
    def at_node(
        cls, definition: DiagnosticDef, node: exp.Expr, sql: str = "", **fields: t.Any
    ) -> t.Self:
        """As `at_token`, at the first token the parser recorded under `node`:
        for an error found on the tree while the query text is at hand."""
        from sqlglot.tokens import Token, TokenType

        for part in node.walk():
            meta = part.meta
            if all(key in meta for key in ("line", "col", "start", "end")):
                token = Token(
                    TokenType.VAR,
                    sql[meta["start"] : meta["end"] + 1],
                    line=meta["line"],
                    col=meta["col"],
                    start=meta["start"],
                    end=meta["end"],
                )
                return cls.at_token(definition, token, sql, **fields)
        return cls.from_code(definition, node=node, **fields)

    @property
    def code(self) -> str | None:
        return self.diagnostic.code if self.diagnostic else None

    def __str__(self) -> str:
        """Return formatted error message."""
        if self.diagnostic is not None:
            return self.diagnostic.render()
        if self.position is not None:
            return f"{self.message} (at position {self.position})"
        return self.message


class ASQLSyntaxError(ASQLError, ParseError):
    """The query text cannot be read: a parse error with a code.

    It is also a `sqlglot.errors.ParseError`, for two reasons. The parser
    backtracks by catching `ParseError` (`_try_parse`), so an error raised
    inside a speculative parse must be one or the attempt could not be
    abandoned. And code written before parse errors had codes catches
    `ParseError`; it keeps working. `errors` has sqlglot's shape (one entry:
    `description`, `line`, `col`, `start_context`, `highlight`,
    `end_context`), and `context` is the query text around the error with
    the offending token underlined, as sqlglot prints it.
    """

    def __init__(
        self,
        message: str,
        position: int | None = None,
        diagnostic: Diagnostic | None = None,
        errors: list[dict[str, t.Any]] | None = None,
        context: str = "",
    ):
        super().__init__(message, position, diagnostic)
        self.errors = errors or []
        self.context = context

    def __str__(self) -> str:
        """As any coded error, with the line of the query the error is on
        and the offending token marked under it."""
        if self.diagnostic is None:
            return super().__str__()
        return self.diagnostic.render(excerpt=self.excerpt())

    def excerpt(self, width: int = 100) -> list[str]:
        """The line the error is on and a line of `^` under the token, as
        plain text; a long line is cut to `width` characters around it.
        Empty when the error has no place in the query."""
        first: dict[str, t.Any] = self.errors[0] if self.errors else {}
        token = (first.get("highlight") or "").split("\n")[0]
        if not token or not first.get("line"):
            return []
        # A tab is one column, as it is in the position.
        before = (first.get("start_context") or "").rsplit("\n", 1)[-1]
        before = before.replace("\t", " ")
        after = (first.get("end_context") or "").split("\n", 1)[0]
        room = max(width - len(token), 0)
        if len(before) + len(after) > room:
            kept = max(room - min(len(after), room // 3), room // 2)
            if len(before) > kept:
                before = "..." + before[len(before) - kept + 3 :]
            if len(before) + len(after) > room:
                after = after[: max(room - len(before) - 3, 0)] + "..."
        return [before + token + after, " " * len(before) + "^" * len(token)]

    @classmethod
    def at_token(
        cls,
        definition: DiagnosticDef,
        token: Token,
        sql: str = "",
        context_length: int = 100,
        **fields: t.Any,
    ) -> t.Self:
        from sqlglot.errors import highlight_sql

        error = super().at_token(definition, token, sql, **fields)
        context, before, highlight, after = highlight_sql(
            sql=sql,
            positions=[(token.start, token.end)],
            context_length=context_length,
        )
        error.context = context
        error.errors = [
            {
                "description": error.message,
                "line": token.line,
                "col": token.col,
                "start_context": before,
                "highlight": highlight,
                "end_context": after,
                "into_expression": None,
            }
        ]
        return error

    @classmethod
    def from_parse_error(
        cls, definition: DiagnosticDef, error: ParseError, **fields: t.Any
    ) -> t.Self:
        """A `ParseError` sqlglot raised, under the code `definition`.

        The definition's templates may use `message` (sqlglot's description of
        the first error) and `near` (the token it points at). The span is that
        token's; raise the result `from error` to keep the original.
        """
        from asql.core.diagnostics import Span

        first: dict[str, t.Any] = error.errors[0] if error.errors else {}
        highlight = first.get("highlight") or ""
        message = _plain(first.get("description") or _ANSI.sub("", str(error)))
        coded = cls.from_code(definition, message=message, near=highlight, **fields)
        line, col = first.get("line"), first.get("col")
        if line and col:
            assert coded.diagnostic is not None
            # sqlglot gives the column the token ends on.
            start = Span(line=line, column=max(1, col - max(len(highlight) - 1, 0)))
            coded.diagnostic = replace(coded.diagnostic, span=start)
        coded.errors = list(error.errors)
        if first:
            coded.context = (
                f"{first.get('start_context') or ''}\033[4m{highlight}\033[0m"
                f"{first.get('end_context') or ''}"
            )
        return coded


class ASQLTokenError(ASQLSyntaxError, TokenError):
    """The query text cannot be split into tokens (an unclosed quote).

    A syntax error like any other, and also a `sqlglot.errors.TokenError`,
    which is what the tokenizer raised and what older code catches.
    """


class ASQLCompilationError(ASQLError):
    """Error during ASQL compilation."""

    pass


class ASQLResolutionError(ASQLError):
    """Error during schema resolution."""

    pass


class ASQLDialectError(ASQLError):
    """Error when using a feature not supported by the target dialect."""

    pass
