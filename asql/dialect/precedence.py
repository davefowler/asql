"""Parentheses by precedence, for a tree that is printed as ASQL.

sqlglot prints a tree as it is: `Add(Coalesce(a, 0), b)` is `a ?? 0 + b`,
which reads back as `a ?? (0 + b)`. A tree the parser read has a `Paren`
wherever the text had one; a tree read from SQL, where `COALESCE(a, 0)` is a
call, or one a pass built, has none. `parenthesise` gives an operand its
parentheses where the operator above it binds tighter than the operand does.

One rule, from the levels of sqlglot's own expression parser: each method of
the chain `_parse_disjunction` → ... → `_parse_factor` reads the operators of
one table, takes what the next method returns for its right operand and
loops for its left one.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.parser import Parser

from asql import expressions as own

# Loosest first. `None` is `_parse_range` (IS, IN, BETWEEN, LIKE), which has
# no table of node classes.
_TABLES = (
    Parser.DISJUNCTION,
    Parser.CONJUNCTION,
    Parser.EQUALITY,
    Parser.COMPARISON,
    None,
    Parser.BITWISE,
    Parser.TERM,
    Parser.FACTOR,
    Parser.EXPONENT,
)
_LEVEL: dict[type[exp.Expr], float] = {
    node: level
    for level, table in enumerate(_TABLES)
    for node in (table or {}).values()
    if isinstance(node, type)
}
_EQUALITY, _COMPARISON = _LEVEL[exp.EQ], _LEVEL[exp.GT]
_RANGE, _BITWISE = _COMPARISON + 1, _LEVEL[exp.BitwiseAnd]
_UNARY = len(_TABLES)
_ATOM = _UNARY + 1

# `_parse_bitwise` reads these two itself, with a term on the right.
_LEVEL[exp.DPipe] = _BITWISE
_LEVEL[exp.Coalesce] = _BITWISE
_RANGES = (
    exp.Is,
    exp.In,
    exp.Between,
    exp.Like,
    exp.ILike,
    exp.SimilarTo,
    exp.RegexpLike,
    exp.Glob,
)
# ASQL's word operators (`a contains b`) are read where a comparison is,
# between two ranges, and do not chain: under `>` they need parentheses.
_WORD_OPERATORS = (
    own.TextContains,
    own.TextStartsWith,
    own.TextEndsWith,
    own.Matches,
)
# What is written before `[`: a name, a call, a parenthesis, a subscript.
_SUBSCRIPTS = (exp.Bracket, own.FirstCharacters, own.LastCharacters)
# Written after their operand, and not followed by a subscript.
_POSTFIX = (own.FirstCharacters, own.LastCharacters, exp.Cast)
# `day of week d`: a word operator before a column. sqlglot's own nodes
# for the parts are printed the same way.
_PREFIX_WORDS = (
    own.DatePart,
    exp.Day,
    exp.Month,
    exp.Quarter,
    exp.DayOfMonth,
    exp.DayOfYear,
    exp.WeekOfYear,
    exp.ConnectByRoot,
)
# Operators of other dialects that are printed as they are (`a <@ b`,
# `a << b`, `t AT TIME ZONE z`): each is read at a level of its own, so as
# an operand each is written in parentheses. (A test finds every node
# sqlglot prints as an operator and has no level here.)
_FOREIGN = (
    exp.Adjacent,
    exp.ArrayContainedBy,
    exp.ArrayContainsAll,
    exp.ArrayOverlaps,
    exp.AtTimeZone,
    exp.BitwiseLeftShift,
    exp.BitwiseRightShift,
    exp.ConvertTimezone,
    exp.ExtendsLeft,
    exp.ExtendsRight,
    exp.JSONBContainsAllTopKeys,
    exp.JSONBContainsAnyTopKeys,
    exp.JSONBContainsTopKey,
    exp.JSONBDeleteAtPath,
    exp.JSONBPathExists,
    exp.Match,
    exp.NullSafeNEQ,
    exp.Operator,
    exp.Overlaps,
    exp.Xor,
)
_LOOSEST = -1.0
# `a < b < c` is not a comparison ASQL reads (ERR-COMPARISON-CHAIN).
_COMPARISONS = (*Parser.EQUALITY.values(), *Parser.COMPARISON.values())


def _is_operator(node: exp.Expr) -> bool:
    """A two-argument COALESCE is `a ?? b`; with more it is the call."""
    return not isinstance(node, exp.Coalesce) or len(node.expressions) == 1


def level(node: exp.Expr) -> float:
    """How tightly `node` holds together as an operand."""
    if isinstance(node, _RANGES):
        return _RANGE
    if isinstance(node, _WORD_OPERATORS):
        return _COMPARISON - 0.5
    if isinstance(node, exp.Not):
        return _EQUALITY - 0.5  # `not a = b` is `not (a = b)`; fine after `and`
    if isinstance(node, (exp.Neg, *_PREFIX_WORDS)):
        return _UNARY
    if isinstance(node, _POSTFIX):
        return _ATOM - 0.5
    if type(node) in _LEVEL and _is_operator(node):
        return _LEVEL[type(node)]
    if isinstance(node, _FOREIGN):
        return _LOOSEST
    return _ATOM


def _operands(node: exp.Expr) -> list[tuple[exp.Expr | None, float]]:
    """Each operand of `node` that is written bare beside its operator,
    with the level it has to have to stay bare."""
    if isinstance(node, _RANGES):
        bare = [node.this, node.args.get("low"), node.args.get("high")]
        if not isinstance(node, (exp.Is, exp.In, exp.Between)):
            bare.append(node.expression)
        return [(operand, _BITWISE) for operand in bare]
    if isinstance(node, _WORD_OPERATORS):
        sides = (node.this, node.expression)
        if all(isinstance(side, exp.Lower) for side in sides):
            sides = (node.this.this, node.expression.this)  # `a icontains b`
        return [(side, _RANGE) for side in sides]
    if isinstance(node, _COMPARISONS):
        return [(node.this, _RANGE), (node.expression, _RANGE)]
    if isinstance(node, exp.Not):
        return [(node.this, _EQUALITY)]
    if isinstance(node, exp.Neg):
        return [(node.this, _UNARY)]
    if isinstance(node, _SUBSCRIPTS):
        return [(node.this, _ATOM)]
    if type(node) is exp.Cast:  # `x::INT`; TRY_CAST is written as a call
        return [(node.this, _ATOM - 0.5)]
    if type(node) in _LEVEL and _is_operator(node):
        level = _LEVEL[type(node)]
        right = (
            node.expressions[0] if isinstance(node, exp.Coalesce) else node.expression
        )
        return [(node.this, level), (right, level + 0.5)]
    return []


def parenthesise(
    tree: exp.Expr, coalesce_operator: bool = True, cast_operator: bool = True
) -> exp.Expr:
    """`tree` with a `Paren` around each operand that would read as part of
    another operator without one. In place; `coalesce_operator` is whether
    COALESCE is printed as `??`, `cast_operator` whether a cast is `::`."""
    for node in list(tree.walk()):
        if isinstance(node, exp.Coalesce) and not coalesce_operator:
            continue
        if type(node) is exp.Cast and not cast_operator:
            continue
        for operand, needed in _operands(node):
            if operand is None or (
                isinstance(operand, exp.Coalesce) and not coalesce_operator
            ):
                continue
            if level(operand) < needed:
                # Around the operand itself: its own operands come later in
                # this walk, and a copy would leave them outside the tree.
                paren = exp.Paren()
                operand.replace(paren)
                paren.set("this", operand)
    return tree
