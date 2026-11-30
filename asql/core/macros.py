"""Template functions: a body written in ASQL, with parameters.

`def safe_divide(a, b) = a / nullif(b, 0)` in a query file and
`plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")` in Python both come
here. Arguments are substituted on the parsed body, never in text, so
`safe_divide(x + 1, y - 1)` keeps each argument as one operand.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp

from asql.core.provenance import origin_of
from asql.errors import ASQLCompilationError

_SIGNATURE = re.compile(r"\s*([A-Za-z_]\w*)\s*\(([^()]*)\)\s*$")
_NAME = re.compile(r"[A-Za-z_]\w*$")

# Arguments that are already a single operand wherever they are placed.
_ATOMS = (
    exp.Column,
    exp.Literal,
    exp.Func,
    exp.Paren,
    exp.Null,
    exp.Boolean,
    exp.Star,
    exp.Subquery,
    exp.Window,
    exp.Cast,
)


def parse_signature(signature: str) -> tuple[str, tuple[str, ...]]:
    """`"safe_divide(a, b)"` → `("safe_divide", ("a", "b"))`."""
    match = _SIGNATURE.match(signature)
    if not match:
        raise ValueError(
            f"macro signature must look like name(a, b), got {signature!r}"
        )
    name, raw = match.groups()
    params = tuple(p.strip() for p in raw.split(",") if p.strip())
    check_params(name, params)
    return name, params


def check_params(name: str, params: t.Sequence[str]) -> None:
    for param in params:
        if not _NAME.match(param):
            raise ValueError(f"{name}: {param!r} is not a parameter name")
    if len({p.lower() for p in params}) != len(params):
        raise ValueError(f"{name}: duplicate parameter name")


def expand(
    name: str, params: t.Sequence[str], body: exp.Expr, args: t.Sequence[t.Any]
) -> exp.Expr:
    """`body` with each parameter replaced by its argument."""
    if len(args) != len(params):
        wanted = f"{len(params)} argument{'' if len(params) == 1 else 's'}"
        raise ASQLCompilationError(
            f"{name}() takes {wanted} ({', '.join(params) or 'none'}), got {len(args)}"
        )
    bound = {param.lower(): arg for param, arg in zip(params, args, strict=True)}

    def substitute(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table:
            arg = bound.get(node.name.lower())
            if arg is not None and not node.this.quoted:
                copy = arg.copy()
                return copy if isinstance(copy, _ATOMS) else exp.Paren(this=copy)
        return node

    return as_operand(body.copy().transform(substitute))


def as_operand(node: exp.Expr) -> exp.Expr:
    """`node` as one operand to whatever surrounds the call that built it:
    `2 * ratio(a, b)` must not regroup into `(2 * a) / b`."""
    return node if isinstance(node, _ATOMS) else exp.Paren(this=node)


def template_builder(
    name: str, params: t.Sequence[str], body: str
) -> t.Callable[..., exp.Expr]:
    """A function builder that parses `body` with the calling dialect on first
    use (so the body may use any function that dialect knows) and expands it."""
    parsed: dict[type, exp.Expr] = {}

    def build(args: list[t.Any], dialect: t.Any) -> exp.Expr:
        key = type(dialect)
        if key not in parsed:
            tree = dialect.parse_into(exp.Expr, body)[0]
            if tree is None:
                raise ASQLCompilationError(f"{name}: empty macro body")
            parsed[key] = tree
        return expand(name, params, parsed[key], args)

    return build


def name_sources(ast: exp.Expr) -> exp.Expr:
    """Alias a definition used as a source after its name:
    `from big_orders(100)` → `FROM (...) AS big_orders`. Several warehouses
    require a derived table to have an alias."""
    for subquery in ast.find_all(exp.Subquery):
        call = origin_of(subquery, "call")
        parent = subquery.parent
        if (
            call
            and isinstance(parent, exp.Table)
            and not parent.alias
            and not subquery.alias
        ):
            subquery.set("alias", exp.TableAlias(this=exp.to_identifier(call.name)))
    return ast
