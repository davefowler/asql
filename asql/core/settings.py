"""Settings: one declaration per option.

A `Setting` carries its name, default, allowed values and which side of the
compiler it steers. The dialect's accepted keyword arguments, `SET name = value`
validation, and the defaults are all read from these declarations.
"""

from __future__ import annotations

import copy
import json
import typing as t
from dataclasses import dataclass

if t.TYPE_CHECKING:
    # Annotations only: the names and types of the standard settings, so a
    # type checker knows `settings.week_start` (`asql/settings_fields.py`).
    from asql._settings_fields import CompileFields, StyleFields
    from asql.core.plugin import Registry
else:
    CompileFields = StyleFields = object

Group = t.Literal["compile", "style"]


class SettingError(ValueError):
    """A setting was given a value it does not take: something in the query
    (`SET week_start = 'tuesday'`) or the call, not a fault in the compiler."""


@dataclass(frozen=True)
class Setting:
    """A named option.

    `choices` constrains a string setting (compared lowercase); `boolean`
    requires a bool. `group` is "compile" for options that change generated
    SQL and "style" for options that change how SQL is printed back as ASQL.
    `inline` marks options that are part of the documented `SET` vocabulary.
    `validate(value)` refuses a value by raising `ValueError` with the reason
    ("must be a month number, 1 to 12"); it may return the value to keep in
    its place (None keeps the one given). It runs wherever the setting is
    given a value: as an argument, in `SET`, from the config file.
    `annotation` is the Python type of its value, as source text
    (`"dict[str, str]"`), for the typed settings objects generated from the
    registry; left out, it is read off `choices` and the default.

    A setting whose default is a mapping is given as one (`alias_prefixes=
    {"count": "num"}`, or nested in the config file); inline, where a value
    is a single word, one entry is set by its path:
    `SET alias_prefixes.count = 'num'`.
    """

    name: str
    default: t.Any = None
    choices: tuple[str, ...] = ()
    boolean: bool = False
    group: Group = "compile"
    description: str = ""
    # How it is set, for generated documentation: `SET week_start = 'sunday'`.
    example: str = ""
    validate: t.Callable[[t.Any], t.Any] | None = None
    annotation: str = ""

    def __post_init__(self) -> None:
        # Choices are compared lowercase, so they are kept that way.
        object.__setattr__(
            self, "choices", tuple(choice.lower() for choice in self.choices)
        )
        if not self.annotation:
            object.__setattr__(self, "annotation", self._inferred_annotation())

    def _inferred_annotation(self) -> str:
        if self.choices:
            return f"Literal[{', '.join(json.dumps(c) for c in self.choices)}]"
        if self.boolean:
            return "bool"
        for kind, annotation in _ANNOTATIONS.items():
            if isinstance(self.default, kind):
                return annotation
        return "Any"

    def normalize(self, value: t.Any) -> t.Any:
        """Validate `value`; constrained choices come back lowercased, and a
        number written as text (an inline `SET n = 5`) comes back a number
        when the default is one. The setting's own `validate` sees the value
        after that."""
        value = self._typed(value)
        if self.validate is not None:
            try:
                kept = self.validate(value)
            except SettingError:
                raise
            except ValueError as error:
                raise SettingError(
                    f"Invalid value for {self.name}: '{value}' - {error}"
                ) from None
            if kept is not None:
                value = kept
        return value

    def _typed(self, value: t.Any) -> t.Any:
        if isinstance(self.default, dict):
            # A mapping, and of text where the declaration says so.
            if not isinstance(value, dict):
                raise SettingError(
                    f"Invalid value for {self.name}: {value!r} - must be a "
                    f"mapping, e.g. {{'name': 'value'}}"
                )
            if self.annotation == "dict[str, str]":
                for entry, text in value.items():
                    if not isinstance(text, str):
                        raise SettingError(
                            f"Invalid value for {self.name}.{entry}: {text!r} "
                            "- must be text"
                        )
            return value
        if (
            isinstance(self.default, (int, float))
            and not isinstance(self.default, bool)
            and isinstance(value, str)
        ):
            try:
                return type(self.default)(value)
            except ValueError:
                raise SettingError(
                    f"Invalid value for {self.name}: '{value}' - must be a number"
                ) from None
        if self.choices:
            text = str(value).lower() if value is not None else ""
            if text not in self.choices:
                raise SettingError(
                    f"Invalid value for {self.name}: '{value}' - must be {_one_of(self.choices)}"
                )
            return text
        if self.boolean and not isinstance(value, bool):
            raise SettingError(
                f"Invalid value for {self.name}: '{value}' - must be true or false"
            )
        return value


# The type a default implies. A None default implies nothing.
_ANNOTATIONS: dict[type, str] = {
    bool: "bool",
    int: "int",
    float: "float",
    str: "str",
    dict: "dict[str, Any]",
    list: "list[Any]",
}


def _one_of(choices: tuple[str, ...]) -> str:
    quoted = [f"'{choice}'" for choice in choices]
    if len(quoted) == 2:
        return " or ".join(quoted)
    return ", ".join(quoted[:-1]) + f", or {quoted[-1]}"


_standard: Registry | None = None


def install(registry: Registry) -> None:
    """Make `registry` the one a settings object is over when it is given
    none (`CompileSettings()`). Called by whoever installs the language
    (`asql.dialect.dialect.install`)."""
    global _standard
    _standard = registry


def standard() -> Registry:
    if _standard is None:
        raise RuntimeError(
            "no language is installed: `import asql`, or give the settings "
            "their registry (`CompileSettings.from_dict(values, registry)`)"
        )
    return _standard


def _own(value: t.Any) -> t.Any:
    """A mapping or list of settings is copied; an object (`schema`) is shared."""
    return copy.copy(value) if isinstance(value, (dict, list)) else value


_PLAIN = (str, int, float, bool, dict, list, tuple)


class SettingsView:
    """The settings of one group as an object: `settings.week_start`.

    A view over a registry's declarations: it holds the values it was given,
    by name, and reads a setting's default and whether it exists at all from
    the `Setting` a plugin registered. Values are kept as given: checking
    one is `Setting.normalize`, which the compile (or `ASQLConfig.validate`)
    applies.

    `CompileSettings(week_start="sunday")` is over the installed language's
    settings; `CompileSettings.from_dict(values, registry)` over a registry
    with plugins in it.

    The attributes a type checker sees are the annotations generated from
    the registry (`asql/_settings_fields.py`), which is why the lookups
    below are hidden from it: with them in sight, any name would do.
    """

    GROUP: t.ClassVar[Group]
    _registry: Registry
    _values: dict[str, t.Any]

    if not t.TYPE_CHECKING:
        # A type checker reads the generated signature instead, which names
        # each setting: `CompileSettings(week_strat=1)` is an error there.

        def __init__(self, **values: t.Any) -> None:
            object.__setattr__(self, "_registry", standard())
            object.__setattr__(self, "_values", {})
            for name, value in values.items():
                if self._declared(name) is None:
                    raise TypeError(
                        f"{type(self).__name__}() got {name!r}, which is no "
                        f"{self.GROUP} setting; they are {', '.join(self.names())}"
                    )
                self._values[name] = value

    @classmethod
    def from_dict(
        cls, data: t.Mapping[str, t.Any], registry: Registry | None = None
    ) -> t.Self:
        """The settings of this group that `data` holds; other keys are left."""
        view = cls.__new__(cls)
        object.__setattr__(view, "_registry", registry or standard())
        object.__setattr__(
            view,
            "_values",
            {n: _own(v) for n, v in data.items() if view._declared(n) is not None},
        )
        return view

    @classmethod
    def names(cls, registry: Registry | None = None) -> tuple[str, ...]:
        """The settings of this group, in the order they were declared."""
        return tuple(
            name
            for name, setting in (registry or standard()).settings.items()
            if setting.group == cls.GROUP
        )

    def _declared(self, name: str) -> Setting | None:
        setting = self._registry.settings.get(name)
        return setting if setting is not None and setting.group == self.GROUP else None

    def _missing(self, name: str) -> AttributeError:
        return AttributeError(
            f"{type(self).__name__} has no setting {name!r}: no plugin declares "
            f"a {self.GROUP} setting of that name"
        )

    if not t.TYPE_CHECKING:

        def __getattr__(self, name: str) -> t.Any:
            if name.startswith("_"):
                raise AttributeError(name)
            if name not in self._values:
                setting = self._declared(name)
                if setting is None:
                    raise self._missing(name)
                if not isinstance(setting.default, (dict, list)):
                    return setting.default
                # The declaration's own mapping is not handed out to be
                # changed: the view gets one of its own.
                self._values[name] = copy.copy(setting.default)
            return self._values[name]

        def __setattr__(self, name: str, value: t.Any) -> None:
            if self._declared(name) is None:
                raise self._missing(name)
            self._values[name] = value

    def given(self) -> dict[str, t.Any]:
        """What differs from the declared defaults."""
        return {
            name: value
            for name, value in self._values.items()
            if value != self._registry.settings[name].default
        }

    def to_dict(self) -> dict[str, t.Any]:
        """Every setting that has a plain value, for JSON. One that is unset
        (None, an empty mapping) or holds an object (`schema`) is left out."""
        return {
            name: value
            for name in self.names(self._registry)
            if (value := getattr(self, name)) is not None
            and value != {}
            and isinstance(value, _PLAIN)
        }

    def merge_with(self, overrides: t.Self) -> t.Self:
        """New settings with `overrides` applied: its values that differ from
        the defaults take precedence, and mappings are merged entry by entry.
        They are over whichever of the two registries has the settings of
        both (the one with the plugins)."""
        merged = {name: _own(value) for name, value in self.given().items()}
        for name, value in overrides.given().items():
            under = merged.get(name)
            if isinstance(under, dict) and isinstance(value, dict):
                value = {**under, **value}
            merged[name] = _own(value)
        ours, theirs = self._registry, overrides._registry
        if ours.settings.keys() <= theirs.settings.keys():
            return self.from_dict(merged, theirs)
        if theirs.settings.keys() <= ours.settings.keys():
            return self.from_dict(merged, ours)
        raise ValueError(
            "these settings are over different plugins: build both over one "
            "registry that has them all"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SettingsView) or type(other) is not type(self):
            return NotImplemented
        return self.given() == other.given()

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        given = ", ".join(f"{name}={value!r}" for name, value in self.given().items())
        return f"{type(self).__name__}({given})"

    def __reduce__(self) -> tuple[t.Any, ...]:
        # A registry is not pickled (the standard library's builders are
        # local functions): the installed one is found again, and the
        # plugins added to it go with the view. One that registers a local
        # function or a lambda cannot, and pickle says so.
        base = standard().plugins
        plugins = tuple(p for p in self._registry.plugins if p not in base)
        return _restore, (type(self), plugins, self._values)

    def __copy__(self) -> t.Self:
        return self.from_dict(self._values, self._registry)

    def __deepcopy__(self, memo: dict[int, t.Any]) -> t.Self:
        return self.from_dict(copy.deepcopy(self._values, memo), self._registry)


def _restore(
    cls: type[SettingsView], plugins: tuple[t.Any, ...], values: dict[str, t.Any]
) -> SettingsView:
    return cls.from_dict(values, standard().extended(plugins) if plugins else None)


class CompileSettings(SettingsView, CompileFields):
    """The settings that change the generated SQL. The standard ones are
    declared in `asql/stdlib/settings.py`; `asql skill` and the playground's
    settings form list them with what they do.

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
