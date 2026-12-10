"""The skeleton's: what the parser and the writers of `asql/dialect` report.

They are declared in `asql/dialect/diagnostics.py`, because that package
raises them and imports nothing from this one, and listed here so they are in
the standard library's registry and its reference.
"""

from asql.dialect.diagnostics import skeleton
from asql.stdlib.diagnostics import plugin

plugin.diagnostics.extend(skeleton.diagnostics)
