"""The ASQL plugin framework: hooks, plugins, the registry and the pass runner.

Nothing here knows any particular piece of ASQL syntax. The language itself is
registered through these same hooks in `asql.stdlib`.
"""

from asql.core.context import Context
from asql.core.diagnostics import Diagnostic, DiagnosticDef, Span
from asql.core.hooks import (
    REMOVE,
    Foreign,
    FunctionDef,
    OperatorDef,
    PassDef,
    SpellingDef,
    StepDef,
    SyntaxDef,
    TableDef,
    followed_by,
)
from asql.core.plugin import Plugin, Registry
from asql.core.settings import Setting
from asql.core.shapes import Operands

__all__ = [
    "Context",
    "Diagnostic",
    "DiagnosticDef",
    "Foreign",
    "FunctionDef",
    "Operands",
    "OperatorDef",
    "PassDef",
    "REMOVE",
    "Plugin",
    "Registry",
    "Setting",
    "Span",
    "SpellingDef",
    "StepDef",
    "SyntaxDef",
    "TableDef",
    "followed_by",
]
