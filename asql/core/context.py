"""What a hook can know about the compilation it is part of."""

from __future__ import annotations

import typing as t
from dataclasses import dataclass, field
from functools import cached_property

from sqlglot import exp

if t.TYPE_CHECKING:
    from asql.config import CompileSettings
    from asql.core.plugin import Registry
    from asql.schema import Schema


@dataclass
class Context:
    """Per-call state handed to passes and context-aware functions.

    `settings` is the dialect's settings mapping (constructor arguments plus
    any inline `SET`). `target` is the output dialect name, or None at parse
    stage, where it is not known. `registry` is the plugin set in force.
    `state` is scratch space shared by the
    passes of one statement.
    """

    settings: t.Mapping[str, t.Any] = field(default_factory=dict)
    target: str | None = None
    registry: Registry | None = None
    state: dict[str, t.Any] = field(default_factory=dict)

    @classmethod
    def from_dialect(cls, dialect: t.Any, target: str | None = None) -> Context:
        return cls(
            settings=getattr(dialect, "settings", None) or {},
            target=target,
            registry=getattr(dialect, "REGISTRY", None),
        )

    def get(self, name: str, default: t.Any = None) -> t.Any:
        return self.settings.get(name, default)

    @property
    def schema(self) -> Schema | None:
        return self.settings.get("schema")

    @cached_property
    def compile(self) -> CompileSettings:
        """The settings as the `CompileSettings` object the passes take."""
        from asql.config import CompileSettings

        return CompileSettings.from_dict(dict(self.settings))

    def now(self) -> exp.Expr:
        """The current moment, typed per the `relative_date_type` setting."""
        if self.get("relative_date_type", "timestamp") == "date":
            return exp.CurrentDate()
        return exp.CurrentTimestamp()

    def supports(self, feature: t.Any) -> bool:
        """Whether the target dialect has `feature`
        (an `asql.dialect_features.Feature`). False at parse stage, where no
        target is known."""
        from asql.dialect_features import check_feature

        return check_feature(feature, self.target)
