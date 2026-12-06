"""What a hook can know about the compilation it is part of."""

from __future__ import annotations

import typing as t
from dataclasses import dataclass, field
from functools import cached_property

from sqlglot import exp

from asql.core.diagnostics import Diagnostic, DiagnosticDef, ignored_codes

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
    `state` is scratch space shared by the passes of one statement.
    `diagnostics` collects the warnings reported with `warn`; every context of
    one compile call shares the list, so `asql.compile()` returns them all.
    """

    settings: t.Mapping[str, t.Any] = field(default_factory=dict)
    target: str | None = None
    registry: Registry | None = None
    state: dict[str, t.Any] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    _reported: list[Diagnostic] = field(default_factory=list, repr=False, init=False)

    @classmethod
    def from_dialect(cls, dialect: t.Any, target: str | None = None) -> Context:
        # The dialect instance lives for one compile call; hooks that run in
        # the parser and passes that run after it report into its one list.
        collected = getattr(dialect, "diagnostics", None)
        return cls(
            settings=getattr(dialect, "settings", None) or {},
            target=target,
            registry=getattr(dialect, "REGISTRY", None),
            diagnostics=collected if collected is not None else [],
        )

    def warn(
        self, definition: DiagnosticDef, node: exp.Expr | None = None, **fields: t.Any
    ) -> None:
        """Report a warning: the query compiles, and the caller is told.

        `definition` is what `plugin.diagnostic(...)` returned, `node` the
        expression it is about (for the position), `fields` the names its
        message uses. A warning named in `ignore_diagnostics` is dropped.
        """
        if definition.level != "warning":
            raise ValueError(
                f"{definition.code} is an error; raise it: "
                "raise ASQLCompilationError.from_code(...)"
            )
        if self.registry is not None and (
            self.registry.diagnostics.get(definition.code) is not definition
        ):
            raise ValueError(
                f"{definition.code} is not declared by a loaded plugin; declare "
                "it with plugin.diagnostic(...)"
            )
        if definition.code in self.ignored:
            return
        diagnostic = definition.format(node, **fields)
        # A pass that visits a node twice reports once; two statements that
        # each earn the warning report it twice (each has its own context).
        if diagnostic not in self._reported:
            self._reported.append(diagnostic)
            self.diagnostics.append(diagnostic)

    @cached_property
    def ignored(self) -> frozenset[str]:
        """The warning codes `ignore_diagnostics` silences."""
        declared = self.registry.diagnostics if self.registry is not None else {}
        return ignored_codes(self.get("ignore_diagnostics"), declared)

    def get(self, name: str, default: t.Any = None) -> t.Any:
        return self.settings.get(name, default)

    @property
    def schema(self) -> Schema | None:
        return self.settings.get("schema")

    @cached_property
    def compile(self) -> CompileSettings:
        """The settings as the `CompileSettings` object the passes take."""
        from asql.config import CompileSettings

        return CompileSettings.from_dict(dict(self.settings), registry=self.registry)

    def now(self) -> exp.Expr:
        """The current moment, typed per the `relative_date_type` setting."""
        if self.get("relative_date_type", "timestamp") == "date":
            return exp.CurrentDate()
        return exp.CurrentTimestamp()
