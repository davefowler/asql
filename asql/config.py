"""ASQL configuration: the config file.

Every setting is declared once, by a plugin (`asql/stdlib/settings.py` for
ASQL's own): its name, default, allowed values and what it does. Nothing here
lists them again.

1. `CompileSettings` and `StyleConfig` (`asql/core/settings.py`) are views
   over those declarations: one attribute per registered setting of the
   group ("compile" settings change the generated SQL, "style" settings how
   SQL is printed as ASQL).
2. `ASQLConfig` is `asql.config.yaml`: a preset, a target dialect, plugins,
   and a `style:` and a `compile:` section, checked against the declarations
   of ASQL and of the plugins the file names.

ASQL always accepts all valid syntaxes on input.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asql.core import Registry
from asql.core.settings import CompileSettings, SettingError, StyleConfig
from asql.plugins import load_all
from asql.stdlib import REGISTRY

__all__ = ["PRESETS", "ASQLConfig", "CompileSettings", "StyleConfig"]

# A preset is style settings to start from; the file's `style:` goes on top.
PRESETS: dict[str, dict[str, Any]] = {
    # Balanced ASQL style: =, #, ??, -col
    "default": {},
    # Familiar to SQL users: =, count(*), coalesce(), col DESC
    "sql-compat": {
        "count": "function",
        "coalesce": "function",
        "descending": "suffix",
        "cast": "function",
        "quotes": "single",
    },
    # Maximum brevity (what the defaults already are)
    "concise": {},
}

_SECTIONS = ("style", "compile")
_TOP_LEVEL_KEYS = frozenset({"preset", "dialect", "plugins", *_SECTIONS})


@dataclass
class ASQLConfig:
    """Complete ASQL configuration.

    Example usage:
        # Load from file (auto-discovers asql.config.yaml)
        config = ASQLConfig.load()

        # Use a preset
        config = ASQLConfig.from_preset("sql-compat")

        # Custom config
        config = ASQLConfig(
            dialect="bigquery",
            style=StyleConfig(equality="single", count="function"),
            compile=CompileSettings(week_start="sunday")
        )
    """

    # Preset name: default, sql-compat, concise
    preset: str = "default"

    # Target SQL dialect for compile()
    dialect: str = "snowflake"

    # Style settings (affect ASQL output in transpile to ASQL)
    style: StyleConfig = field(default_factory=StyleConfig)

    # Compile settings (affect SQL generation): ASQL's own, and those the
    # plugins named below declare. See `compile_kwargs()`.
    compile: CompileSettings = field(default_factory=CompileSettings)

    # Plugins to compile with, by name: a `.asql` definitions file (relative
    # to the config file), `module:attribute`, or an installed plugin's name.
    plugins: list[str] = field(default_factory=list)

    # The config file this was loaded from, if any.
    path: Path | None = None

    # The top-level keys the file (or dict) gave, to tell `dialect: snowflake`
    # from a file that names no dialect.
    given: frozenset[str] = frozenset()

    def load_plugins(self) -> list[Any]:
        """The `asql.Plugin` objects `plugins` names, for
        `asql.transpile(query, plugins=config.load_plugins())`."""
        return load_all(self.plugins, base=self.path.parent if self.path else None)

    @classmethod
    def load(cls, path: Path | None = None) -> ASQLConfig:
        """Load config from file or return defaults.

        Args:
            path: Explicit config file path. If None, searches for config file.

        Returns:
            ASQLConfig instance
        """
        if path is None:
            path = cls._find_config_file()

        if path is None or not path.exists():
            return cls()

        try:
            config = cls._load_from_file(path)
        except ValueError as error:
            if type(error) is not ValueError:
                raise  # a JSON or YAML syntax error says where itself
            raise ValueError(f"{path}: {error}") from None
        return config

    @classmethod
    def _find_config_file(cls) -> Path | None:
        """Find config file in current directory or parents."""
        names = ["asql.config.yaml", "asql.config.yml", ".asqlrc.yaml"]

        cwd = Path.cwd()
        for parent in [cwd] + list(cwd.parents):
            for name in names:
                config_path = parent / name
                if config_path.exists():
                    return config_path

        return None

    @classmethod
    def _load_from_file(cls, path: Path) -> ASQLConfig:
        """Load config from a file."""
        if path.suffix == ".json":
            with open(path) as f:
                data = json.load(f)
            return cls.from_dict(data, path)

        # YAML files require PyYAML
        import yaml

        with open(path) as f:
            data = yaml.safe_load(f)
        return cls.from_dict(data or {}, path)

    @classmethod
    def from_preset(cls, preset: str) -> ASQLConfig:
        """Create config from a preset name (see `PRESETS`):

        - default: Balanced ASQL style (=, #, ??, -col)
        - sql-compat: Familiar to SQL users (=, count(*), coalesce(), col DESC)
        - concise: Maximum brevity
        """
        if preset not in PRESETS:
            raise ValueError(f"Unknown preset: {preset}. Available: {list(PRESETS)}")
        return cls(preset=preset, style=StyleConfig(**PRESETS[preset]))

    @classmethod
    def from_dict(cls, data: dict[str, Any], path: Path | None = None) -> ASQLConfig:
        """Create from dictionary (e.g., parsed YAML/JSON); `path` is the
        file it was read from, which relative plugin files are found beside.

        A key that nothing reads is an error naming it (`compile.week_strat`),
        not a setting silently left at its default. The plugins the file
        names are loaded here: a `style:` or `compile:` key may be a setting
        one of them declares.
        """
        if not isinstance(data, dict):
            raise ValueError(
                f"config: expected a mapping of options, got {type(data).__name__}"
            )
        unknown = sorted(set(data) - _TOP_LEVEL_KEYS)
        if unknown:
            raise ValueError(
                f"config: unknown key `{unknown[0]}`; the keys are "
                + ", ".join(sorted(_TOP_LEVEL_KEYS))
            )
        for section in _SECTIONS:
            if section in data and not isinstance(data[section] or {}, dict):
                raise ValueError(
                    f"config: `{section}` must be a mapping of options, "
                    f"got {data[section]!r}"
                )

        # `plugins: macros.asql` is one name, not a list of its characters.
        listed = data.get("plugins") or []
        if isinstance(listed, str):
            listed = [listed]
        if not isinstance(listed, (list, tuple)) or not all(
            isinstance(spec, str) for spec in listed
        ):
            raise ValueError(
                f"config: `plugins` must be a name or a list of names, got {listed!r}"
            )

        # Start with preset defaults
        config = cls.from_preset(data.get("preset", "default"))
        config.dialect = data.get("dialect", "snowflake")
        config.given = frozenset(data)
        config.plugins = list(listed)
        config.path = path

        registry = config._registry()
        style = {**PRESETS[config.preset], **(data.get("style") or {})}
        config._check(registry, "style", data.get("style") or {})
        config._check(registry, "compile", data.get("compile") or {})
        config.style = StyleConfig.from_dict(style, registry)
        config.compile = CompileSettings.from_dict(data.get("compile") or {}, registry)
        return config

    def _registry(self) -> Registry:
        """ASQL's settings and those of the plugins the config names."""
        return REGISTRY.extended(self.load_plugins()) if self.plugins else REGISTRY

    def validate(self) -> None:
        """Check the `style:` and `compile:` sections against the settings
        declared by ASQL and by the plugins the config names: an unknown
        setting or a refused value is a `ValueError` that names the key.
        `from_dict` has done this for a file; this is for a config built or
        changed in Python."""
        registry = self._registry()
        self._check(registry, "style", self.style.given())
        self._check(registry, "compile", self.compile.given())

    def _check(self, registry: Registry, section: str, values: dict[str, Any]) -> None:
        where = f"{self.path}: " if self.path else "config: "
        for name, value in values.items():
            declared = registry.settings.get(name)
            if declared is None:
                known = sorted(
                    setting.name
                    for setting in registry.settings.values()
                    if setting.group == section and setting.name != "schema"
                )
                raise ValueError(
                    f"{where}unknown setting `{section}.{name}`; the "
                    f"{section} settings are {', '.join(known)}"
                )
            if declared.group != section:
                raise ValueError(
                    f"{where}`{section}.{name}` is a {declared.group} "
                    f"setting: write it as `{declared.group}.{name}`"
                )
            if isinstance(declared.default, dict) and not isinstance(value, dict):
                raise ValueError(
                    f"{where}{section}.{name}: expected a mapping, got {value!r}"
                )
            try:
                # Checked here, handed on as written: the compile it is
                # given to applies the declaration (and a validator may
                # return another value, which it must do once).
                registry.normalize_setting(name, value)
            except SettingError as error:
                raise ValueError(f"{where}{section}.{name}: {error}") from None

    def compile_kwargs(self) -> dict[str, Any]:
        """The `compile:` section as keyword arguments for `asql.transpile()`:

            config = asql.ASQLConfig.load()
            asql.transpile(
                query,
                plugins=config.load_plugins(),
                write=config.dialect,
                **config.compile_kwargs(),
            )

        Only what differs from the defaults is included, after `validate()`
        has checked it.
        """
        self.validate()
        return self.compile.given()

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "preset": self.preset,
            "dialect": self.dialect,
            "style": self.style.to_dict(),
            "compile": self.compile.to_dict(),
            "plugins": list(self.plugins),
        }
