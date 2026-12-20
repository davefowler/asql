"""Calls: the errors `asql.core` reports about a function call or a `def`.

They are declared in `asql/core/diagnostics.py`, because the framework raises
them for any plugin's functions, and listed here so they are in the standard
library's registry and its reference.
"""

from asql.core.diagnostics import FRAMEWORK_DIAGNOSTICS
from asql.stdlib.diagnostics import plugin

plugin.diagnostics.extend(FRAMEWORK_DIAGNOSTICS)
