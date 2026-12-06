"""The ASQL language, registered through the plugin hooks.

`REGISTRY` is what the `ASQL` dialect is built from. A user's plugins extend
it: `REGISTRY.extended([my_plugin])`.
"""

from asql.core import Registry
from asql.stdlib import (
    diagnostics,
    functions,
    operators,
    passes,
    pipeline,
    settings,
    shapes,
    spellings,
    steps,
    syntax,
)

PLUGINS = (
    settings.plugin,
    diagnostics.plugin,
    functions.plugin,
    operators.plugin,
    syntax.plugin,
    spellings.plugin,
    pipeline.plugin,
    steps.plugin,
    passes.plugin,
)

REGISTRY = Registry(PLUGINS)

__all__ = ["PLUGINS", "REGISTRY", "shapes"]
