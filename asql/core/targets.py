"""Functions and operators with an expansion of their own on some targets.

    @plugin.function(targets={"bigquery": lambda d: FORMAT_DATE('%A', d)})
    def weekday_name(d): return DAYNAME(d)

A function runs in the parser, where the target dialect is not known: one
query text parses to one tree, whatever it is compiled to. So the function
itself builds the expansion for every target that has no builder of its own,
and that node is what the parse-stage passes, SQL → ASQL and the visual
editor see. `asql.transpile` then swaps it for the target's expansion at the
start of the compile stage (`expand_for_target`), when the target is known.

The target's builder is given the arguments as they are in the tree by then,
not as they were written: `weekday_name(max_d)` has had its shorthand
expanded to `MAX(d)` by a parse-stage pass. To find them again, where each
argument sits inside the node the function built is recorded on that node.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass
from functools import lru_cache

from sqlglot import exp

if t.TYPE_CHECKING:
    from asql.core.context import Context
    from asql.errors import ASQLDialectError

_B = t.TypeVar("_B")

# (arguments, context) → the expansion for one target.
TargetBuilder = t.Callable[[list[exp.Expr], "Context"], exp.Expr]

TARGET_CALL_META = "asql_target_call"
# On an argument while its function runs: its position in the call.
_ARGUMENT_META = "asql_target_argument"

# The way from a built node down to one of its arguments: (arg key, index).
_Path = tuple[tuple[str, int | None], ...]


@dataclass(frozen=True)
class TargetCall:
    """On a node a function or operator with `targets` built: which one, and
    where its arguments are.

    `paths[i]` leads from the node to argument `i`; for an argument the node
    does not hold (the function left it out), `spare[i]` is a copy of it as
    written.
    """

    kind: str
    name: str
    paths: tuple[_Path | None, ...]
    spare: tuple[exp.Expr | None, ...]

    def __deepcopy__(self, memo: dict[int, t.Any]) -> TargetCall:
        return self  # never changed; see `Origin.__deepcopy__`


# Names people use for a target that sqlglot spells differently.
TARGET_ALIASES = {"postgresql": "postgres"}


# What each target's SQL has that the passes choose by, in one table (what
# sqlglot's generator knows it is asked itself: `prints`). A target that is
# not listed has none of them.
#   star_exclude     `* EXCLUDE (a)` / `* EXCEPT (a)` in a SELECT list
#                    (Redshift: "EXCLUDE column_list"; Databricks and Spark:
#                    "Star (*) clause", `except_clause`, in their SQL references)
#   arg_max          a native ARG_MAX / MAX_BY, as sqlglot spells it
#   ordered_array_agg  ARRAY_AGG(x ORDER BY k); Redshift has no ARRAY_AGG
#   no_try_cast      no cast that returns NULL on failure (Redshift has TRY_CAST)
#   regexp_flags     REGEXP_REPLACE reads a fourth argument of text as flags
#   lambda           array functions that take a lambda
#   array_subquery   ARRAY(SELECT ... FROM UNNEST(xs) AS x)
#   no_date_series   no table function that generates a series of dates
#   series_from_relation  one whose bounds can be columns of a joined relation
CAPABILITIES: dict[str, frozenset[str]] = {
    target: frozenset(has)
    for target, has in {
        "athena": {"lambda"},
        "bigquery": {"star_exclude", "arg_max"},
        "clickhouse": {"arg_max", "lambda"},
        "databricks": {"star_exclude", "arg_max", "lambda"},
        "duckdb": {
            "star_exclude",
            "arg_max",
            "regexp_flags",
            "series_from_relation",
        },
        "mysql": {"no_try_cast", "no_date_series"},
        "postgres": {
            "ordered_array_agg",
            "no_try_cast",
            "regexp_flags",
            "array_subquery",
            "series_from_relation",
        },
        "presto": {"arg_max", "lambda"},
        "redshift": {"star_exclude", "series_from_relation"},
        "snowflake": {"star_exclude", "arg_max", "lambda"},
        "spark": {"star_exclude", "arg_max", "lambda"},
        "sqlite": {"no_try_cast", "no_date_series"},
        "trino": {"arg_max", "lambda"},
        "tsql": {"no_date_series"},
    }.items()
}


def has(target: str | None, capability: str) -> bool:
    """Whether `target` is listed with `capability` (`CAPABILITIES`)."""
    return capability in CAPABILITIES.get(target or "", ())


def targets_with(capability: str) -> list[str]:
    return [target for target, caps in CAPABILITIES.items() if capability in caps]


@lru_cache(maxsize=256)
def prints(target: str, sql: str, words: str) -> bool:
    """Whether `target`'s generator writes `sql` (DuckDB's) with `words` in
    it: the clause as it is, and not a rewrite around it. True for a target
    sqlglot does not know, whose query is left to its own generator."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    try:
        written = sqlglot.parse_one(sql, read="duckdb").sql(dialect=target or None)
    except (ValueError, SqlglotError):
        return True
    return words in written.upper()


def target_name(name: t.Any) -> str:
    """The name the passes know a target dialect by, for any name `write=`
    takes; ValueError for one that is no dialect.

    A name sqlglot ships is known without loading its module; any other is
    asked of sqlglot's registry (a dialect class of the user's own).
    """
    from sqlglot.dialects.dialect import Dialect, Dialects

    if isinstance(name, str) and name.strip():
        known = TARGET_ALIASES.get(name.strip().lower(), name.strip().lower())
        if known in {dialect.value for dialect in Dialects} - {""}:
            return known
        if Dialect.get(known) is not None:
            return known
    raise ValueError(
        f"{name!r} is not a dialect: a target is named as `write=` names it "
        "('bigquery', 'postgres', 'snowflake', ...)"
    )


def named_targets(targets: t.Mapping[t.Any, _B] | None) -> dict[str, _B]:
    """`{"bigquery": fn, ("postgres", "redshift"): fn}` as target → fn, each
    name checked and resolved (`target_name`)."""
    table: dict[str, _B] = {}
    for names, build in (targets or {}).items():
        for name in (names,) if isinstance(names, str) else names:
            resolved = target_name(name)
            if resolved in table:
                raise ValueError(f"two builders for the target {resolved!r}")
            table[resolved] = build
    return table


class TargetTable(t.Generic[_B]):
    """How each target dialect does one thing: the one place that says.

        WEEK_NUMBER = TargetTable("`week of year`", {
            ("duckdb", "postgres"): extract("WEEK"),
            "bigquery": extract("ISOWEEK"),
        })
        WEEK_NUMBER.of(ctx.target, node)(operand)

    A target that is not in the table is never given another's entry: what
    runs on one database can run on the next and mean something else. It
    gets `standard`, the form that means this by the SQL standard, when the
    table has one, and is refused (`ERR-TARGET-NOT-COVERED`) when it has
    none.
    """

    def __init__(
        self,
        what: str,
        entries: t.Mapping[t.Any, _B],
        standard: _B | None = None,
    ) -> None:
        self.what = what
        self.standard = standard
        self.entries = named_targets(entries)

    def __contains__(self, target: object) -> bool:
        return target in self.entries

    def __iter__(self) -> t.Iterator[str]:
        return iter(self.entries)

    def of(self, target: str | None, node: exp.Expr | None = None) -> _B:
        """The entry of `target`, or the refusal."""
        if target in self.entries:
            return self.entries[t.cast(str, target)]
        if self.standard is not None:
            return self.standard
        raise self.refusal(target, node)

    def refusal(
        self, target: str | None, node: exp.Expr | None = None, what: str = ""
    ) -> ASQLDialectError:
        """The error for a target the table has nothing for. `what`: the one
        thing refused, where the table writes others for any target."""
        from asql.core.diagnostics import TARGET_NOT_COVERED
        from asql.errors import ASQLDialectError

        return ASQLDialectError.from_code(
            TARGET_NOT_COVERED,
            node=node,
            what=what or self.what,
            target=target or "a dialect that is not named",
            known=", ".join(sorted(self.entries)),
        )


def normalize_targets(
    targets: t.Mapping[t.Any, t.Any] | None,
    adapt: t.Callable[[t.Any], TargetBuilder],
) -> dict[str, TargetBuilder]:
    """The targets of a registration: names resolved, builders adapted to
    `build(args, ctx)`."""
    return {name: adapt(build) for name, build in named_targets(targets).items()}


def _path(root: exp.Expr, node: exp.Expr) -> _Path | None:
    steps: list[tuple[str, int | None]] = []
    while node is not root:
        parent = node.parent
        if parent is None or node.arg_key is None:
            return None
        steps.append((node.arg_key, node.index))
        node = parent
    return tuple(reversed(steps))


def _follow(node: exp.Expr, path: _Path) -> exp.Expr | None:
    for key, index in path:
        value = node.args.get(key)
        if index is not None:
            value = (
                value[index] if isinstance(value, list) and index < len(value) else None
            )
        if not isinstance(value, exp.Expr):
            return None
        node = value
    return node


def building(
    kind: str, name: str, args: t.Sequence[t.Any], build: t.Callable[[], t.Any]
) -> t.Any:
    """`build()`, with where `args` ended up in its result recorded on it.

    A builder is free to copy its arguments (sqlglot's operators do:
    `left * 1000`), so they are found by a mark and not by identity.
    """
    marked = [arg for arg in args if isinstance(arg, exp.Expr)]
    if len(marked) != len(args):
        return build()  # keyword arguments: not a call a target can rebuild
    spare = [arg.copy() for arg in marked]
    for position, arg in enumerate(marked):
        arg.meta[_ARGUMENT_META] = position
    paths: list[_Path | None] = [None] * len(marked)
    try:
        built = build()
        if not isinstance(built, exp.Expr):
            return built
        for node in built.walk():
            position = node.meta.pop(_ARGUMENT_META, None)
            if position is not None and paths[position] is None:
                paths[position] = _path(built, node)
    finally:
        for arg in marked:
            arg.meta.pop(_ARGUMENT_META, None)
    built.meta[TARGET_CALL_META] = TargetCall(
        kind,
        name,
        tuple(paths),
        tuple(
            None if path is not None else arg
            for path, arg in zip(paths, spare, strict=True)
        ),
    )
    return built


def expand_for_target(ast: exp.Expr, ctx: Context) -> exp.Expr:
    """Replace each node a function with `targets` built by the expansion its
    builder for `ctx.target` gives, if it has one."""
    builders = (
        ctx.registry.target_builders(ctx.target)
        if ctx.registry is not None and ctx.target
        else {}
    )
    if not builders:
        return ast
    # Innermost first: an outer call is rebuilt around its rebuilt arguments.
    for node in reversed([n for n in ast.walk() if TARGET_CALL_META in n.meta]):
        call: TargetCall = node.meta[TARGET_CALL_META]
        build = builders.get((call.kind, call.name))
        if build is None:
            continue
        args: list[exp.Expr] = []
        for path, spare in zip(call.paths, call.spare, strict=True):
            found = _follow(node, path) if path is not None else None
            if found is None:
                # Left out by the function, or a pass has rearranged the
                # expansion: the argument as written, or as it is now.
                found = spare if spare is not None else None
            if found is None:
                break
            args.append(found.copy())
        else:
            rebuilt = build(args, ctx)
            for key, value in node.meta.items():
                if key != TARGET_CALL_META:
                    rebuilt.meta.setdefault(key, value)
            if node.comments and not rebuilt.comments:
                rebuilt.comments = node.comments
            if node is ast:
                ast = rebuilt
            else:
                node.replace(rebuilt)
    return ast
