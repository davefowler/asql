"""The ASQL language, registered through the plugin hooks.

`REGISTRY` is what the `ASQL` dialect is built from. A user's plugins extend
it: `REGISTRY.extended([my_plugin])`.

This package imports the skeleton (`asql.dialect`), never the other way
round: where it ends, it installs the language it built in the skeleton.
"""

from asql.core import Registry
from asql.core.settings import CompileSettings
from asql.dialect.dialect import install
from asql.dialect.language import Language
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
from asql.stdlib.rewrites import auto_alias, carried_order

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

install(
    Language(
        registry=REGISTRY,
        column_names=lambda projections: auto_alias.auto_alias_names(
            projections, CompileSettings.from_dict({}, REGISTRY)
        ),
        name_columns=auto_alias.apply_auto_aliasing,
        written_out=carried_order.written_out,
    )
)

__all__ = ["PLUGINS", "REGISTRY", "shapes"]
