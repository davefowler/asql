"""The errors and warnings ASQL ships with.

Declared in this package, a module per area, and reported from the pass or
parser method that finds them. `docs/reference/errors.md` and `warnings.md`
are generated from these declarations, and `tests/diagnostic_cases/` holds a
query that fires each one.

Every module here is imported when the package is, so a new module needs no
line anywhere else: declare with `plugin.diagnostic(...)` and import the
definition where it is reported.
"""

import importlib
import pkgutil

from asql.core import Plugin

plugin = Plugin(
    "asql.diagnostics",
    docs_url="https://analyticsql.com/reference/{level}s.html#{code}",
)

for _module in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_module.name}")
