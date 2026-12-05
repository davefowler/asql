"""Template functions: a body written in ASQL, with parameters.

`def safe_divide(a, b) = a / nullif(b, 0)` in a query file and
`plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")` in Python both come
here. Arguments are substituted on the parsed body, never in text, so
`safe_divide(x + 1, y - 1)` keeps each argument as one operand.
"""

from __future__ import annotations

import contextlib
import re
import typing as t

from sqlglot import exp
from sqlglot.tokens import Token, TokenType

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


def expand(
    name: str,
    params: t.Sequence[str],
    body: exp.Expr,
    args: t.Sequence[t.Any],
    dialect: t.Any = None,
) -> exp.Expr:
    """`body` with each parameter replaced by its argument.

    With `dialect`, the size of the result is charged to the statement's
    expansion budget before it is built (see `charge`)."""
    if len(args) != len(params):
        wanted = f"{len(params)} argument{'' if len(params) == 1 else 's'}"
        raise ASQLCompilationError(
            f"{name}() takes {wanted} ({', '.join(params) or 'none'}), got {len(args)}"
        )
    bound = {param.lower(): arg for param, arg in zip(params, args, strict=True)}
    try:
        if dialect is not None:
            charge(dialect, name, _expanded_size(body, bound), "syntax nodes")
        return _expand(name, body, bound)
    except RecursionError:
        raise too_deep(name) from None


def _is_parameter(node: exp.Expr, bound: t.Mapping[str, t.Any]) -> bool:
    return (
        isinstance(node, exp.Column)
        and not node.table
        and not node.this.quoted
        and bound.get(node.name.lower()) is not None
    )


def _expanded_size(body: exp.Expr, bound: t.Mapping[str, t.Any]) -> int:
    """How many nodes `body` has once its parameters are replaced."""
    sizes: dict[str, int] = {}
    total = 0
    for node in body.walk():
        total += 1
        if _is_parameter(node, bound):
            key = node.name.lower()
            if key not in sizes:
                sizes[key] = sum(1 for _ in bound[key].walk())
            total += sizes[key]
    return total


def _expand(name: str, body: exp.Expr, bound: t.Mapping[str, t.Any]) -> exp.Expr:

    def substitute(node: exp.Expr) -> exp.Expr:
        if _is_parameter(node, bound):
            copy = bound[node.name.lower()].copy()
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
        return tree.transform(substitute, copy=False)

    expanded = as_operand(bind(body))
    if isinstance(expanded, exp.Subquery):
        expanded.meta[SOURCE_META] = name
    return expanded


# =============================================================================
# The expansion budget
# =============================================================================
# A definition that uses another twice doubles in size with every level:
# thirty short lines can ask for a billion nodes. What the definitions of one
# statement, or the body of one `def`, expand to is therefore counted, and
# capped by the `max_def_expansion` setting.

EXPANSION_LIMIT_SETTING = "max_def_expansion"
DEFAULT_EXPANSION_LIMIT = 20_000

# On the Subquery a definition expanded to: the definition's name, which
# names the source when it is used as one without an alias (`name_sources`).
SOURCE_META = "asql_definition_source"


class _Budget:
    """What the statement being parsed under a dialect has expanded so far.
    Kept on the dialect instance: a `plugin.macro` body is parsed by a parser
    of its own, under the same dialect."""

    __slots__ = ("depth", "levels", "used")

    def __init__(self) -> None:
        self.depth = 0
        self.used = 0
        # While a `def` body is parsed: the most levels of definitions under
        # any definition the body has called so far.
        self.levels = 0


def _budget(dialect: t.Any) -> _Budget:
    budget = getattr(dialect, "_expansion_budget", None)
    if budget is None:
        budget = dialect._expansion_budget = _Budget()
    return t.cast(_Budget, budget)


@contextlib.contextmanager
def expansion_scope(dialect: t.Any) -> t.Iterator[None]:
    """One statement, or one `def`: the unit the budget is counted over.
    A scope opened inside another (a CTE's body is a statement) is part of it."""
    budget = _budget(dialect)
    if budget.depth == 0:
        budget.used = 0
    budget.depth += 1
    try:
        yield
    finally:
        budget.depth -= 1


def charge(dialect: t.Any, name: str, amount: int, unit: str) -> None:
    """Count `amount` more nodes or tokens produced by expanding `name`."""
    settings = getattr(dialect, "settings", None) or {}
    limit = settings.get(EXPANSION_LIMIT_SETTING, DEFAULT_EXPANSION_LIMIT)
    budget = _budget(dialect)
    budget.used += amount
    if limit and budget.used > int(limit):
        raise ASQLCompilationError(
            f"{name}(): the definitions used here expand to more than "
            f"{int(limit)} {unit} (the `{EXPANSION_LIMIT_SETTING}` setting). "
            "A definition that uses another one several times multiplies in "
            "size at every level: use fewer levels, or compute the shared "
            "value once in an earlier step (`extend ... as name`) and pass "
            "the column."
        )


# A definition that uses one other only grows by a little per level, but
# every level is copied again by the next, and the tree ends up deeper than
# the Python stack that prints it.
MAX_DEFINITION_LEVELS = 50


@contextlib.contextmanager
def definition_levels(dialect: t.Any, name: str) -> t.Iterator[list[int]]:
    """Around the parsing of `def name`'s body. Yields a one-item list that
    holds, afterwards, how many levels of definitions `name` stands on
    (1: it uses none); raises when that is more than MAX_DEFINITION_LEVELS."""
    budget = _budget(dialect)
    outer, budget.levels = budget.levels, 0
    levels = [0]
    try:
        yield levels
        levels[0] = budget.levels + 1
    finally:
        budget.levels = outer
    if levels[0] > MAX_DEFINITION_LEVELS:
        raise ASQLCompilationError(
            f"def {name}: definitions that use other definitions go more than "
            f"{MAX_DEFINITION_LEVELS} levels deep here. Use fewer levels: write "
            "the repeated part once, or compute it in an earlier step "
            "(`extend ... as name`) and pass the column."
        )


def note_levels(dialect: t.Any, levels: int) -> None:
    """A definition standing on `levels` levels was called."""
    budget = _budget(dialect)
    budget.levels = max(budget.levels, levels)


def too_deep(name: str) -> ASQLCompilationError:
    return ASQLCompilationError(
        f"{name}(): the definitions it uses are nested too deeply to expand. "
        "Use fewer levels of definitions calling definitions."
    )


def nested_too_deeply() -> ASQLCompilationError:
    """For a RecursionError from parsing or printing: the tree is deeper
    than the Python stack sqlglot walks it with."""
    return ASQLCompilationError(
        "The query is nested too deeply to compile: too many levels of "
        "parentheses, of nested calls, or of definitions that use other "
        "definitions. Compute the inner part in an earlier step "
        "(`extend ... as name`) and use the column."
    )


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
            raise ASQLCompilationError(f"{name}: a definition cannot call itself")
        parsing.add(key)
        try:
            tree = dialect.parse_into(exp.Expr, body)[0]
        finally:
            parsing.discard(key)
        if tree is None:
            raise ASQLCompilationError(f"{name}: empty macro body")
        return expand(name, params, tree, args, dialect)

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
        wanted = f"{len(params)} argument{'' if len(params) == 1 else 's'}"
        raise ASQLCompilationError(
            f"{name}() takes {wanted} ({', '.join(params) or 'none'}), got {len(args)}"
        )
    for param, arg in zip(params, args, strict=True):
        if not arg:
            raise ASQLCompilationError(f"{name}(): no value given for `{param}`")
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
        name = subquery.meta.get(SOURCE_META)
        parent = subquery.parent
        if (
            name
            and isinstance(parent, exp.Table)
            and not parent.alias
            and not subquery.alias
        ):
            parent.set("alias", exp.TableAlias(this=exp.to_identifier(name.lower())))
    return ast
