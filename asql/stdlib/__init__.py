"""The ASQL language, registered through the plugin hooks.

`REGISTRY` is what the `ASQL` dialect is built from. A user's plugins extend
it: `REGISTRY.extended([my_plugin])`.
"""

from asql.core import Registry
from asql.stdlib import functions, operators, passes, pipeline, settings, steps

PLUGINS = (
    settings.plugin,
    functions.plugin,
    operators.plugin,
    pipeline.plugin,
    steps.plugin,
    passes.plugin,
)

REGISTRY = Registry(PLUGINS)

__all__ = ["PLUGINS", "REGISTRY"]
