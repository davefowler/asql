"""The language installed in the skeleton.

`asql/dialect` is the skeleton: the tokenizer, the FROM-first pipeline
parser, the staging rules and the writers. What the language is (its
functions, steps, operators, passes, settings) is a registry, and this
package imports nothing of the package that builds it. The dependency runs
one way: `asql.stdlib` imports the skeleton, builds its registry and installs
itself (`asql.dialect.dialect.install`, called where `asql/stdlib/__init__.py`
ends); `import asql` imports both.

Beside the registry, the skeleton's own code asks three things of the
language, which are functions of the standard library and are handed over
with it (`Language`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

if t.TYPE_CHECKING:
    from asql.core import Registry
    from asql.core.settings import CompileSettings


class Language(t.NamedTuple):
    """A registry, and what the skeleton calls that is not a hook of it."""

    # The steps, functions, operators, passes and settings: what `ASQL`,
    # its parser and its generator are bound to.
    registry: Registry
    # The name the language gives each projection of a SELECT that has
    # none (`sum(amount)` is `sum_amount`), None where it gives none: for
    # the staging rules, which read the columns of a stage before any pass
    # has named them.
    column_names: t.Callable[[list[exp.Expr]], list[str | None]]
    # A statement with those names written on it: for a writer comparing
    # what it wrote with a tree read from SQL, which no pass has named.
    name_columns: t.Callable[[exp.Expr, CompileSettings], exp.Expr]
    # A copy of a tree with the order of each stage's rows written as the
    # compile stage writes it, and what each node is in the copy (by id):
    # for a writer that prints a query in SQL's shape. `schema` is second.
    written_out: t.Callable[[exp.Expr, t.Any], tuple[exp.Expr, dict[int, exp.Expr]]]


_installed: Language | None = None


def installed() -> Language:
    """The language `asql.stdlib` installed."""
    if _installed is None:
        raise RuntimeError(
            "the ASQL dialect has no language installed: `import asql` (or "
            "`asql.stdlib`) before using `asql.dialect`"
        )
    return _installed


def _install(language: Language) -> None:
    global _installed
    if _installed is not None:
        raise RuntimeError("a language is already installed in the ASQL dialect")
    _installed = language
