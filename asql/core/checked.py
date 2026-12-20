"""Calling a plugin's hook: what it returns is checked, what it raises is named.

A hook is somebody's Python. One that returns the wrong kind of thing (a
column from a step, text from a function) or raises `KeyError` is a mistake
in the plugin, and the error says so, with the plugin and the hook by name:

    error[ERR-PLUGIN-HOOK-RESULT]: The step `top` of the plugin `acme`
    returned a Column, not a query

The registry makes a `Hook` for each registration (`Registry.hook`); whoever
calls the hook's function calls it through that:

    hook = registry.hook(step)
    result = hook.query(hook.call(step.apply, lowering, query, operands))

What a hook raises on purpose passes through as it is: an ASQL error
(`asql.errors.ASQLError`, how a hook refuses a query), a sqlglot error (a
step reads its operands with sqlglot's parser methods, and the parser
backtracks on their `ParseError`), and the few exceptions the framework
itself raises through a hook to its own caller (`PASSES_THROUGH`).

ASQL's own features are registered through the same hooks, by plugins named
`asql` and `asql.*`. A hook of one of those that misbehaves is a fault in
ASQL, not in a plugin and not in the query: what it raises is raised as it
is, a wrong result is a `TypeError`, and the caller reports an internal
error (the command line exits 70 and says where to report it).
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.errors import SqlglotError

from asql.core.diagnostics import HOOK_RAISED, HOOK_RESULT
from asql.errors import ASQLCompilationError, ASQLError


class Signal(Exception):
    """An exception the framework raises inside a hook for its own caller to
    catch (a step's text that cannot be replayed, a JSON value of the wrong
    kind): never a plugin's mistake, so never reported as one."""


# RecursionError: a query nested too deeply, reported as such by the caller.
PASSES_THROUGH: tuple[type[BaseException], ...] = (
    ASQLError,
    SqlglotError,
    Signal,
    RecursionError,
)


def _a(value: t.Any) -> str:
    """What a value is, for a message: `None`, `a str`, `an Add`."""
    if value is None:
        return "None"
    name = type(value).__name__
    return f"{'an' if name[:1].upper() in 'AEIOU' else 'a'} {name}"


@dataclass(frozen=True)
class Hook:
    """One registration, as an error names it: the plugin that made it, the
    kind of hook, its name, and (for a hook of several functions) which
    function: a step's `print`, a function's builder for one target."""

    plugin: str
    kind: str
    name: str
    # What tells it from another of the same name: the parser method a
    # syntax layer is around.
    detail: str = ""
    part: str = ""

    @property
    def own(self) -> bool:
        """Whether the hook is ASQL's own: registered by the standard
        library or the dialect (`asql`, `asql.passes`, ...)."""
        return self.plugin == "asql" or self.plugin.startswith("asql.")

    def of(self, part: str) -> Hook:
        """This hook's function `part`: "`print` hook"."""
        return Hook(self.plugin, self.kind, self.name, self.detail, part)

    @property
    def described(self) -> str:
        text = f"{self.kind} `{self.name}`"
        if self.detail:
            text = f"{text} ({self.detail})"
        return f"{self.part} of the {text}" if self.part else text

    def _fields(self) -> dict[str, t.Any]:
        return {
            "plugin": self.plugin,
            "kind": self.kind,
            "name": self.name,
            "hook": self.described,
        }

    def raised(self, error: BaseException) -> ASQLCompilationError:
        """The error for an exception the hook raised; raise it `from error`."""
        text = str(error)
        said = f"{type(error).__name__}: {text}" if text else type(error).__name__
        return ASQLCompilationError.from_code(
            HOOK_RAISED, None, error=said, **self._fields()
        )

    def fail(self, error: BaseException) -> t.NoReturn:
        """Raise what stands for `error`, an exception the hook raised that
        is none of `PASSES_THROUGH` (call it in the `except` that caught
        it): the plugin's mistake, or for a hook of ASQL's own the
        exception itself, which is a fault in ASQL."""
        if self.own:
            raise error
        raise self.raised(error) from error

    def call(self, fn: t.Callable[..., t.Any], *args: t.Any, **kwargs: t.Any) -> t.Any:
        """`fn(*args, **kwargs)`; an exception that is not ASQL's or
        sqlglot's own is the hook's mistake, and is reported as that."""
        try:
            return fn(*args, **kwargs)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            self.fail(error)

    def wrong(self, result: t.Any, wanted: str) -> Exception:
        """The error for a result the hook may not return: the plugin's
        mistake, or for a hook of ASQL's own a `TypeError`."""
        if self.own:
            return TypeError(
                f"the {self.described} of `{self.plugin}` returned "
                f"{_a(result)}, not {wanted}"
            )
        return ASQLCompilationError.from_code(
            HOOK_RESULT, None, returned=_a(result), wanted=wanted, **self._fields()
        )

    def expression(self, result: t.Any, optional: bool = False) -> t.Any:
        """`result`, which must be a sqlglot expression (or, for a hook that
        may decline, None)."""
        if isinstance(result, exp.Expr) or (optional and result is None):
            return result
        wanted = "a sqlglot expression"
        raise self.wrong(result, f"{wanted} or None" if optional else wanted)

    def query(self, result: t.Any, optional: bool = False) -> t.Any:
        """`result`, which must be a query: a SELECT or a set operation (or,
        for a hook that may leave the query as it is, None)."""
        if isinstance(result, exp.Query) or (optional and result is None):
            return result
        wanted = "a query (a sqlglot SELECT or set operation)"
        raise self.wrong(result, f"{wanted} or None" if optional else wanted)

    def text(self, result: t.Any, optional: bool = False) -> t.Any:
        """`result`, which must be a str (or None, to decline)."""
        if isinstance(result, str) or (optional and result is None):
            return result
        raise self.wrong(result, "text (a str) or None" if optional else "text (a str)")


def is_hook_failure(error: BaseException) -> bool:
    """Whether `error` reports a plugin's hook misbehaving, and not a query
    that cannot be read or compiled: for a caller that tries a query and
    takes an ASQL error as "no" (it must let this one through)."""
    return isinstance(error, ASQLError) and error.code in (
        HOOK_RAISED.code,
        HOOK_RESULT.code,
    )


# For a hook no registry knows (a record built by hand and never registered).
UNREGISTERED = "(not registered)"
