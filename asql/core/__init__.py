"""The ASQL plugin framework: hooks, plugins, the registry and the pass runner.

Nothing here knows any particular piece of ASQL syntax. The language itself is
registered through these same hooks in `asql.stdlib`.
"""

from asql.core.context import Context
from asql.core.hooks import FunctionDef, OperatorDef, PassDef, StepDef
from asql.core.plugin import Plugin, Registry
from asql.core.settings import Setting

__all__ = [
    "Context",
    "FunctionDef",
    "OperatorDef",
    "PassDef",
    "Plugin",
    "Registry",
    "Setting",
    "StepDef",
]
