"""What sqlglot's generator refuses for a target, as an ASQL error.

sqlglot describes the construct in its own words ("PIVOT unsupported",
"Named columns are not supported in table alias"), and for some it gives
advice about its own API. `REFUSALS` is the table of the ones ASQL knows the
feature behind: each has a code of its own, a message that names the ASQL
feature and a fix that is ASQL the target compiles. Any other is
`ERR-TARGET-UNSUPPORTED` with sqlglot's description.

sqlglot reports everything it could not write in one error, a description
to a paragraph. One kind of refusal is reported under its code. Several
kinds are all reported, under `ERR-TARGET-UNSUPPORTED`, each as ASQL
describes it: none is hidden behind the first.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, UnsupportedError

from asql.core.diagnostics import DiagnosticDef
from asql.core.provenance import origin_of
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_INTERVAL_NEEDS_TYPE,
    TARGET_NO_EXPLODE,
    TARGET_NO_FILL,
    TARGET_NO_PIVOT,
    TARGET_UNSUPPORTED,
)


def refused(
    ast: exp.Expr, target: str, kind: type[exp.Expr], says: str
) -> list[exp.Expr]:
    """The nodes of `kind` in `ast` that sqlglot's generator for `target`
    refuses with the description `says`: each is written on its own, so a
    refusal is about the node it was made for and no other of its kind."""
    try:
        dialect = Dialect.get_or_raise(target)
    except ValueError:
        return []
    found = []
    for node in ast.find_all(kind):
        try:
            dialect.generator(unsupported_level=ErrorLevel.RAISE).generate(node.copy())
        except UnsupportedError as error:
            if says in str(error):
                found.append(node)
    return found


def _no_fields(nodes: list[exp.Expr]) -> dict[str, str] | None:
    return {}


def _a_pivot(nodes: list[exp.Expr]) -> dict[str, str] | None:
    return {} if any(not pivot.args.get("unpivot") for pivot in nodes) else None


def _asql(node: exp.Expr) -> str:
    return str(node.sql(dialect="asql"))


def _fills(function: exp.Expr, window: exp.Window) -> bool | None:
    """Whether the window is a fill backward (True) or forward (False): the
    first value that is not NULL of the rows from this one on, or the last of
    the rows up to it. None for any other window, which is no fill."""
    spec = window.args.get("spec")

    def bound(which: str) -> tuple[str, str]:
        # A side that is not there is None or "", as the frame was built,
        # and a frame the user wrote is in the case they wrote it in.
        args = spec.args if spec is not None else {}
        return (
            str(args.get(which) or "").upper(),
            str(args.get(f"{which}_side") or "").upper(),
        )

    if isinstance(function, exp.LastValue):
        # `ROWS UNBOUNDED PRECEDING` ends at the current row too.
        up_to_here = spec is None or (
            bound("start") == ("UNBOUNDED", "PRECEDING")
            and bound("end") in (("CURRENT ROW", ""), ("", ""))
        )
        return False if up_to_here else None
    if isinstance(function, exp.FirstValue) and spec is not None:
        from_here = bound("start") == ("CURRENT ROW", "") and bound("end") == (
            "UNBOUNDED",
            "FOLLOWING",
        )
        return True if from_here else None
    return None


def _a_fill(nodes: list[exp.Expr]) -> dict[str, str] | None:
    """Every fill among the refused IGNORE NULLS, as the user wrote it, with
    the running count that numbers the rows each value fills (over the
    window's own partition and order, the order turned round for a fill
    backward) and what takes the value of a run, within the window's own
    partition. None when none of them is a fill."""
    fills: list[tuple[str, str, str]] = []
    for node in nodes:
        window = node.parent
        order = window.args.get("order") if isinstance(window, exp.Window) else None
        if not isinstance(window, exp.Window) or order is None:
            continue
        backward = _fills(node.this, window)
        if backward is None:
            continue
        value = _asql(node.this.this)
        keys = [
            _asql(key.this)
            + (" desc" if bool(key.args.get("desc")) != backward else "")
            for key in order.expressions
        ]
        partition = [_asql(key) for key in window.args.get("partition_by") or []]
        over = f"order by {', '.join(keys)}"
        if partition:
            over = f"partition by {', '.join(partition)} {over}"
        origin = origin_of(window, "call")
        written = (
            origin.spell(_asql)
            if origin is not None
            else f"{'first' if backward else 'last'}_value({value} ignore nulls)"
        )
        runs = ", ".join([*partition, "{run}"])
        fills.append(
            (
                written,
                f"max({value}) over (partition by {runs})",
                f"count({value}) over ({over})",
            )
        )
    if not fills:
        return None
    # One fill numbers its runs `run`; several, `run_1`, `run_2`.
    names = ["run"] if len(fills) == 1 else [f"run_{n + 1}" for n in range(len(fills))]
    numbered = ", ".join(
        f"{count} as {name}" for (_, _, count), name in zip(fills, names, strict=True)
    )
    return {
        "written": " and ".join(f"`{written}`" for written, _, _ in fills),
        "runs": f"`extend {numbered}`",
        "taken": " and ".join(
            f"`{taken.format(run=name)}` in place of `{written}`"
            for (written, taken, _), name in zip(fills, names, strict=True)
        ),
    }


def _an_unnest(nodes: list[exp.Expr]) -> dict[str, str] | None:
    return {} if any(isinstance(alias.parent, exp.Unnest) for alias in nodes) else None


@dataclass(frozen=True)
class Refusal:
    """One description of sqlglot's and the code it is reported under.

    `says` is how the description starts or what it holds, and `kind` the
    node it is made for. `fields(nodes)` gives the fields of the message
    from the nodes of that kind that were refused, or None when none of
    them is the feature this entry is about (the description then stays
    sqlglot's).
    """

    says: str
    definition: DiagnosticDef
    kind: type[exp.Expr] | None = None
    fields: t.Callable[[list[exp.Expr]], dict[str, str] | None] = _no_fields


REFUSALS: tuple[Refusal, ...] = (
    Refusal("PIVOT unsupported", TARGET_NO_PIVOT, exp.Pivot, _a_pivot),
    # `d + INTERVAL ...` for a `d` of unknown type.
    Refusal(
        "SQLite DATE() may discard the time in interval arithmetic",
        TARGET_INTERVAL_NEEDS_TYPE,
    ),
    Refusal("does not support IGNORE NULLS", TARGET_NO_FILL, exp.IgnoreNulls, _a_fill),
    # How it refuses `UNNEST(tags) AS tag(tag)` for SQLite.
    Refusal(
        "Named columns are not supported in table alias",
        TARGET_NO_EXPLODE,
        exp.TableAlias,
        _an_unnest,
    ),
)


def _one(ast: exp.Expr, target: str | None, feature: str) -> ASQLDialectError:
    """The error for one description of sqlglot's."""
    name = target or "the target"
    for known in REFUSALS:
        if known.says not in feature:
            continue
        nodes = (
            refused(ast, target, known.kind, known.says)
            if known.kind is not None and target is not None
            else []
        )
        fields = known.fields(nodes)
        if fields is not None:
            return ASQLDialectError.from_code(
                known.definition, None, target=name, **fields
            )
    return ASQLDialectError.from_code(TARGET_UNSUPPORTED, target=name, feature=feature)


def refusal(ast: exp.Expr, target: str | None, feature: str) -> ASQLDialectError:
    """The error for `feature`, sqlglot's description of what it cannot
    write of `ast` for `target`: one description, or several with a blank
    line between them."""
    name = target or "the target"
    described = dict.fromkeys(
        part.strip() for part in feature.split("\n\n") if part.strip()
    )
    errors = [_one(ast, target, part) for part in described] or [
        _one(ast, target, feature)
    ]
    codes = {error.code for error in errors}
    if len(codes) == 1 and (len(errors) == 1 or codes != {TARGET_UNSUPPORTED.code}):
        return errors[0]
    said = []
    for part, error in zip(described, errors, strict=True):
        diagnostic = error.diagnostic
        if error.code == TARGET_UNSUPPORTED.code or diagnostic is None:
            said.append(part)
        else:
            said.append(f"{diagnostic.message}. {diagnostic.fix}".rstrip(". "))
    return ASQLDialectError.from_code(
        TARGET_UNSUPPORTED,
        target=name,
        feature="; ".join(f"({at}) {each}" for at, each in enumerate(said, 1)),
    )
