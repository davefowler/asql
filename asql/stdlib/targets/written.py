"""A node of the query replaced by the SQL a target needs for it.

Every target pass puts what it wrote in place through `put`, the one place
that checks what no target's SQL may do: evaluate more often than the query
did a value that is not the same each time. It counts in the SQL generated
for the target, so a form sqlglot spells out at print time (`MAX(COALESCE(a, b), COALESCE(b, a))` for SQLite) is counted like one
a pass built, and no target is checked by being on a list.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.errors import SqlglotError

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_EVALUATES_TWICE

# Calls that give a new value each time they are evaluated, by any target's
# name for them. `now()` and CURRENT_TIMESTAMP are one value per statement
# everywhere; PostgreSQL's clock_timestamp() and timeofday(), MySQL's
# SYSDATE() and SQL Server's SYSDATETIME() family read the clock at each call.
_VOLATILE_CALLS = frozenset(
    {
        "RANDOM",
        "RAND",
        "RANDN",
        "RANDOMBLOB",
        "SETSEED",
        "UUID",
        "UUIDV4",
        "UUIDV7",
        "UUID_STRING",
        "GEN_RANDOM_UUID",
        "GENERATE_UUID",
        "UUID_GENERATE_V4",
        "NEWID",
        "CLOCK_TIMESTAMP",
        "TIMEOFDAY",
        "SYSDATE",
        "SYSDATETIME",
        "SYSTIMESTAMP",
        "NEXTVAL",
    }
)


def _why_not_twice(node: exp.Expr) -> str | None:
    """Why `node` is not the same value each time it is evaluated, or None.

    A column, a literal, `now()` (one value per statement on every target)
    and any expression of them are; repeating one costs time, not meaning.
    """
    if isinstance(node, exp.Subquery) or (
        isinstance(node, exp.Select) and not isinstance(node.parent, exp.Subquery)
    ):
        return "a subquery, which would run each time"
    if isinstance(node, (exp.Rand, exp.Randn, exp.Uuid)) or (
        isinstance(node, exp.Func)
        and (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
        in _VOLATILE_CALLS
    ):
        return "a different value each time it is evaluated"
    return None


def unrepeatable(tree: exp.Expr) -> list[exp.Expr]:
    """The values in `tree` that are not the same each time they are
    evaluated, one entry for each place one stands."""
    return [node for node in tree.walk() if _why_not_twice(node) is not None]


def _times_written(written: exp.Expr, found: exp.Expr, target: str) -> int:
    """How often `found` stands in the SQL `target` is given for `written`:
    counted in the text sqlglot generates, so what its generator repeats is
    there as often as the database will evaluate it."""
    try:
        return written.sql(dialect=target or None).count(
            found.sql(dialect=target or None)
        )
    except SqlglotError:
        # Not SQL sqlglot can write for the target, which whatever refuses
        # it says later. The tree is what there is to count.
        return sum(1 for node in written.walk() if node == found)


# ASQL's names for the calls sqlglot prints under SQL's.
_ASQL_SPELLING: dict[type[exp.Expr], str] = {exp.Rand: "random()", exp.Uuid: "uuid()"}


def _in_asql(node: exp.Expr) -> str:
    text = _ASQL_SPELLING.get(type(node)) or node.sql(dialect="asql")
    return " ".join(text.split())


# -- grouping ------------------------------------------------------------------

_ADDITIVE = (exp.Add, exp.Sub)
_MULTIPLICATIVE = (exp.Mul, exp.Div, exp.IntDiv, exp.Mod)
_ARITHMETIC = (*_ADDITIVE, *_MULTIPLICATIVE, exp.Neg)
# Binary nodes that are a name and its value, not an operator and operands.
_NOT_OPERATORS = (exp.Paren, exp.Dot, exp.Kwarg, exp.PropertyEQ)


def _is_operator(node: exp.Expr) -> bool:
    """Whether `node` is, or on some target is printed as, operands around
    an operator: what binds to its neighbours when it stands among them."""
    return isinstance(
        node, (exp.Binary, exp.Unary, exp.Between, exp.In)
    ) and not isinstance(node, _NOT_OPERATORS)


def _arithmetic_rank(node: exp.Expr) -> int:
    return (
        1
        if isinstance(node, _ADDITIVE)
        else 2
        if isinstance(node, _MULTIPLICATIVE)
        else 3
    )


def _binds_without_parentheses(parent: exp.Expr, child: exp.Expr, key: str) -> bool:
    """The pairs every database's grammar reads one way: `a OR b AND c`,
    `NOT a > b`, `a > b + c`, `a LIKE b || c`, `a + b * c`, `a - b - c` from the left. Any
    other operator inside another gets parentheses, which cost nothing."""
    if isinstance(parent, exp.In) and key != "this":
        return True  # the list is in parentheses of its own
    if isinstance(parent, exp.Or):
        return not isinstance(child, exp.Xor)
    if isinstance(parent, exp.And):
        return not isinstance(child, (exp.Or, exp.Xor))
    if isinstance(child, exp.Connector):
        return False
    if isinstance(parent, exp.Not):
        return isinstance(child, (exp.Predicate, exp.Escape))
    if isinstance(parent, exp.Escape):
        return isinstance(child, (exp.Like, exp.ILike)) and key == "this"
    if isinstance(parent, exp.DPipe):
        return isinstance(child, exp.DPipe)
    if isinstance(child, (*_ARITHMETIC, exp.DPipe)):
        # A comparison's operands: arithmetic and `||` bind before it.
        if isinstance(parent, exp.Predicate) and not isinstance(parent, exp.Func):
            return True
        if isinstance(parent, _ARITHMETIC):
            ours, theirs = _arithmetic_rank(child), _arithmetic_rank(parent)
            return ours > theirs or (ours == theirs and key == "this" and ours < 3)
    return False


def _needs_parentheses(parent: exp.Expr | None, child: exp.Expr, key: str) -> bool:
    return (
        parent is not None
        and _is_operator(parent)
        and _is_operator(child)
        and not _binds_without_parentheses(parent, child, key)
    )


def _grouped(written: exp.Expr, parent: exp.Expr | None, key: str) -> exp.Expr:
    """`written`, to stand under `parent`, with parentheses wherever an
    operator in it stands inside one that would take its operands: around
    the whole, and around each operand it was built from. The one place
    that decides it, for every form a pass writes (`STRPOS(a, b) > 0`,
    `a LIKE b`, `x = 1`), wherever the node came from."""
    inside = [
        node
        for node in written.walk()
        if node is not written
        and _needs_parentheses(node.parent, node, node.arg_key or "")
    ]
    for node in inside:
        node.replace(exp.Paren(this=node.copy()))
    if _needs_parentheses(parent, written, key):
        return exp.Paren(this=written)
    return written


def put(
    ast: exp.Expr, node: exp.Expr, written: exp.Expr, what: str, target: str
) -> exp.Expr:
    """`ast` with `written` where `node` was; `written` may be `node`
    itself, left for sqlglot to spell. Refused when the target's SQL for it
    holds more often than `node` did a value that cannot be evaluated twice;
    grouped so that it is one operand where `node` was (`_grouped`).
    """
    once = unrepeatable(node)
    for found in once:
        if _times_written(written, found, target) > once.count(found):
            raise ASQLDialectError.from_code(
                TARGET_EVALUATES_TWICE,
                node=node,
                what=what,
                target=target or "this dialect",
                value=_in_asql(found),
                reason=_why_not_twice(found),
            )
    if written is node:
        return ast
    written = _grouped(written, node.parent, node.arg_key or "")
    written.comments = node.comments
    if node is ast:
        return written
    node.replace(written)
    return ast
