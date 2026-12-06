"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core.diagnostics import Declared
from asql.core.steps import ORDER_BEFORE_PROJECTION as _ORDER_BEFORE_PROJECTION
from asql.errors import ASQLCompilationError
from asql.expressions import Spine

if t.TYPE_CHECKING:
    from asql.stdlib.diagnostics import syntax as dx
else:
    # The standard library's modules import this one.
    dx = Declared("asql.stdlib.diagnostics.syntax")


def unwrap_spine(key: exp.Expr) -> exp.Expr:
    """The GROUP BY key without its spine() marker: `spine(x)` → x,
    `spine(x) as m` → `x as m`."""
    if isinstance(key, Spine):
        return key.this
    if isinstance(key, exp.Alias) and isinstance(key.this, Spine):
        return exp.Alias(this=key.this.this, alias=key.args["alias"])
    return key


def has_aggregate(node: exp.Expr) -> bool:
    """Whether `node` computes an aggregate of its own query's rows: an
    aggregate function that is not a window's and not inside a subquery."""
    for found in node.find_all(exp.AggFunc):
        current: exp.Expr = found
        while current is not node and not isinstance(
            current.parent, (exp.Window, exp.Query)
        ):
            assert current.parent is not None
            current = current.parent
        if current is node:
            return True
    return False


def _star_changes(star: exp.Expr) -> tuple[set[str], set[str]]:
    """The names a `*` with column operators does not pass through as they
    are: (those it drops or renames away, those it gives to something else)."""
    gone = {column.name for column in star.args.get("except_") or []}
    given: set[str] = set()
    for renamed in star.args.get("rename") or []:
        gone.add(renamed.this.name)
        given.add(renamed.alias)
    for replaced in star.args.get("replace") or []:
        given.add(replaced.alias)
    return gone, given


def _column_reading(select: exp.Select, column: exp.Column, reads_input: bool) -> str:
    """How `column`, in an ORDER BY key of `select`, relates to the output
    of `select`:

    - "name": the output column of that name is this very column;
    - "alias": the key reads the select's own alias of that name, which the
      output holds under the same name;
    - "input": it reads a column of the rows `select` reads, and the output
      has no column of that name, or gives the name to something else.
    """
    joined = bool(select.args.get("joins"))
    source = select.args.get("from_")
    source_name = source.this.alias_or_name if source is not None else ""
    stars = [p for p in select.expressions if p.is_star]
    named = [p for p in select.expressions if not p.is_star]
    matches = [p for p in named if p.alias_or_name == column.name]
    # An unqualified name after the projection is the projection's alias.
    of_output = not reads_input and not column.table
    if len(matches) > 1:
        return "input"
    if matches:
        projected = matches[0].unalias()
        same = (
            isinstance(projected, exp.Column)
            and projected.name == column.name
            and (
                not column.table
                or projected.table == column.table
                or (not projected.table and not joined)
            )
        )
        if same:
            return "name"
        return "alias" if of_output else "input"
    if len(stars) != 1 or not isinstance(stars[0], exp.Star):
        return "input"  # no `*`, or `orders.*, customers.*`
    gone, given = _star_changes(stars[0])
    if column.name in gone:
        return "input"
    if column.name in given:
        return "alias" if of_output else "input"
    if column.table and (joined or column.table != source_name):
        return "input"  # under `*`, another table may have the name
    return "name"


def output_reading(
    select: exp.Select, key: exp.Expr, reads_input: bool = False
) -> t.Literal["name", "carry"] | None:
    """How a query that reads the output of `select` (as a subquery, or a
    stage) can sort by `key`, an ORDER BY expression of `select`.

    - "name": by the same text, less table qualifiers. Every column in the
      key is an output column of that name, as the same column or as the
      alias the key read.
    - "carry": only by a column added to `select` for it. The key reads
      input columns, and at least one of them the output drops or gives
      the name of to something else: `orders.id` under `select amount as
      id`, `customers.id` after a join, `x` under `select x * 2 as y`.
    - None: neither. The key reads an alias and such an input column at
      once (`select x * 2 as y order by y + x`), so it is not an expression
      of the input alone that another projection could compute.

    `reads_input` says the ORDER BY was written before the projection
    (`ORDER_BEFORE_PROJECTION`): its names are input columns, never aliases.
    """
    if key.find(exp.Query):
        return "carry"
    readings = {
        _column_reading(select, column, reads_input)
        for column in key.find_all(exp.Column)
    }
    if "input" not in readings:
        return "name"
    return None if "alias" in readings else "carry"


def reads_output_by_name(
    select: exp.Select, key: exp.Expr, reads_input: bool = False
) -> bool:
    """Whether `key`, an ORDER BY expression of `select`, means the same
    read against the output of `select`: `output_reading` is "name"."""
    return output_reading(select, key, reads_input) == "name"


def read_by(source: exp.Expr) -> exp.Identifier | None:
    """The name a source of a FROM or a join is read by: its alias, else
    (for a table) its name; the node as written, quoted or not. None where
    it has neither."""
    alias = source.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else alias
    if not isinstance(name, exp.Identifier):
        table = source.this if isinstance(source, exp.Alias) else source
        name = table.this if isinstance(table, exp.Table) else None
    return name if isinstance(name, exp.Identifier) else None


def read_by_name(source: exp.Expr) -> exp.Identifier:
    """A copy of `read_by(source)`, or the name sqlglot gives it."""
    name = read_by(source)
    return name.copy() if name is not None else exp.to_identifier(source.alias_or_name)


def folded(name: exp.Expr | str) -> str:
    """A name as it is the same on every target. Two unquoted names that
    differ only in case are one column on every target (DuckDB ignores the
    case, PostgreSQL lowers it, Snowflake raises it); a quoted name is the
    same as another only where both are quoted the same. Whether a quoted
    and an unquoted name are one column depends on the target: the compile
    pass `column_operators` decides that with the target's normalisation."""
    identifier = name.this if isinstance(name, exp.Column) else name
    if isinstance(identifier, exp.Identifier):
        text = identifier.this
        return f'"{text}"' if identifier.quoted else text.lower()
    text = identifier.name if isinstance(identifier, exp.Expr) else identifier
    return str(text).lower()


def except_columns(columns: t.Iterable[exp.Expr]) -> list[exp.Column]:
    """EXCEPT list entries, qualified as written and in a stable order: one
    per name (`folded`), the column as it was first written (where it was
    written, quoted as it was)."""
    kept: dict[tuple[str, str], exp.Column] = {}
    for column in columns:
        if isinstance(column, exp.Column) and column.name:
            key = (folded(column.args.get("table") or ""), folded(column))
            kept.setdefault(key, column)
    return sorted(kept.values(), key=lambda column: (column.table, column.name))


def is_plain_star_projection(query: exp.Query) -> bool:
    """True when the query still projects a bare `*`: no columns chosen and no
    column operator (`except`, `rename`, `replace`) applied to the star."""
    expressions = query.expressions
    if len(expressions) != 1 or not isinstance(expressions[0], exp.Star):
        return False
    star = expressions[0]
    return not any(star.args.get(k) for k in ("except_", "except", "replace", "rename"))


def select_all(table: exp.Expr) -> exp.Select:
    """Create SELECT * FROM table expression.

    Every pipeline starts as this.
    """
    return exp.select("*").from_(table, copy=False)


# query.meta key: "block" once an aggregate block fixed the grouped projection, "bare"
# for a `group by k` still awaiting its select, "selected" after that select.
GROUP_STAGE = "asql_group_stage"

# query.meta key set on the pass-through `SELECT * FROM name` that `stash as name`
# leaves behind, so a following top-level `from` can start a new pipeline over it.
STASHED = "asql_stashed"

# Order.meta key: the `order by` was written before a step that set the
# projection of the same SELECT (see `asql.core.steps`, which writes such
# an ordering back where it was).
ORDER_BEFORE_PROJECTION = _ORDER_BEFORE_PROJECTION

# Alias.meta key: a projection the compiler added to carry an ORDER BY key
# out of its SELECT. It is no alias of the query's: no other projection
# reads it, and the names in it are columns of the rows read.
CARRIED_KEY = "asql_carried_key"


def helper_name(tree: exp.Expr, base: str, schema: t.Any = None) -> str:
    """A column name for the compiler's own use in `tree`'s statement:
    `base`, or `base2`, `base3`, ... It is no name written anywhere in the
    statement (a column read, an alias, a table), nor, with a schema, a
    column of any table the statement reads."""
    root = tree.root()
    taken = {identifier.name.lower() for identifier in root.find_all(exp.Identifier)}
    if schema is not None:
        for table in root.find_all(exp.Table):
            known = schema.get_table(table.name)
            if known is not None:
                taken.update(name.lower() for name in known.columns)
    name, number = base, 1
    while name.lower() in taken:
        number += 1
        name = f"{base}{number}"
    return name


def carried_key(key: exp.Expr, name: str) -> exp.Expr:
    """`key AS name`, marked as the compiler's own (`CARRIED_KEY`)."""
    carried = exp.alias_(key.copy(), name)
    carried.meta[CARRIED_KEY] = True
    return carried


# Names the pipe parser gives the stages it closes itself.
AUTO_CTE_RE = re.compile(r"__tmp\d+")


# Each dialect spells intervals differently; a structured unit lets sqlglot
# emit INTERVAL '7' DAY (BigQuery, MySQL, Trino) or INTERVAL '7 DAY' (Postgres).
def time_interval(number: str, unit: str) -> exp.Interval:
    return exp.Interval(
        this=exp.Literal.string(number), unit=exp.var(unit.upper().removesuffix("S"))
    )


def merged_with(*withs: exp.With) -> exp.With:
    """One WITH holding the CTEs of each, in order. It is RECURSIVE when one
    of them was: the keyword covers the whole list."""
    return exp.With(
        expressions=[cte for with_ in withs for cte in with_.expressions],
        recursive=any(with_.args.get("recursive") for with_ in withs) or None,
    )


def passthrough_cte_name(query: exp.Query) -> str | None:
    """Name of the CTE that `query` merely re-selects (`SELECT * FROM cte`), else None."""
    if not isinstance(query, exp.Select):
        return None
    if [type(e) for e in query.expressions] != [exp.Star]:
        return None
    if any(query.expressions[0].args.values()):
        # `* EXCLUDE (a)`, `* REPLACE (...)`, `* RENAME (...)` select columns.
        return None
    clause_keys = (
        "joins",
        "where",
        "group",
        "having",
        "qualify",
        "order",
        "limit",
        "offset",
        "distinct",
        "laterals",
        "windows",
        "sample",
    )
    if any(query.args.get(key) for key in clause_keys):
        return None
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    table = from_.this if from_ else None
    if (
        not isinstance(table, exp.Table)
        or table.alias
        or table.db
        or table.args.get("pivots")
        or table.args.get("sample")
        or not with_
        or not with_.expressions
    ):
        return None
    last_cte = with_.expressions[-1]
    if not isinstance(last_cte, exp.CTE) or last_cte.alias != table.name:
        return None
    return table.name


def pipe_cte_output_columns(query: exp.Query) -> set[str] | None:
    """Output column names when ``query`` selects from a pipeline CTE whose
    every projection is an alias or plain column; None when any is unknown
    (unaliased aggregates are named later, ``tbl.*``, set-operation bodies)."""
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    if from_ is None or with_ is None or not isinstance(from_.this, exp.Table):
        return None
    for cte in with_.expressions:
        if cte.alias != from_.this.name:
            continue
        if not isinstance(cte.this, exp.Select):
            return None
        names: set[str] = set()
        for projection in cte.this.expressions:
            named_column = isinstance(projection, exp.Column) and not isinstance(
                projection.this, exp.Star
            )
            if not (isinstance(projection, exp.Alias) or named_column):
                return None
            names.add(projection.alias_or_name)
        return names
    return None


def expression_list(p: t.Any, after: str) -> list[exp.Expr]:
    """One or more comma-separated expressions; `after` names the step for
    the error. A trailing comma or an empty list is an error, not fewer items."""
    items = [item for item in p._parse_csv(p._parse_expression) if item is not None]
    if p._prev and p._prev.token_type == TokenType.COMMA:
        trailing_comma(p)
    if not items:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after=after)
    return items


def trailing_comma(p: t.Any) -> t.NoReturn:
    """The list just read ended in a comma: point at the comma."""
    raise p.coded_error(
        dx.TRAILING_COMMA,
        token=p._prev,
        before=f"`{p._curr.text}`" if p._curr else "the end of the query",
    )


def condition(p: t.Any, after: str) -> exp.Expr:
    """The condition of `having` / `qualify`; missing is an error."""
    parsed = p._parse_assignment()
    if parsed is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a condition", after=after)
    return t.cast(exp.Expr, parsed)


# =============================================================================
# References to a table a stage has closed over
# =============================================================================
# `from t group by t.a (count(*) as n) where t.a > 1`: the `where` reads the
# stage the group by was closed into, where the table `t` is no longer in
# scope. `t.a` there means the stage's column `a`, when the stage outputs it.

# CTE.meta key: the pipeline closed this CTE as a stage.
STAGE = "asql_stage"


def _sources(select: exp.Select) -> dict[str, exp.Expr]:
    """What `select` reads, by the name its columns are qualified with."""
    from_ = select.args.get("from_")
    nodes = [from_.this] if from_ else []
    nodes += [join.this for join in select.args.get("joins") or []]
    nodes += select.args.get("laterals") or []
    return {node.alias_or_name.lower(): node for node in nodes if node.alias_or_name}


def _stage_read(select: exp.Select) -> exp.CTE | None:
    """The stage `select` reads: its FROM names a CTE the pipeline closed."""
    from_ = select.args.get("from_")
    table = from_.this if from_ else None
    if not isinstance(table, exp.Table) or table.db:
        return None
    node: exp.Expr | None = select
    while node is not None:
        with_ = node.args.get("with_")
        for cte in with_.expressions if with_ else ():
            if cte.alias == table.name:
                return t.cast(exp.CTE, cte) if cte.meta.get(STAGE) else None
        node = node.parent
    return None


def _refuse(written: str, why: str, advice: str) -> t.NoReturn:
    raise ASQLCompilationError.from_code(
        dx.CLOSED_STAGE_REFERENCE, written=written, why=why, advice=advice
    )


def _only_source_with(schema: t.Any, others: t.Iterable[exp.Expr], column: str) -> bool:
    """The schema knows every one of `others` and none has `column`."""
    from asql.schema import Schema

    if not isinstance(schema, Schema):
        return False
    for other in others:
        table = (
            schema.get_table(other.name)
            if isinstance(other, exp.Table) and isinstance(other.this, exp.Identifier)
            else None
        )
        if table is None or table.has_column(column):
            return False
    return True


def _stage_output(
    stage: exp.Expr,
    table: str,
    column: exp.Expr,
    schema: t.Any,
    written: str,
) -> exp.Expr | None:
    """The name under which the column `table.column` leaves `stage`.

    None when `stage` (and the stages it reads in turn) has no source called
    `table`: the reference is not to something the pipeline closed. Raises
    when it has one and does not output the column, or not under one name.
    """
    if not isinstance(stage, exp.Select):
        return None
    sources = _sources(stage)
    source = table
    if table not in sources:
        # Not this stage's own table: one the stage before it closed, whose
        # column then has to pass through this stage as well.
        inner = _stage_read(stage)
        passed = (
            _stage_output(inner.this, table, column, schema, written) if inner else None
        )
        if passed is None:
            return None
        source, column = stage.args["from_"].this.alias_or_name.lower(), passed
    if isinstance(column, exp.Star):
        _refuse(
            written,
            f"where the table `{table}` is no longer in scope",
            "Use `*` for the stage's columns, or name the ones to keep.",
        )

    wanted = column.name.lower()
    explicit: list[exp.Expr] = []  # this very column, as a projection
    names: list[str] = []  # what the named projections are called
    starred: list[exp.Expr] = []  # sources whose every column passes
    passes = False
    for projection in stage.expressions:
        inner_ = projection.unalias()
        if isinstance(inner_, exp.Column):
            # What this stage calls it, if it reads a stage itself.
            _repoint(inner_, schema)
        if isinstance(inner_, exp.Star) or (
            isinstance(inner_, exp.Column) and isinstance(inner_.this, exp.Star)
        ):
            star = inner_ if isinstance(inner_, exp.Star) else inner_.this
            of = "" if isinstance(inner_, exp.Star) else inner_.table.lower()
            starred += [node for name, node in sources.items() if of in ("", name)]
            excluded = any(
                dropped.name.lower() == wanted and dropped.table.lower() in ("", source)
                for dropped in star.args.get("except_") or []
            )
            passes = passes or (of in ("", source) and not excluded)
            continue
        if projection.alias_or_name:
            names.append(projection.alias_or_name.lower())
        if (
            isinstance(inner_, exp.Column)
            and inner_.name.lower() == wanted
            and inner_.table.lower() in ("", source)
        ):
            explicit.append(
                projection.args["alias"]
                if isinstance(projection, exp.Alias)
                else inner_.this
            )

    if passes:
        others = [node for node in starred if node is not sources[source]]
        if others and not _only_source_with(schema, others, wanted):
            _refuse(
                written,
                "which outputs every column of the tables it joins, and "
                f"`{wanted}` may be in more than one of them",
                f"Select it under a name of its own before that (`{written} as "
                "...`) and use that name, or use it before the stage ends.",
            )
        output: exp.Expr = column
    elif explicit:
        output = next((e for e in explicit if e.name.lower() == wanted), explicit[0])
    else:
        listed = ", ".join(names) if names and not starred else "other columns"
        _refuse(
            written,
            f"which outputs {listed}",
            "Add it to that stage (its `select` or `group by` keys), or use it "
            "before the stage ends.",
        )
    if names.count(output.name.lower()) > (0 if passes else 1):
        _refuse(
            written,
            f"which outputs more than one column named `{output.name}`",
            f"Give it a name of its own there (`{written} as ...`) and use that name.",
        )
    return output


def _repoint(column: exp.Column, schema: t.Any) -> None:
    """Point `column` at the stage that closed over its table, if one did.

    A column is looked up like SQL does: in the SELECT it is written in, then
    in the ones around it. In each, a qualifier that names one of that
    SELECT's own sources is in scope and stays. Otherwise, when that SELECT
    reads a stage and the qualifier names a table inside it, the column is
    re-pointed at the stage's output (or refused, see `_stage_output`).
    """
    table = column.table.lower()
    scope = column.find_ancestor(exp.Select) if table else None
    direct = True
    while scope is not None:
        if table in _sources(scope):
            return
        stage = _stage_read(scope)
        output = (
            _stage_output(
                stage.this, table, column.this, schema, column.sql(dialect="duckdb")
            )
            if stage
            else None
        )
        if output is not None:
            # Bare where nothing else could own the name; by the stage's
            # name next to a join or from inside a subquery.
            bare = direct and not scope.args.get("joins")
            column.set("this", output.copy())
            column.set(
                "table", None if bare else read_by_name(scope.args["from_"].this)
            )
            column.set("db", None)
            column.set("catalog", None)
            return
        # The SELECT around this one, unless this one is a CTE's body.
        outer = scope.parent
        while outer is not None and not isinstance(outer, (exp.Select, exp.CTE)):
            outer = outer.parent
        scope = outer if isinstance(outer, exp.Select) else None
        direct = False


def repoint_stage_references(statement: exp.Expr, schema: t.Any = None) -> None:
    """Point every table-qualified column whose table a stage closed over at
    that stage (see `_repoint`)."""
    if not any(cte.meta.get(STAGE) for cte in statement.find_all(exp.CTE)):
        return
    for column in list(statement.find_all(exp.Column)):
        _repoint(column, schema)
