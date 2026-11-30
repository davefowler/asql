"""Settings: one declaration per option.

A `Setting` carries its name, default, allowed values and which side of the
compiler it steers. The dialect's accepted keyword arguments, `SET name = value`
validation, and the defaults are all read from these declarations.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

Group = t.Literal["compile", "style"]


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

    def normalize(self, value: t.Any) -> t.Any:
        """Validate `value`; constrained choices come back lowercased."""
        if self.choices:
            text = str(value).lower() if value is not None else ""
            if text not in self.choices:
                raise ValueError(
                    f"Invalid value for {self.name}: '{value}' - must be {_one_of(self.choices)}"
                )
            return text
        if self.boolean and not isinstance(value, bool):
            raise ValueError(
                f"Invalid value for {self.name}: '{value}' - must be true or false"
            )
        return value


def _one_of(choices: tuple[str, ...]) -> str:
    quoted = [f"'{choice}'" for choice in choices]
    if len(quoted) == 2:
        return " or ".join(quoted)
    return ", ".join(quoted[:-1]) + f", or {quoted[-1]}"
