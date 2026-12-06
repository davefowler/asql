"""Settings: one declaration per option.

A `Setting` carries its name, default, allowed values and which side of the
compiler it steers. The dialect's accepted keyword arguments, `SET name = value`
validation, and the defaults are all read from these declarations.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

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
    """

    name: str
    default: t.Any = None
    choices: tuple[str, ...] = ()
    boolean: bool = False
    group: Group = "compile"
    inline: bool = True
    description: str = ""
    # How it is set, for generated documentation: `SET week_start = 'sunday'`.
    example: str = ""
    validate: t.Callable[[t.Any], t.Any] | None = None

    def __post_init__(self) -> None:
        # Choices are compared lowercase, so they are kept that way.
        object.__setattr__(
            self, "choices", tuple(choice.lower() for choice in self.choices)
        )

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


def _one_of(choices: tuple[str, ...]) -> str:
    quoted = [f"'{choice}'" for choice in choices]
    if len(quoted) == 2:
        return " or ".join(quoted)
    return ", ".join(quoted[:-1]) + f", or {quoted[-1]}"
