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
    """

    name: str
    default: t.Any = None
    choices: tuple[str, ...] = ()
    boolean: bool = False
    group: Group = "compile"
    inline: bool = True
    description: str = ""

    def __post_init__(self) -> None:
        # Choices are compared lowercase, so they are kept that way.
        object.__setattr__(
            self, "choices", tuple(choice.lower() for choice in self.choices)
        )

    def normalize(self, value: t.Any) -> t.Any:
        """Validate `value`; constrained choices come back lowercased, and a
        number written as text (an inline `SET n = 5`) comes back a number
        when the default is one."""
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
