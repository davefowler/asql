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
from sqlglot.tokens import Token, TokenType

from asql.core.diagnostics import (
    ARGUMENT_COUNT,
    ARGUMENT_EMPTY,
    DEFINITION_RECURSION,
)
from asql.core.provenance import ORIGIN_META, Origin, origin_of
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


def _wrong_count(
    name: str, params: t.Sequence[str], given: int
) -> ASQLCompilationError:
    return ASQLCompilationError.from_code(
        ARGUMENT_COUNT,
        name=name,
        wanted=f"{len(params)} argument{'' if len(params) == 1 else 's'}",
        parameters=", ".join(params) or "none",
        count=given,
    )


def expand(
    name: str, params: t.Sequence[str], body: exp.Expr, args: t.Sequence[t.Any]
) -> exp.Expr:
    """`body` with each parameter replaced by its argument."""
    if len(args) != len(params):
        raise _wrong_count(name, params, len(args))
    bound = {param.lower(): arg for param, arg in zip(params, args, strict=True)}

    def substitute(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table:
            arg = bound.get(node.name.lower())
            if arg is not None and not node.this.quoted:
                copy = arg.copy()
                return copy if isinstance(copy, _ATOMS) else exp.Paren(this=copy)
        return node

    def bind(tree: exp.Expr) -> exp.Expr:
        tree = tree.copy()
        for node in tree.walk():
            # What the body wrote (`month(x)`) is kept on the node it expanded
            # to (see provenance); the call writes it with the arguments.
            # Done before substituting, so the arguments' own origins, which
            # may use the same names, are left alone.
            origin = origin_of(node)
            if origin is not None:
                node.meta[ORIGIN_META] = Origin(
                    origin.kind, origin.name, tuple(bind(arg) for arg in origin.args)
                )
        return tree.transform(substitute)

    return as_operand(bind(body))


def as_operand(node: exp.Expr) -> exp.Expr:
    """`node` as one operand to whatever surrounds the call that built it:
    `2 * ratio(a, b)` must not regroup into `(2 * a) / b`."""
    return node if isinstance(node, _ATOMS) else exp.Paren(this=node)


def template_builder(
    name: str, params: t.Sequence[str], body: str
) -> t.Callable[..., exp.Expr]:
    """A function builder that parses `body` with the calling dialect (so the
    body may use any function that dialect knows) and expands it.

    The body is parsed at every call: what it parses to depends on the
    dialect's settings (`7 days ago` on `relative_date_type`), and those
    differ between queries and change with an inline `SET`."""
    parsing: set[int] = set()

    def build(args: list[t.Any], dialect: t.Any) -> exp.Expr:
        key = id(dialect)
        if key in parsing:
            raise ASQLCompilationError.from_code(DEFINITION_RECURSION, name=name)
        parsing.add(key)
        try:
            tree = dialect.parse_into(exp.Expr, body)[0]
        finally:
            parsing.discard(key)
        if tree is None:
            raise ASQLCompilationError(f"{name}: empty macro body")
        return expand(name, params, tree, args)

    return build


# =============================================================================
# Step-shaped definitions: `def dedupe(keys, o) = per keys first by o`
# =============================================================================
# A step is parsed against the query built so far, so its definition cannot be
# parsed ahead of time into a tree. It is kept as tokens, and a use splices
# the body's tokens, with the arguments in place, into the pipeline.

_OPEN = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE)
_CLOSE = (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE)


def split_arguments(tokens: t.Sequence[Token]) -> list[list[Token]]:
    """The tokens between a call's parentheses, split at top-level commas."""
    if not tokens:
        return []
    groups: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.token_type in _OPEN:
            depth += 1
        elif token.token_type in _CLOSE:
            depth -= 1
        if token.token_type == TokenType.COMMA and depth == 0:
            groups.append([])
        else:
            groups[-1].append(token)
    return groups


def _encloses(tokens: t.Sequence[Token], opener: TokenType) -> bool:
    """`tokens` is one bracketed group: opens with `opener`, and that bracket
    closes at the last token."""
    if len(tokens) < 2 or tokens[0].token_type != opener:
        return False
    depth = 0
    for index, token in enumerate(tokens):
        if token.token_type in _OPEN:
            depth += 1
        elif token.token_type in _CLOSE:
            depth -= 1
            if depth == 0:
                return index == len(tokens) - 1
    return False


def _is_atom(tokens: t.Sequence[Token]) -> bool:
    """One operand as written: a single token, `(...)`, or `name(...)`."""
    if len(tokens) == 1 or _encloses(tokens, TokenType.L_PAREN):
        return True
    return len(tokens) > 2 and _encloses(tokens[1:], TokenType.L_PAREN)


def splice_argument(tokens: t.Sequence[Token]) -> list[Token]:
    """An argument's tokens as they go into a step body.

    - `[a, b]` is a list: its items are spliced in, `a, b` (a column list).
    - One operand, optionally with a leading `-` (a descending sort key),
      goes in as written.
    - Any other expression is parenthesized, so it stays one operand.
    """
    tokens = list(tokens)
    if _encloses(tokens, TokenType.L_BRACKET):
        return tokens[1:-1]
    operand = tokens[1:] if tokens[0].token_type == TokenType.DASH else tokens
    if operand and _is_atom(operand):
        return tokens
    first, last = tokens[0], tokens[-1]
    return [
        Token(TokenType.L_PAREN, "(", first.line, first.col, first.start, first.start),
        *tokens,
        Token(TokenType.R_PAREN, ")", last.line, last.col, last.end, last.end),
    ]


def substitute_tokens(
    name: str,
    params: t.Sequence[str],
    body: t.Sequence[Token],
    args: t.Sequence[t.Sequence[Token]],
) -> list[Token]:
    """`body` with each parameter token replaced by its argument's tokens."""
    if len(args) != len(params):
        raise _wrong_count(name, params, len(args))
    for param, arg in zip(params, args, strict=True):
        if not arg:
            raise ASQLCompilationError.from_code(
                ARGUMENT_EMPTY, name=name, parameter=param
            )
    bound = {
        param.lower(): splice_argument(arg)
        for param, arg in zip(params, args, strict=True)
    }
    expanded: list[Token] = []
    previous: Token | None = None
    for token in body:
        replacement = (
            bound.get(token.text.lower())
            if token.token_type == TokenType.VAR
            and not (previous and previous.token_type == TokenType.DOT)
            else None
        )
        expanded.extend(replacement if replacement is not None else [token])
        previous = token
    return expanded


def name_sources(ast: exp.Expr) -> exp.Expr:
    """Alias a definition used as a source after its name:
    `from big_orders(100)` → `FROM (...) AS big_orders`. Several warehouses
    require a derived table to have an alias.

    The alias goes on the table the call stands for, where one written with
    `as` goes, so everything that asks a source for its name gets it."""
    for subquery in ast.find_all(exp.Subquery):
        call = origin_of(subquery, "call")
        parent = subquery.parent
        if (
            call
            and isinstance(parent, exp.Table)
            and not parent.alias
            and not subquery.alias
        ):
            parent.set("alias", exp.TableAlias(this=exp.to_identifier(call.name)))
    return ast
