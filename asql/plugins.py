"""Finding plugins by name.

A plugin can be named three ways, wherever a list of plugins is accepted
(`asql.transpile(plugins=[...])`, `plugins:` in `asql.config.yaml`):

- a path ending in `.asql`: a file of `def` statements;
- `package.module:attribute`: a `Plugin` object (or a function returning
  one) in an importable module;
- any other name: an installed package's entry point in the `asql.plugins`
  group.

A package advertises a plugin in its `pyproject.toml`:

    [project.entry-points."asql.plugins"]
    finance = "acme_asql.finance:plugin"
"""

from __future__ import annotations

import importlib
import typing as t
from importlib import metadata
from pathlib import Path

from asql.core import Plugin

ENTRY_POINT_GROUP = "asql.plugins"

Spec = Plugin | str | Path


def available() -> list[str]:
    """Names of the plugins installed packages advertise."""
    return sorted(ep.name for ep in metadata.entry_points(group=ENTRY_POINT_GROUP))


def load(spec: Spec, base: str | Path | None = None) -> Plugin:
    """The plugin `spec` names. A relative `.asql` path is resolved against
    `base` (the config file's directory) when given."""
    if isinstance(spec, Plugin):
        return spec
    text = str(spec)
    if text.endswith(".asql"):
        path = Path(text)
        if base is not None and not path.is_absolute():
            path = Path(base) / path
        if not path.exists():
            raise ValueError(f"plugin file not found: {path}")
        return _cached(("file", str(path.resolve()), path.stat().st_mtime_ns), path)
    if ":" in text:
        module_name, _, attribute = text.partition(":")
        try:
            found = getattr(importlib.import_module(module_name), attribute)
        except (ImportError, AttributeError) as error:
            raise ValueError(f"cannot load plugin {text!r}: {error}") from error
        return _as_plugin(found, text)
    for entry_point in metadata.entry_points(group=ENTRY_POINT_GROUP, name=text):
        return _as_plugin(entry_point.load(), text)
    known = ", ".join(available()) or "none installed"
    raise ValueError(
        f"unknown plugin {text!r}: not a .asql file, not module:attribute, and "
        f"not an installed plugin ({known})"
    )


def load_all(specs: t.Iterable[Spec], base: str | Path | None = None) -> list[Plugin]:
    """`load` for each of `specs`, in order."""
    return [load(spec, base) for spec in specs]


def _as_plugin(found: t.Any, spec: str) -> Plugin:
    if callable(found) and not isinstance(found, Plugin):
        found = found()
    if not isinstance(found, Plugin):
        raise ValueError(f"{spec!r} is not an asql.Plugin")
    return found


# A definitions file is one Plugin object for as long as it is unchanged, so
# the dialect built for it is reused.
_files: dict[tuple[str, str, int], Plugin] = {}


def _cached(key: tuple[str, str, int], path: Path) -> Plugin:
    if key not in _files:
        _files[key] = Plugin.from_file(path)
    return _files[key]
