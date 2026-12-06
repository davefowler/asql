"""ASQL Configuration System.

This module provides the configuration system for ASQL:
1. StyleConfig: Output style preferences (transpile to ASQL)
2. CompileSettings: Compilation behavior settings (affects generated SQL)
3. ASQLConfig: Complete configuration combining both

ASQL always accepts all valid syntaxes on input.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional

if TYPE_CHECKING:
    from asql.schema import Schema


def __getattr__(name: str) -> Any:
    # KNOWN_COMPILE_SETTINGS: the compile settings a query can change with
    # `SET` (plus `dialect`, the inline spelling of `extend_dialect`). Derived
    # from the declarations, and resolved on first use because the modules
    # that declare settings import this one.
    if name == "KNOWN_COMPILE_SETTINGS":
        from asql.stdlib import REGISTRY

        return {
            setting.name
            for setting in REGISTRY.settings.values()
            if setting.group == "compile" and setting.inline
        } | {"dialect"}
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass
class CompileSettings:
    """Compilation behavior settings that affect generated SQL.

    These settings control how ASQL is compiled to SQL:
    - Can be set in asql.config.yaml
    - Can be overridden inline via SET statements

    Example inline usage:
        SET week_start = 'sunday';

        from orders
        group by week(created_at) as w (sum(amount) as revenue)

    Note: Spine (gap-filling) is now explicit via 'spine by' syntax:
        from orders spine by month(created_at) (sum(amount))
    """

    # Week start day: affects week() function output
    week_start: Literal["monday", "sunday"] = "monday"

    # Relative date type: what "7 days ago" compiles to
    # "timestamp" -> CURRENT_TIMESTAMP - INTERVAL '7' DAY
    # "date" -> CURRENT_DATE - INTERVAL '7' DAY
    relative_date_type: Literal["timestamp", "date"] = "timestamp"

    # Auto-aliasing configuration (Phase 1: Prefixes)
    # Dictionary mapping function names to their alias prefixes
    # Example: {"sum": "sum", "count": "num", "avg": "avg"}
    alias_prefixes: dict[str, str] = field(default_factory=dict)

    # Auto-aliasing configuration (Phase 2: Templates)
    # Default template for all functions (Jinja2 format)
    # Example: "{prefix}_{col}" -> "sum_amount" for sum(amount)
    alias_template: str | None = None

    # Function-specific templates (override default template)
    # Example: {"count": "{prefix}", "arg_max": "{prefix}_{arg1}_{arg2}"}
    alias_templates: dict[str, str] = field(default_factory=dict)

    # Invent join keys: when True, infer join keys using {table}_id convention
    # when no schema information is available. Useful for docs/playground examples.
    # When False (default), raises an error if join key cannot be determined from schema.
    infer_join_keys: bool = False

    # Fanout protection: when True and schema metadata is available, ASQL rewrites
    # supported grouped join queries to pre-aggregate many-side tables before joining.
    # This prevents additive aggregates from being inflated by one-to-many joins.
    fanout_protection: bool = True

    # Schema: provides table/column metadata and relationships for join inference.
    # Can be loaded from dbt schema.yml, asql_schema.yml, or database introspection.
    # When provided, enables smart join inference without explicit ON clauses.
    schema: Optional["Schema"] = None

    # Include transpilation comments: when True, adds explanatory SQL comments
    # describing ASQL transformations (auto-spine, cohort, etc.) in the generated SQL.
    # This helps users understand the generated SQL structure.
    include_transpilation_comments: bool = True

    # Passthrough comments: when True (default), preserves source ASQL comments
    # in the generated SQL output. When False, strips all source comments.
    passthrough_comments: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        result: dict[str, Any] = {
            "week_start": self.week_start,
            "relative_date_type": self.relative_date_type,
            "infer_join_keys": self.infer_join_keys,
            "fanout_protection": self.fanout_protection,
            "include_transpilation_comments": self.include_transpilation_comments,
            "passthrough_comments": self.passthrough_comments,
        }
        if self.alias_prefixes:
            result["alias_prefixes"] = self.alias_prefixes
        if self.alias_template:
            result["alias_template"] = self.alias_template
        if self.alias_templates:
            result["alias_templates"] = self.alias_templates
        # Note: schema is not serialized to dict (it's a complex object)
        # Use Schema.to_dict() separately if needed
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompileSettings":
        """Create from dictionary."""
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)

    def merge_with(self, overrides: "CompileSettings") -> "CompileSettings":
        """Create new settings with overrides applied.

        Non-default values in overrides take precedence.
        """
        result = CompileSettings()
        defaults = CompileSettings()

        for field_name in self.__dataclass_fields__:
            base_value = getattr(self, field_name)
            override_value = getattr(overrides, field_name)
            default_value = getattr(defaults, field_name)

            # Special handling for dictionaries (merge them)
            if isinstance(base_value, dict) and isinstance(override_value, dict):
                merged = base_value.copy()
                merged.update(override_value)
                setattr(result, field_name, merged)
            # Use override if it differs from default, otherwise use base
            elif override_value != default_value:
                setattr(result, field_name, override_value)
            else:
                setattr(result, field_name, base_value)

        return result


@dataclass
class StyleConfig:
    """Style configuration options for ASQL output.

    These settings control how ASQL is written when converting SQL to ASQL
    via sqlglot.transpile(..., write='asql').

    Input parsing always accepts all valid syntaxes regardless of these settings.
    """

    # Equality operator: = (SQL style) or == (Python style)
    equality: Literal["single", "double"] = "single"

    # Count notation: # (shorthand) or count(*) (function)
    count: Literal["hash", "function"] = "hash"

    # Null coalescing: ?? (operator) or coalesce() (function)
    coalesce: Literal["operator", "function"] = "operator"

    # Row limiting keyword
    limit_keyword: Literal["limit"] = "limit"

    # Descending order: -col (prefix) or col DESC (suffix)
    descending: Literal["prefix", "suffix"] = "prefix"

    # Type casting: :: (PostgreSQL) or CAST() (SQL standard)
    cast: Literal["double_colon", "function"] = "double_colon"

    # String quotes: " (double) or ' (single)
    quotes: Literal["double", "single"] = "double"

    # Week start day for week() function
    week_start: Literal["monday", "sunday"] = "monday"

    # CTE handling: squash pass-through CTEs like "from table stash as name"
    # When True, removes CTEs that are just SELECT * FROM table with no transforms
    squash_empty_ctes: bool = True

    # Keep final empty CTE: dbt users often have a final "stash as X" then "from X" pattern
    # When True, keeps this pattern even if squash_empty_ctes is True
    # Only applies to empty CTEs - non-empty CTEs are never squashed
    keep_final_empty_cte: bool = False

    # Function shorthand: underscore (sum_amount), space (sum amount), or parens (sum(amount))
    # Default is "underscore" for declarative continuity - what you write matches the output column name
    function_shorthand: Literal["underscore", "space", "parens"] = "underscore"

    # Ignore aliases: when True, strips all column aliases from reverse-compiled ASQL
    # This lets ASQL's auto-naming generate clean output without explicit aliases
    # Useful for playground/examples where we want to showcase ASQL's brevity
    ignore_aliases: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "equality": self.equality,
            "count": self.count,
            "coalesce": self.coalesce,
            "limit_keyword": self.limit_keyword,
            "descending": self.descending,
            "cast": self.cast,
            "quotes": self.quotes,
            "week_start": self.week_start,
            "squash_empty_ctes": self.squash_empty_ctes,
            "keep_final_empty_cte": self.keep_final_empty_cte,
            "function_shorthand": self.function_shorthand,
            "ignore_aliases": self.ignore_aliases,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StyleConfig":
        """Create from dictionary."""
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


_TOP_LEVEL_KEYS = frozenset({"preset", "dialect", "style", "compile", "plugins"})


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

    # Style configuration (affects ASQL output in transpile to ASQL)
    style: StyleConfig = field(default_factory=StyleConfig)

    # Compile settings (affects SQL generation)
    compile: CompileSettings = field(default_factory=CompileSettings)

    # Plugins to compile with, by name: a `.asql` definitions file (relative
    # to the config file), `module:attribute`, or an installed plugin's name.
    plugins: list[str] = field(default_factory=list)

    # `compile:` keys with no field in `CompileSettings`: other settings of
    # ASQL's own, and the settings plugins declare. See `compile_kwargs()`.
    settings: dict[str, Any] = field(default_factory=dict)

    # The config file this was loaded from, if any.
    path: Path | None = None

    # The top-level keys the file (or dict) gave, to tell `dialect: snowflake`
    # from a file that names no dialect.
    given: frozenset[str] = frozenset()

    def load_plugins(self) -> list[Any]:
        """The `asql.Plugin` objects `plugins` names, for
        `asql.transpile(query, plugins=config.load_plugins())`."""
        from asql.plugins import load_all

        return load_all(self.plugins, base=self.path.parent if self.path else None)

    @classmethod
    def load(cls, path: Path | None = None) -> "ASQLConfig":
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
        config.path = path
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
    def _load_from_file(cls, path: Path) -> "ASQLConfig":
        """Load config from a file."""
        if path.suffix == ".json":
            with open(path) as f:
                data = json.load(f)
            return cls.from_dict(data)

        # YAML files require PyYAML
        import yaml

        with open(path) as f:
            data = yaml.safe_load(f)
        return cls.from_dict(data or {})

    @classmethod
    def from_preset(cls, preset: str) -> "ASQLConfig":
        """Create config from a preset name.

        Available presets:
        - default: Balanced ASQL style (=, #, ??, -col)
        - sql-compat: Familiar to SQL users (=, count(*), coalesce(), col DESC)
        - concise: Maximum brevity

        Args:
            preset: Preset name

        Returns:
            ASQLConfig instance
        """
        presets = {
            "default": cls._default_preset,
            "sql-compat": cls._sql_compat_preset,
            "concise": cls._concise_preset,
        }

        if preset not in presets:
            raise ValueError(
                f"Unknown preset: {preset}. Available: {list(presets.keys())}"
            )

        return presets[preset]()

    @classmethod
    def _default_preset(cls) -> "ASQLConfig":
        """Default ASQL style - balanced."""
        return cls(
            preset="default",
            style=StyleConfig(
                equality="single",
                count="hash",
                coalesce="operator",
                descending="prefix",
                cast="double_colon",
                quotes="double",
            ),
        )

    @classmethod
    def _sql_compat_preset(cls) -> "ASQLConfig":
        """SQL-compatible style - familiar to SQL users."""
        return cls(
            preset="sql-compat",
            style=StyleConfig(
                equality="single",
                count="function",
                coalesce="function",
                descending="suffix",
                cast="function",
                quotes="single",
            ),
        )

    @classmethod
    def _concise_preset(cls) -> "ASQLConfig":
        """Concise style - maximum brevity."""
        return cls(
            preset="concise",
            style=StyleConfig(
                equality="single",
                count="hash",
                coalesce="operator",
                descending="prefix",
                cast="double_colon",
                quotes="double",
            ),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ASQLConfig":
        """Create from dictionary (e.g., parsed YAML/JSON).

        A key that nothing reads is an error naming it (`compile.week_strat`),
        not a setting silently left at its default. A `compile:` key that is
        not one of ASQL's own settings may be a plugin's: it is checked by
        `compile_kwargs()`, once the plugins are loaded, or here when the
        file names no plugin.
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
        for section in ("style", "compile"):
            if section in data and not isinstance(data[section] or {}, dict):
                raise ValueError(
                    f"config: `{section}` must be a mapping of options, "
                    f"got {data[section]!r}"
                )
        preset = data.get("preset", "default")
        dialect = data.get("dialect", "snowflake")

        # Start with preset defaults
        config = cls.from_preset(preset)
        config.dialect = dialect
        config.given = frozenset(data)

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
        config.plugins = list(listed)

        # Override style options if provided
        for key, value in (data.get("style") or {}).items():
            if not hasattr(config.style, key):
                raise ValueError(
                    f"config: unknown key `style.{key}`; the style options are "
                    + ", ".join(sorted(config.style.to_dict()))
                )
            setattr(config.style, key, value)

        # Override compile settings if provided
        for key, value in (data.get("compile") or {}).items():
            if hasattr(config.compile, key):
                # Handle nested alias_prefixes and alias_templates dictionaries
                if key == "alias_prefixes" and isinstance(value, dict):
                    config.compile.alias_prefixes.update(value)
                elif key == "alias_templates" and isinstance(value, dict):
                    config.compile.alias_templates.update(value)
                else:
                    setattr(config.compile, key, value)
            # Handle flat format: sum_alias_prefix, count_alias_prefix, etc.
            elif key.endswith("_alias_prefix") and isinstance(value, str):
                func_name = key[:-13]  # Remove "_alias_prefix" suffix
                config.compile.alias_prefixes[func_name] = value
            # Handle function-specific templates: count_alias_template, etc.
            elif key.endswith("_alias_template") and isinstance(value, str):
                func_name = key[:-15]  # Remove "_alias_template" suffix
                config.compile.alias_templates[func_name] = value
            else:
                # A setting with no field here: one of ASQL's own
                # (`ignore_diagnostics`) or a plugin's.
                config.settings[key] = value
        if not config.plugins:
            config.compile_kwargs()

        return config

    def compile_kwargs(self) -> dict[str, Any]:
        """The `compile:` section as keyword arguments for `asql.transpile()`:

            config = asql.ASQLConfig.load()
            asql.transpile(
                query,
                plugins=config.load_plugins(),
                write=config.dialect,
                **config.compile_kwargs(),
            )

        Only what differs from the defaults is included, as written in the
        file. Every value is
        checked against the setting's declaration (ASQL's own, or that of a
        plugin the config names): an unknown setting or a refused value is a
        `ValueError` that names the key.
        """
        from asql.core.settings import SettingError
        from asql.stdlib import REGISTRY

        defaults = CompileSettings()
        kwargs: dict[str, Any] = {
            name: value
            for name in self.compile.__dataclass_fields__
            if (value := getattr(self.compile, name)) != getattr(defaults, name)
        }
        kwargs.update(self.settings)
        if not kwargs:
            return kwargs
        where = f"{self.path}: " if self.path else "config: "
        registry = REGISTRY.extended(self.load_plugins())
        for name, value in kwargs.items():
            declared = registry.settings.get(name)
            if declared is None or declared.group != "compile":
                known = sorted(
                    setting.name
                    for setting in registry.settings.values()
                    if setting.group == "compile" and setting.name != "schema"
                )
                raise ValueError(
                    f"{where}unknown setting `compile.{name}`; the compile "
                    f"settings are {', '.join(known)}"
                )
            if name == "schema":
                continue  # an object, given by the program
            try:
                # Checked here, handed on as written: the compile it is
                # given to applies the declaration (and a validator may
                # return another value, which it must do once).
                declared.normalize(value)
            except SettingError as error:
                raise ValueError(f"{where}compile.{name}: {error}") from None
        return kwargs

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "preset": self.preset,
            "dialect": self.dialect,
            "style": self.style.to_dict(),
            "compile": {**self.compile.to_dict(), **self.settings},
            "plugins": list(self.plugins),
        }
