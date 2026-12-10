"""ASQL configuration: the config file, and the settings as objects.

Every setting is declared once, by a plugin (`asql/stdlib/settings.py` for
ASQL's own): its name, default, allowed values and what it does. Nothing here
lists them again.

1. `CompileSettings` and `StyleConfig` are views over those declarations:
   one attribute per registered setting of the group ("compile" settings
   change the generated SQL, "style" settings how SQL is printed as ASQL).
2. `ASQLConfig` is `asql.config.yaml`: a preset, a target dialect, plugins,
   and a `style:` and a `compile:` section, checked against the declarations
   of ASQL and of the plugins the file names.

ASQL always accepts all valid syntaxes on input.
"""

from __future__ import annotations

import copy
import functools
import json
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from asql._settings_fields import CompileFields, StyleFields

if TYPE_CHECKING:
    from typing import Self

    from asql.core import Registry
    from asql.core.settings import Group, Setting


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


def _registry(registry: Registry | None) -> Registry:
    if registry is not None:
        return registry
    from asql.stdlib import REGISTRY

    return REGISTRY


def _restore(
    cls: type[SettingsView], plugins: tuple[Any, ...], sides: list[dict[str, Any]]
) -> SettingsView:
    registry = _registry(None).extended(plugins) if plugins else None
    return cls._of(registry, sides)


def _own(value: Any) -> Any:
    """A mapping or list of settings is copied; an object (`schema`) is shared."""
    return copy.copy(value) if isinstance(value, (dict, list)) else value


_PLAIN = (str, int, float, bool, dict, list, tuple)


@dataclass(frozen=True)
class _Unless:
    """The value of an entry key as written (`count_alias_prefix`) that was
    taken back as the entry of a mapping, before a registry could say
    which entry the key is: the key has `value` unless it turns out to be
    an entry named in `of`, `(setting, entry)`, or any entry of the setting
    for `(setting, None)`. Then it was not given.

    This is how `del settings.alias_prefixes["count"]` and
    `settings.alias_prefixes = {...}` are kept by a view that holds
    `count_alias_prefix` as written: the key cannot be dropped, since a
    plugin not loaded yet may claim it for a setting of its own. Whoever
    reads the side with a registry (`_read_by`) gets plain values.
    """

    value: Any
    of: frozenset[tuple[str, str | None]]


def _read_by(registry: Registry, side: dict[str, Any]) -> dict[str, Any]:
    """`side` as `registry` reads it: each key that was taken back
    (`_Unless`) left out or with its value. `side` itself when it has none.
    """
    if not any(isinstance(value, _Unless) for value in side.values()):
        return side
    read: dict[str, Any] = {}
    for key, value in side.items():
        if isinstance(value, _Unless):
            form = None if key in registry.settings else registry.entry_setting(key)
            if form is not None and not value.of.isdisjoint({form, (form[0], None)}):
                continue
            value = value.value
        read[key] = value
    return read


def _filed(
    registry: Registry, sides: list[dict[str, Any]], group: str
) -> dict[str, Any]:
    """`sides`, each filed by `registry`, the later over the earlier."""
    filed: dict[str, Any] = {}
    for side in sides:
        filed = registry.filed(_read_by(registry, side), group, onto=filed)
    return {name: _own(value) for name, value in filed.items()}


def _may_be(registry: Registry, key: str, name: str, entry: str | None) -> bool:
    """Whether `key`, which `registry` does not declare (an entry key as
    written), may be the entry `entry` of the mapping `name`, or any entry
    of it for None, once the plugins are known.

    Of a mapping `registry` declares: when the key files as that (a
    plugin's longer suffix may claim it yet, and then it is not). Of a
    mapping under a name `registry` does not know, a plugin's: when it is
    the entry and a suffix.
    """
    if name not in registry.settings:
        return key != name and (
            entry is None or (key.startswith(entry) and key != entry)
        )
    form = registry.entry_setting(key)
    return form is not None and form[0] == name and entry in (None, form[1])


def _as_written(sides: list[dict[str, Any]]) -> dict[str, Any]:
    """`sides` in one mapping with the keys as each wrote them, that files
    by ASQL's own registry to what `_filed` gives: a later side's mapping
    entry removes an earlier side's key for that entry (the key would beat
    it), and never a key of its own side."""
    registry = _registry(None)
    merged: dict[str, Any] = {}
    for side in sides:
        side = _read_by(registry, side)
        for name, value in side.items():
            if isinstance(value, dict):
                for key in [key for key in merged if key not in side]:
                    if (
                        name in registry.settings
                        and key not in registry.settings
                        and any(_may_be(registry, key, name, entry) for entry in value)
                    ):
                        del merged[key]
                under = merged.get(name)
                if isinstance(under, dict):
                    value = {**under, **value}
            merged[name] = _own(value)
    return merged


def _crosses(
    registry: Registry, earlier: dict[str, Any], later: dict[str, Any]
) -> bool:
    """Whether `later` cannot be put in one mapping with `earlier`: `earlier`
    has a key `registry` does not declare (an entry key as written), and
    either

    - `later` does not repeat it, and a mapping of `later` gives an entry
      the key may be (`_may_be`) and was not taken back as (`_Unless`):
      given after, the mapping's entry is the value; in one mapping the key
      would be (`Registry.filed`);
    - or `later` repeats it taken back: where that one was not given, the
      earlier one still is.

    Nothing else two sides hold depends on which of them it is in.
    """
    for key, given in earlier.items():
        if key in registry.settings:
            continue
        if key in later:
            if isinstance(later[key], _Unless):
                return True
            continue
        lifted = given.of if isinstance(given, _Unless) else frozenset()
        for name, value in later.items():
            if isinstance(value, dict) and any(
                _may_be(registry, key, name, entry)
                and lifted.isdisjoint({(name, entry), (name, None)})
                for entry in value
            ):
                return True
    return False


def _normal(
    registry: Registry | None, sides: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """`sides` as a view holds them: none empty (an empty view has its one),
    and neighbours in one mapping wherever that means the same under every
    registry (`_crosses`), a mapping both give entry by entry. A view that
    has seen no entry key as written is therefore one mapping. The sides
    are changed in place: they are the caller's own."""
    registry = _registry(registry)
    normal: list[dict[str, Any]] = []
    for side in sides:
        if not side:
            continue
        if not normal or _crosses(registry, normal[-1], side):
            normal.append(side)
            continue
        for name, value in side.items():
            under = normal[-1].get(name)
            if isinstance(under, dict) and isinstance(value, dict):
                under.update(value)
            else:
                normal[-1][name] = value
    return normal or [{}]


def _live(base: Any, changes: str) -> type:
    """A `base` (dict, list) read from a view whose sides are not it: each
    method of `changes` is done to the setting as the view has it now, and
    the view is told exactly what it did (`SettingsView._changed`): the
    entries it set and the entries it removed, and nothing of the others.
    So `settings.alias_prefixes["count"] = "n"` is never done to a copy,
    says nothing about `sum`, and a mapping held while the setting was
    assigned again does not write back what it was when read. A list has
    no entries: it is the setting assigned. The object then holds what the
    setting does. To anything that copies or pickles it, it is a plain
    `base`."""

    def writing(name: str) -> Any:
        inner = getattr(base, name)

        @functools.wraps(inner)
        def of_list(self: Any, *args: Any, **kwargs: Any) -> Any:
            now = base(getattr(self._view, self._name))
            result = inner(now, *args, **kwargs)
            setattr(self._view, self._name, now)
            base.clear(self)
            base.__iadd__(self, now)
            return self if result is now else result  # `+=`

        @functools.wraps(inner)
        def of_dict(self: Any, *args: Any, **kwargs: Any) -> Any:
            before = base(getattr(self._view, self._name))
            # Done to a stand-in for each entry, to see which the method
            # set (to the same value, too) and which it left alone.
            stood = {entry: object() for entry in before}
            now = base(stood)
            result = inner(now, *args, **kwargs)
            was = {id(mark): before[entry] for entry, mark in stood.items()}
            put = {
                entry: value
                for entry, value in now.items()
                if entry not in stood or stood[entry] is not value
            }
            self._view._changed(self._name, put, before.keys() - now.keys())
            base.clear(self)
            base.update(self, getattr(self._view, self._name))
            if result is now:
                return self  # `|=`
            if isinstance(result, tuple):  # popitem
                return tuple(was.get(id(part), part) for part in result)
            return was.get(id(result), result)

        return of_list if base is list else of_dict

    body: dict[str, Any] = {name: writing(name) for name in changes.split()}
    body["__slots__"] = ("_view", "_name")
    body["__reduce__"] = lambda self: (base, (base(self),))
    return type(f"Live{base.__name__.title()}", (base,), body)


_LIVE: dict[type, type] = {
    dict: _live(
        dict, "__setitem__ __delitem__ __ior__ clear pop popitem setdefault update"
    ),
    list: _live(
        list,
        "__setitem__ __delitem__ __iadd__ __imul__ append clear extend insert "
        "pop remove reverse sort",
    ),
}


class SettingsView:
    """The settings of one group as an object: `settings.week_start`.

    A view over the registry's declarations. It holds only the values it was
    given; a setting's name, its default and whether it exists at all are
    read from the `Setting` a plugin registered, so a setting added to the
    registry is an attribute here with nothing written twice. Values are
    kept as given: checking one is `Setting.normalize`, which the compile
    (or `ASQLConfig.validate`) applies.

    `CompileSettings(week_start="sunday")` is over ASQL's own settings;
    `CompileSettings.from_dict(values, registry=...)` over a registry with
    plugins in it. The key of one entry of a mapping (`count_alias_prefix`)
    is no argument of the constructor, which takes settings by name; it is
    filed in the mapping by `from_dict` when that is given the registry,
    and held as written otherwise (`_entry`).

    The attributes a type checker sees are the annotations generated from
    the registry (`asql/_settings_fields.py`), which is why the lookups
    below are hidden from it: with them in sight, any name would do.
    """

    GROUP: ClassVar[Group]
    _registry: Registry | None
    # What the view was given, as written, and all it holds: one mapping,
    # or one for each side of a merge that could not be filed yet (and for
    # each assignment over them), the earliest first.
    _sides: list[dict[str, Any]]

    @property
    def _values(self) -> dict[str, Any]:
        """The values by name. One side is them, and is written to; several,
        or one with a key taken back (`_Unless`), are read as ASQL's own
        settings read the keys (`_as_written`), into a mapping that is not
        the view's."""
        sides = self._sides
        if len(sides) == 1:
            return _read_by(_registry(None), sides[0])
        return _as_written(sides)

    if not TYPE_CHECKING:
        # A type checker reads the generated signature instead, which names
        # each setting: `CompileSettings(week_strat=1)` is an error there.

        def __init__(self, **values: Any) -> None:
            object.__setattr__(self, "_registry", None)
            object.__setattr__(self, "_sides", [{}])
            for name, value in values.items():
                if self._declared(name) is None:
                    # As the generated signature has it: a setting by its
                    # name. The key of one entry (`count_alias_prefix`)
                    # goes to the dialect, or through `from_dict`.
                    raise TypeError(
                        f"{type(self).__name__}() got {name!r}, which is no "
                        f"{self.GROUP} setting; they are {', '.join(self.names())}"
                    )
                self._values[name] = value

    @classmethod
    def from_dict(cls, data: dict[str, Any], registry: Registry | None = None) -> Self:
        """The settings of this group that `data` holds; other keys are left."""
        view = cls._over(registry, {})
        if registry is not None:
            # The registry in force is known: entry keys are filed by it.
            data = registry.filed(data, cls.GROUP)
        view._values.update(
            (name, value)
            for name, value in data.items()
            if view._declared(name) is not None or view._entry(name)
        )
        return view

    @classmethod
    def _over(cls, registry: Registry | None, values: dict[str, Any]) -> Self:
        """A view holding `values` as they are, names unchecked: a config
        file is read before the plugins that declare some of its keys."""
        if registry is not None and registry is _registry(None):
            registry = None  # the standard one is the default, by name
        return cls._of(registry, [values])

    @classmethod
    def _of(cls, registry: Registry | None, sides: list[dict[str, Any]]) -> Self:
        """A view of `sides`, which become its own."""
        view = cls.__new__(cls)
        object.__setattr__(view, "_registry", registry)
        object.__setattr__(view, "_sides", sides)
        return view

    @classmethod
    def names(cls, registry: Registry | None = None) -> tuple[str, ...]:
        """The settings of this group, in the order they were declared."""
        return tuple(
            name
            for name, setting in _registry(registry).settings.items()
            if setting.group == cls.GROUP
        )

    def _declared(self, name: str) -> Setting | None:
        setting = _registry(self._registry).settings.get(name)
        return setting if setting is not None and setting.group == self.GROUP else None

    def _entry(self, name: str) -> bool:
        """Whether `name` is the key of one entry of a mapping setting of
        this group (`count_alias_prefix`), as this view's registry reads it.

        Such a key is held as written. A view does not file it: the dialect
        the settings are given to does (`Registry.filed`), with the plugins
        the query is compiled with, one of which may claim the key by a
        longer suffix. `settings.alias_prefixes` read from the view shows
        it as the entry it is by the registry the view has (`_meant`).
        """
        registry = _registry(self._registry)
        form = None if name in registry.settings else registry.entry_setting(name)
        return form is not None and registry.settings[form[0]].group == self.GROUP

    def _missing(self, name: str) -> AttributeError:
        return AttributeError(
            f"{type(self).__name__} has no setting {name!r}: no plugin declares "
            f"a {self.GROUP} setting of that name"
        )

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any:
            if name.startswith("_"):
                raise AttributeError(name)
            values = self._values
            if name in values:
                value = values[name]
            else:
                setting = self._declared(name)
                if setting is None:
                    raise self._missing(name)
                value = setting.default
                if isinstance(value, (dict, list)):
                    # The declaration's own mapping is not handed out to be
                    # changed.
                    value = values[name] = copy.copy(value)
            live = _LIVE.get(type(value))
            if live is None or (
                len(self._sides) == 1
                and all(self._declared(key) is not None for key in self._sides[0])
            ):
                # One mapping of settings by name: what it holds is the
                # setting, changed in place.
                return value
            # Among sides, or beside a key that may be an entry of this
            # mapping: what the view means, as far as that is known, and a
            # change to it is told to the view.
            held = live(self._meant(name, value))
            held._view, held._name = self, name
            return held

        def __setattr__(self, name: str, value: Any) -> None:
            sides = self._sides
            if self._declared(name) is None and not any(name in side for side in sides):
                raise self._missing(name)
            if type(value) in _LIVE.values():
                value = type(value).__mro__[1](value)
            for side in sides:
                side.pop(name, None)
            if isinstance(value, dict):
                # The mapping is what it is assigned: no entry of it is
                # left from a key given before.
                self._take_back(name, None)
            # One more side, over everything given before it; in the same
            # mapping wherever that means the same.
            sides[:] = _normal(self._registry, [*sides, {name: value}])

    def _meant(self, name: str, written: Any) -> Any:
        """The mapping `name` as the view means it, as far as that is known:
        with the entries given by keys of their own (`count_alias_prefix`)
        that the view's registry, or ASQL's where it has none, files in it.
        A key only a plugin not known yet could claim stays where it was
        written."""
        if not isinstance(written, dict):
            return written
        from asql.core.settings import SettingError

        try:
            filed = _filed(_registry(self._registry), self._sides, self.GROUP)
        except SettingError:
            return written  # a key that is no text: refused when it is filed
        return filed.get(name, written)

    def _take_back(self, name: str, entry: str | None) -> None:
        """Every key as written that may be the entry `entry` of the mapping
        `name` (any entry, for None) is not given where it is that."""
        registry = _registry(self._registry)
        for side in self._sides:
            for key, given in side.items():
                value, of = (
                    (given.value, given.of)
                    if isinstance(given, _Unless)
                    else (given, frozenset())
                )
                if (
                    key not in registry.settings
                    and isinstance(value, str)
                    and _may_be(registry, key, name, entry)
                ):
                    side[key] = _Unless(value, of | {(name, entry)})

    def _changed(self, name: str, put: dict[str, Any], gone: Collection[str]) -> None:
        """Record what was done to the mapping `name` through an object read
        from this view (`_live`), and no more. The entries `put` are one
        more side that holds only them: an entry not touched means what it
        did, by key or by mapping. An entry of `gone` is given no longer,
        by a mapping or by a key of its own."""
        sides = self._sides
        for entry in gone:
            for side in sides:
                if isinstance(side.get(name), dict):
                    side[name].pop(entry, None)
            self._take_back(name, entry)
        sides[:] = _normal(self._registry, [*sides, {name: put}] if put else sides)

    def given(self) -> dict[str, Any]:
        """What differs from the declared defaults, as it was given."""
        return {
            name: value
            for name, value in self._values.items()
            if (setting := self._declared(name)) is None or value != setting.default
        }

    def to_dict(self) -> dict[str, Any]:
        """Every setting that has a plain value, for JSON. One that is unset
        (None, an empty mapping) or holds an object (`schema`) is left out."""
        values = self._values
        names = dict.fromkeys((*self.names(self._registry), *values))
        return {
            name: value
            for name in names
            if (value := values[name] if name in values else getattr(self, name))
            is not None
            and value != {}
            and isinstance(value, _PLAIN)
        }

    def merge_with(self, overrides: Self) -> Self:
        """New settings with `overrides` applied: its values that differ from
        the defaults take precedence, and mappings are merged entry by entry.

        Each side means what it means filed (`Registry.filed`: the key of
        one entry, `count_alias_prefix`, beats that entry in the mapping the
        same side gives), and the override's entries go over the base's.
        With a registry that has the plugins, whichever side has it (the
        override's when both do), that is done here. Without one the keys
        cannot be filed yet, since a plugin may claim one by a longer
        suffix: the new view holds each side as written, to be filed in
        this order by whoever has the registry (`filed_by`, which
        `ASQLConfig.validate` calls). Read meanwhile, it shows the keys as
        written, less a base's key for an entry the override gives in the
        mapping, as ASQL's own settings read the key: given to a dialect
        without plugins that files to the same.
        """
        registry = (
            self._registry if overrides._registry is None else overrides._registry
        )
        sides = [*self._written(), *overrides._written()]
        if registry is not None:
            return self._over(registry, _filed(registry, sides, self.GROUP))
        return self._of(None, _normal(None, sides))

    def _written(self) -> list[dict[str, Any]]:
        """A copy of what this view was given and that differs from the
        declared defaults, side by side."""
        return _normal(
            self._registry,
            [
                {
                    name: _own(value)
                    for name, value in side.items()
                    if (setting := self._declared(name)) is None
                    or value != setting.default
                }
                for side in self._sides
            ],
        )

    def filed_by(self, registry: Registry) -> None:
        """File the entry keys in their mappings, in place, now that
        `registry` has the plugins: the same filing a dialect does, side by
        side for a view that came from a merge. The view is of that
        registry from here on: it knows the plugins' settings by name."""
        self._sides[:] = [_filed(registry, self._written(), self.GROUP)]
        if registry is not _registry(None):
            object.__setattr__(self, "_registry", registry)
        self._sides[:] = self._written()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SettingsView) or type(other) is not type(self):
            return NotImplemented
        registry = self._registry or other._registry
        if registry is None:
            # Not filed yet: what each holds as written, which a plugin
            # neither has heard of may still read its own way.
            return self._written() == other._written()
        return _filed(
            self._registry or registry, self._written(), self.GROUP
        ) == _filed(other._registry or registry, other._written(), self.GROUP)

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        given = ", ".join(f"{name}={value!r}" for name, value in self.given().items())
        return f"{type(self).__name__}({given})"

    def __reduce__(self) -> tuple[Any, ...]:
        # A registry is not pickled (the standard library's builders are
        # local functions): the standard one is found again by name, and the
        # plugins added to it go with the view. One that registers a local
        # function or a lambda cannot, and pickle says so.
        plugins: tuple[Any, ...] = ()
        if self._registry is not None:
            standard = _registry(None).plugins
            plugins = tuple(p for p in self._registry.plugins if p not in standard)
        return _restore, (type(self), plugins, self._sides)

    def __copy__(self) -> Self:
        return self._of(
            self._registry,
            [{name: _own(v) for name, v in side.items()} for side in self._sides],
        )

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self._of(self._registry, copy.deepcopy(self._sides, memo))


class CompileSettings(SettingsView, CompileFields):
    """The settings that change the generated SQL. `asql/stdlib/settings.py`
    declares ASQL's; `asql skill` and the playground's settings form list
    them with what they do.

    They are given as keyword arguments to `asql.transpile()`, under
    `compile:` in `asql.config.yaml`, or inline:

        SET week_start = 'sunday';

        from orders
        group by week(created_at) as w (sum(amount) as revenue)
    """

    GROUP = "compile"


class StyleConfig(SettingsView, StyleFields):
    """The settings that change how SQL is written as ASQL by
    `sqlglot.transpile(..., write='asql')`. Parsing accepts every spelling,
    whatever these say."""

    GROUP = "style"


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
        from asql.plugins import load_all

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
    def _load_from_file(cls, path: Path) -> ASQLConfig:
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
    def from_dict(cls, data: dict[str, Any]) -> ASQLConfig:
        """Create from dictionary (e.g., parsed YAML/JSON).

        A key that nothing reads is an error naming it (`compile.week_strat`),
        not a setting silently left at its default. A `style:` or `compile:`
        key that is not one of ASQL's own settings may be a plugin's: it is
        checked by `validate()`, once the plugins are loaded, or here when
        the file names no plugin.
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

        # Start with preset defaults
        config = cls.from_preset(data.get("preset", "default"))
        config.dialect = data.get("dialect", "snowflake")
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

        for section in _SECTIONS:
            view: SettingsView = getattr(config, section)
            for key, value in (data.get(section) or {}).items():
                _write(view, key, value)
        if not config.plugins:
            config.validate()

        return config

    def validate(self) -> None:
        """Check the `style:` and `compile:` sections against the settings
        declared by ASQL and by the plugins the config names: an unknown
        setting or a refused value is a `ValueError` that names the key."""
        from asql.core.settings import SettingError

        registry: Registry | None = None
        where = f"{self.path}: " if self.path else "config: "
        for section in _SECTIONS:
            view: SettingsView = getattr(self, section)
            if any(view._written()) and registry is None:
                registry = _registry(None).extended(self.load_plugins())
            for name, value in view.given().items():
                assert registry is not None
                declared = registry.settings.get(name)
                form = registry.entry_setting(name) if declared is None else None
                if form is not None and registry.settings[form[0]].group == section:
                    # One entry of a mapping, under a name of its own.
                    if not isinstance(value, str):
                        raise ValueError(
                            f"{where}{section}.{name}: expected text, got {value!r}"
                        )
                    continue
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
                try:
                    # Checked here, handed on as written: the compile it is
                    # given to applies the declaration (and a validator may
                    # return another value, which it must do once).
                    registry.normalize_setting(name, value)
                except SettingError as error:
                    raise ValueError(f"{where}{section}.{name}: {error}") from None
            if registry is not None:
                # Each entry key into its mapping, now that the plugins the
                # config names are loaded.
                try:
                    view.filed_by(registry)
                except SettingError as error:
                    raise ValueError(f"{where}{section}: {error}") from None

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
        file, after `validate()` has checked it.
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


def _write(view: SettingsView, key: str, value: Any) -> None:
    """Put one key of a config section into its view, as written.

    An entry key (`count_alias_prefix: num`) is kept under its own name
    until `validate()` has the plugins the config names and files it
    (`Registry.filed`). Filed here, with ASQL's settings alone, a key that a
    plugin's longer suffix claims would be ASQL's.
    """
    (side,) = view._sides  # a section being read: one mapping, as written
    under = None
    if isinstance(value, dict):
        setting = view._declared(key)
        # What the mapping is given over: the preset's, or the default.
        under = side.get(key, setting.default if setting is not None else None)
    side[key] = {**under, **value} if isinstance(under, dict) else value
