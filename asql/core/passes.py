"""Ordering and running AST passes."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.checked import UNREGISTERED, Hook
from asql.core.hooks import PassDef, Stage
from asql.errors import ASQLError

if t.TYPE_CHECKING:
    from asql.core.context import Context


def order_passes(passes: t.Sequence[PassDef]) -> list[PassDef]:
    """Sort passes so every `after` / `before` constraint holds.

    Registration order breaks ties, so a set of passes with no constraints
    runs exactly as registered. Raises ValueError for an unknown name, a
    pass of the other stage (the stages run one after the other, so such a
    constraint could not hold or says nothing) or a cycle: all are mistakes
    in a plugin, found when the registry is built.
    """
    by_name = {p.name: p for p in passes}
    index = {p.name: i for i, p in enumerate(passes)}
    must_follow: dict[str, set[str]] = {p.name: set() for p in passes}

    def edge(first: str, then: str, declared_by: str) -> None:
        for name in (first, then):
            if name not in by_name:
                raise ValueError(
                    f"pass {declared_by!r} is ordered against unknown pass {name!r}"
                )
        if by_name[first].stage != by_name[then].stage:
            other = then if first == declared_by else first
            raise ValueError(
                f"pass {declared_by!r} is a {by_name[declared_by].stage}-stage "
                f"pass, ordered against {other!r}, a {by_name[other].stage}-stage "
                "pass: every parse-stage pass runs before any compile-stage "
                "pass, so `after` and `before` order the passes of one stage. "
                f"Register {declared_by!r} with the stage it should run in."
            )
        must_follow[then].add(first)

    for p in passes:
        for name in p.after:
            edge(name, p.name, p.name)
        for name in p.before:
            edge(p.name, name, p.name)

    ordered: list[PassDef] = []
    placed: set[str] = set()
    remaining = list(passes)
    while remaining:
        ready = [p for p in remaining if must_follow[p.name] <= placed]
        if not ready:
            names = ", ".join(sorted(p.name for p in remaining))
            raise ValueError(f"passes are ordered in a cycle: {names}")
        chosen = min(ready, key=lambda p: index[p.name])
        ordered.append(chosen)
        placed.add(chosen.name)
        remaining.remove(chosen)
    return ordered


# In `Context.state` when the query is checked and written out as ASQL: no
# target's SQL is written, so the passes that write it are not run.
NO_TARGET = "no_target"


def run_passes(
    ast: exp.Expr, passes: t.Iterable[PassDef], stage: Stage, ctx: Context
) -> exp.Expr:
    """Run the passes of `stage` that apply to `ctx.target`, in order.

    Each is called as a hook is (`asql.core.checked`): what it returns must
    be a query when it was given one, and an exception that is not ASQL's
    is reported as the pass's own.
    """
    for p in passes:
        if p.stage != stage or not p.applies_to(ctx.target):
            continue
        hook = hook_of(p, ctx)
        try:
            result = hook.call(p.fn, ast, ctx)
            if result is not None:
                # A query stays a query; any other statement (one written
                # in SQL: a CREATE, a command) stays an expression.
                if isinstance(ast, exp.Query):
                    hook.query(result, optional=True)
                else:
                    hook.expression(result, optional=True)
        except ASQLError as error:
            # The innermost pass: a pass that runs others keeps theirs.
            if error.pass_name is None:
                error.pass_name = p.name
            raise
        if result is not None:
            ast = result
    return ast


def hook_of(declared: PassDef, ctx: Context) -> Hook:
    """How an error names the pass: by the registry in force, if there is one."""
    if ctx.registry is not None:
        return ctx.registry.hook(declared)
    return Hook(UNREGISTERED, "pass", declared.name)
