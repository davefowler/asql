"""The ASQL language, registered through the plugin hooks.

`REGISTRY` is what the `ASQL` dialect is built from. A user's plugins extend
it: `REGISTRY.extended([my_plugin])`.
"""

from asql.core import Registry
from asql.stdlib import functions, passes, settings

PLUGINS = (settings.plugin, functions.plugin, passes.plugin)

REGISTRY = Registry(PLUGINS)

__all__ = ["PLUGINS", "REGISTRY"]
