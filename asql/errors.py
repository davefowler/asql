"""ASQL error classes."""

from __future__ import annotations

import typing as t

if t.TYPE_CHECKING:
    from sqlglot import exp

    from asql.core.diagnostics import Diagnostic, DiagnosticDef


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


class ASQLSyntaxError(ASQLError):
    """Syntax error in ASQL query."""

    pass


class ASQLCompilationError(ASQLError):
    """Error during ASQL compilation."""

    pass


class ASQLResolutionError(ASQLError):
    """Error during schema resolution."""

    pass


class ASQLDialectError(ASQLError):
    """Error when using a feature not supported by the target dialect."""

    pass


class ASQLDialectWarning(UserWarning):
    """Warning when using a feature with known issues or partial support for a dialect."""

    pass
