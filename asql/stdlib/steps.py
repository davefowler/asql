"""Pipeline steps that are sugar over SQL: `extend`, `per`, `sample`, ...

Each step says what its operands are, as a shape (`asql.core.shapes`) or
with a `read_*(p)` that returns a record of `asql.stdlib.operands`, and the
function of the step's name writes them onto the SELECT built so far when
the pipeline is lowered. The registrations at the bottom say how each is
staged; the clauses SQL itself has (`where`, `group by`, joins, ...) are
registered in `asql/stdlib/pipeline.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Plugin, followed_by
from asql.core.shapes import Operands
from asql.dialect.staging import (
    clauses,
    except_columns,
    is_plain_star_projection,
    passthrough_cte_name,
    reads_all_rows,
)
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.functions import SAMPLE_META
from asql.stdlib import grouping
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.diagnostics.steps import (
    RECURSE_AFTER_STEP,
    RECURSE_NEEDS_TABLE,
    RECURSE_OVER_RECURSE,
)
from asql.stdlib.operands import (
    RANKINGS,
    Grouping,
    Pairs,
    Pivoted,
    Ranked,
    Renamed,
    Replaced,
    Sample,
    Unpivoted,
    grouping_printer,
    print_per,
    print_pivot,
    print_rename,
    print_replace,
    print_sample,
    print_unpivot,
)
from asql.stdlib.shapes import sort_columns
from asql.stdlib.writing import columns, joins, sugar

if t.TYPE_CHECKING:
    from asql.dialect.lowering import Lowering
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.steps")


def extend(lowering: Lowering, query: exp.Query, added: Operands) -> exp.Query:
    """`extend expr as name, ...`: `select *, expr as name`, read as a stage."""
    return lowering.close_stage(
        query.select(exp.Star(), *added.columns, append=False, copy=False)
    )


def explode(_: Lowering, query: exp.Select, exploded: Operands) -> exp.Select:
    """A CROSS JOIN UNNEST(...) AS alias. What a target has instead
    (Snowflake's FLATTEN) is written at the compile stage."""
    alias = exploded.name
    unnest = exp.Unnest(
        expressions=[exploded.array],
        # The name is the element's: with only a table alias, DuckDB reads
        # `tag` as the row (a struct) and Snowflake has no such column.
        alias=exp.TableAlias(
            this=alias.copy(),
            columns=[alias.copy()],
        ),
    )

    return query.join(unnest, join_type="CROSS", copy=False)


# -- ranking ------------------------------------------------------------------


# The operations that add a column: the window function, and the column's
# default name.
_RANKINGS: dict[str, tuple[type[exp.Func], str]] = {
    "number": (exp.RowNumber, "row_num"),
    "rank": (exp.Rank, "rank"),
    "dense rank": (exp.DenseRank, "dense_rank"),
}


def read_per(p: ASQLParser) -> Ranked:
    """`per <keys> first|last by <ordering>` keeps one row of each key;
    `per <keys> number|rank|dense rank by <ordering> [as name]` numbers them."""
    partition: list[exp.Expr] = [c for c in p._parse_csv(p._parse_column) if c]  # type: ignore[truthy-bool]
    if not partition:
        p.raise_coded(dx.MISSING_EXPRESSION, what="one or more columns", after="per")
    for operation in (*RANKINGS, "dense_rank"):
        if p._match_text_seq(*operation.upper().split()):
            break
    else:
        p.raise_coded(
            dx.PER_OPERATION,
            found=f"`{p._curr.text}`" if p._curr else "the end of the query",
        )
    operation = operation.replace("_", " ")
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after=f"`per ... {operation}`")
    ordering: list[exp.Expr] = list(sort_columns(p))
    name = None
    if operation in _RANKINGS and p._match(TokenType.ALIAS):
        name = p._parse_id_var()
    return Ranked(partition, operation, ordering, name)


def rank(_: Lowering, query: exp.Select, ranked: t.Any) -> exp.Query:
    """`per ...`, and `deduplicate by ... order by ...`, which is `per ...
    first by ...`: the window of the operation, added as a column, or (to
    keep the first or the last row) as `QUALIFY ROW_NUMBER() OVER (...) = 1`."""
    operation = getattr(ranked, "operation", "first")
    ordering = list(ranked.ordering)
    if operation == "last":
        for ordered in ordering:
            ordered.set("desc", not ordered.args.get("desc"))
    function, default = _RANKINGS.get(operation, (exp.RowNumber, None))
    window = exp.Window(
        this=function(),
        partition_by=list(ranked.partition) or None,
        order=exp.Order(expressions=ordering),
    )
    if default is None:
        return query.qualify(window.eq(exp.Literal.number(1)), copy=False)
    aliased = exp.Alias(this=window, alias=exp.to_identifier(ranked.name or default))
    return query.select(aliased, append=True, copy=False)


def ranking(operation: str) -> t.Callable[[Lowering, exp.Select, Operands], exp.Query]:
    """The `apply` of `number by ...`, `rank by ...`, `dense rank by ...`."""

    def apply(lowering: Lowering, query: exp.Select, written: Operands) -> exp.Query:
        return rank(
            lowering, query, Ranked([], operation, written.ordering, written.name)
        )

    return apply


# -- grouping, pivoting -------------------------------------------------------


def read_spine(p: ASQLParser) -> Grouping:
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after="`spine`")
    read = grouping.read_keys_and_block(p, "spine by")
    for key in read.dimensions:
        if isinstance(key, exp.Anonymous) and key.name.lower() == "guarantee":
            column = (
                key.expressions[0].sql(dialect=p.dialect) if key.expressions else "x"
            )
            raise ASQLCompilationError.at_node(
                dx.NOT_IMPLEMENTED,
                key,
                p.sql,
                what="`guarantee(...)`, a spine over a list of values,",
                instead=f"Write `spine by {column}`, which fills in every value "
                f"the column has; values it never has can come from a table "
                "of them, joined with `?&`.",
            )
    return read


def spine_by(lowering: Lowering, query: exp.Select, written: Grouping) -> exp.Select:
    """`spine by key, ... [( aggregate, ... )]`: a `group by` whose keys are
    marked for gap filling.

        spine by month(created_at) (sum(amount))
    """
    # `quarter(d) as quarter` keeps the alias outside the Spine, so every
    # later stage (and the visual form) sees a normal aliased key.
    marked: list[exp.Expr] = [
        exp.Alias(this=Spine(this=key.this), alias=key.args["alias"])
        if isinstance(key, exp.Alias)
        else Spine(this=key)
        for key in written.dimensions
    ]
    query.set("group", exp.Group(expressions=marked))
    return grouping.project(lowering, query, marked, written.aggregates)


def read_pivot(p: ASQLParser) -> Pivoted | Unpivoted | Operands:
    p._retreat(p._index - 1)  # `_parse_pivot` starts at the keyword
    keyword = p._curr.text.lower() if p._curr else "pivot"
    node = p._parse_pivot()
    if node is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="what to pivot", after=keyword)
    # A pivot ASQL has no words for (SQL's, with several aggregates) is
    # kept as the node it is, and printed as SQL.
    return sugar.pivot_operands(node) or Operands(sql=node)


def pivot_node(written: t.Any) -> exp.Expr:
    """The PIVOT or UNPIVOT the operands of the step say."""
    if isinstance(written, Unpivoted):
        named = exp.In(this=written.name, expressions=written.columns)
        return exp.Pivot(expressions=[written.value], fields=[named], unpivot=True)
    if isinstance(written, Pivoted):
        field: exp.Expr = written.column
        if written.values is not None:
            field = exp.In(this=field, expressions=written.values)
        return exp.Pivot(expressions=[written.aggregate], fields=[field], unpivot=False)
    return t.cast(exp.Expr, written.sql)


def pivot(lowering: Lowering, query: exp.Query, written: t.Any) -> exp.Query:
    """`pivot agg by col values (...)` and `unpivot a, b into name, value`
    after other steps.

    Straight after `from table` the pivot is read with the table, as SQL
    has it. Here the rows so far become a stage and the pivot reads that:

        WITH __tmp1 AS (... joins, filters ...) SELECT * FROM __tmp1 PIVOT(...)
    """
    if passthrough_cte_name(query) is None:
        query = lowering.close_stage(query)
    query.args["from_"].this.set("pivots", [pivot_node(written)])
    return query


# -- column operators ---------------------------------------------------------


def _except_is_set_operation(p: ASQLParser) -> bool:
    """`except` with a query after it (`except from b select x`, `except
    all ...`, `except (...)`) is the set operation, as `union` and
    `intersect` are; with column names after it, it drops them."""
    following = p._tokens[p._index + 1 :]
    if following and following[0].token_type in (TokenType.ALL, TokenType.DISTINCT):
        return True
    # `except (from ...)` and `except ((from ...))`, not `except (a, b)`.
    first = next(
        (token for token in following if token.token_type != TokenType.L_PAREN), None
    )
    return first is not None and first.token_type in (
        TokenType.FROM,
        TokenType.SELECT,
        TokenType.WITH,
    )


def _pairs(
    p: ASQLParser,
    step: str,
    word: str,
    value: t.Callable[[], t.Any],
    what: str,
    pair: t.Callable[[exp.Expr, exp.Expr], t.Any],
) -> Pairs:
    """`<column> <word> <value>, ...` of `rename` and `replace`."""
    pairs: list[t.Any] = []
    while True:
        column = p._parse_column()
        if not column or not isinstance(column, exp.Column):
            p.raise_coded(dx.MISSING_NAME, what="a column name", after=step)
        if not p._match_text_seq(word.upper()):
            p.raise_coded(
                dx.MISSING_KEYWORD, keyword=word, after=f"`{step} {column.name}`"
            )
        given = value()
        if not given:
            p.raise_coded(
                dx.MISSING_NAME if word == "as" else dx.MISSING_EXPRESSION,
                what=what,
                after=f"{step} {column.name} {word}",
            )
        pairs.append(pair(column, given))
        if not p._match(TokenType.COMMA):
            return Pairs(pairs)


def _star_without(
    query: exp.Query, dropped: t.Iterable[exp.Expr], added: t.Iterable[exp.Expr] = ()
) -> exp.Query:
    """The projection of `query` with `dropped` left out of its `*` (one is
    added when it has none) and `added` after it."""
    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)
    existing = star.args.get("except_") or star.args.get("except") or []
    star.set("except_", except_columns([*existing, *dropped]))
    query.set("expressions", [*expressions, *added])
    return query


def except_(_: Lowering, query: exp.Query, written: Operands) -> exp.Query:
    """`except a, b`: the columns left out of the `*`."""
    return _star_without(query, written.columns)


def rename(_: Lowering, query: exp.Query, written: Pairs) -> exp.Query:
    """`rename old as new, ...`: the old names leave the `*`, so no column
    is there twice."""
    return _star_without(
        query,
        [each.column.copy() for each in written.columns],
        [
            exp.Alias(this=each.column.copy(), alias=each.name)
            for each in written.columns
        ],
    )


def replace(lowering: Lowering, query: exp.Query, written: Pairs) -> exp.Query:
    """`replace col with expr, ...`."""
    if any(reads_all_rows(each.expression) for each in written.columns):
        # `limit 2 replace a with sum(a) over ()`: the sum of the two rows.
        query = lowering.stage_for(query, "window")
    return _star_without(
        query,
        [each.column.copy() for each in written.columns],
        [
            exp.Alias(this=each.expression, alias=each.column.this.copy())
            for each in written.columns
        ],
    )


# -- sampling -----------------------------------------------------------------


def read_sample(p: ASQLParser) -> Sample:
    if not p._match(TokenType.NUMBER):
        p.raise_coded(dx.MISSING_NUMBER, after="sample")
    assert p._prev is not None  # _match(NUMBER) returned True: token consumed
    n = exp.Literal.number(p._prev.text)
    if p._match(TokenType.MOD):
        return Sample(n, percent=True)
    per = None
    if p._match_text_seq("PER"):
        per = p._parse_column()
        if not per:
            p.raise_coded(
                dx.MISSING_EXPRESSION, what="a column", after=f"sample {n.name} per"
            )
    return Sample(n, per=per)


# What a sample must not be merged into: it samples the rows these produce.
_SAMPLE_READS = ("group", "order", "qualify", "distinct", "limit", "offset")


def sample(lowering: Lowering, query: exp.Select, sampled: Sample) -> exp.Query:
    """Sample the rows of the query so far.

    - `sample N`: N random rows (ORDER BY RANDOM() LIMIT N)
    - `sample N%`: each row with that probability (TABLESAMPLE BERNOULLI)
    - `sample N per col`: N random rows of each `col`
    """
    n, percent = sampled.size, sampled.percent
    lowering.no_order(query)  # a sample is drawn in no order
    # `order by a limit 3 sample 2` samples the rows kept: on the same
    # SELECT the random order would be appended to the ORDER BY, and a
    # percentage would sample the table before the grouping or the join.
    if (
        any(query.args.get(clause) for clause in _SAMPLE_READS)
        or not is_plain_star_projection(query)
        or (percent and query.args.get("joins"))
        # a FROM that is pivoted, or sampled already, takes no TABLESAMPLE
        or (percent and "source" in clauses(query))
    ):
        query = lowering.close_stage(query, ordered=False)

    if percent:
        # A filter and a per-row sample commute, so the table is sampled in
        # place when the query is only `from t [where ...]`.
        query.args["from_"].this.set(
            "sample", exp.TableSample(method="BERNOULLI", percent=n)
        )
        return query

    if sampled.per is not None:
        window = exp.Window(
            this=exp.RowNumber(),
            partition_by=exp.Partition(expressions=[sampled.per]),
            order=exp.Order(expressions=[exp.Ordered(this=exp.Rand())]),
        )
        sampled_query = query.qualify(exp.LTE(this=window, expression=n), copy=False)
        sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": sampled.per.copy()}
        return lowering.no_order(lowering.close_stage(sampled_query))

    sampled_query = query.order_by(
        exp.Order(expressions=[exp.Ordered(this=exp.Rand())]), copy=False
    ).limit(n, copy=False)
    sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": None}
    return lowering.no_order(lowering.close_stage(sampled_query))


# What `recurse` cannot carry into the recursion, and how the user wrote it.
_NOT_RECURSED = {
    "joins": "a join",
    "group": "`group by`",
    "having": "`having`",
    "qualify": "`per ... first by`, `deduplicate` or `qualify`",
    "order": "`order by`",
    "limit": "`limit`",
    "offset": "`offset`",
    "distinct": "`distinct`",
    "laterals": "a lateral join",
    "windows": "a `window` clause",
}


def _recursion_source(query: exp.Query) -> exp.Table:
    """The table `recurse` walks: the query so far has to be that table and,
    at most, the `where` that picks the starting rows.

    The recursive half of the CTE reads the table again for every level, so
    anything else in the query so far cannot be kept in it; it is refused
    here, not dropped.
    """
    problem = next(
        (name for key, name in _NOT_RECURSED.items() if query.args.get(key)),
        None
        if is_plain_star_projection(query)
        else "`select`, `except`, `rename` or `replace`",
    )
    if problem or not isinstance(query, exp.Select):
        raise ASQLCompilationError.from_code(
            RECURSE_AFTER_STEP,
            # A set operation: name it, so the fix says what to move.
            problem=problem or f"the `{query.key.lower()}` and the queries it combines",
        )
    from_ = query.args.get("from_")
    source = from_.this if from_ else None
    if (
        not isinstance(source, exp.Table)
        or not isinstance(source.this, exp.Identifier)
        or any(source.args.get(key) for key in ("joins", "pivots", "sample"))
    ):
        raise ASQLCompilationError.from_code(RECURSE_NEEDS_TABLE)
    return source


# CTE.meta key: the CTE is the walk of a `recurse`; its rows have `_level`.
_WALKED = "asql_recursed"


def _walked_already(name: str, stages: exp.With | None) -> bool:
    """Whether the stage called `name` is the walk of a `recurse`, or hands
    one on as it is (`recurse(k) stash as s`)."""
    by_name = {cte.alias: cte for cte in stages.expressions} if stages else {}
    seen: set[str] = set()
    while name in by_name and name not in seen:
        seen.add(name)
        cte = by_name[name]
        if cte.meta.get(_WALKED):
            return True
        body = cte.this
        source = body.args.get("from_")
        if not (
            isinstance(body, exp.Select)
            and is_plain_star_projection(body)
            and source is not None
            and isinstance(source.this, exp.Table)
        ):
            return False
        name = source.this.name
    return False


def _recurse_starts(p: ASQLParser) -> bool:
    """`recurse(parent_id)`; `group by month recurse (sum(x) as s)`, with a
    space, is a key named `recurse` and its aggregate block."""
    word, after = p._curr, p._next
    return bool(
        after
        and after.token_type == TokenType.L_PAREN
        and (word.end + 1 == after.start or not p.parenthesis_ends_step(p._index + 1))
    )


def recurse(lowering: Lowering, query: exp.Query, walk: Operands) -> exp.Query:
    """`recurse(fk_column [, max_depth])`:

        from employees where id = 1 recurse(manager_id)
        from employees where id = 1 recurse(manager_id, 5)

    A WITH RECURSIVE CTE for hierarchical traversal: the rows the
    `where` keeps, then level by level the rows of the same table whose
    `fk_column` is the `id` of a row already found. The table is taken as
    written (schema, alias), and the stages before it stay in the WITH.
    """
    fk_col_name = walk.key.name
    max_depth = int(walk.depth.name) if walk.depth is not None else 100
    if query.args.get("limit") or query.args.get("offset"):
        # the walk is over the rows kept (in their order: the stage keeps it)
        query = lowering.close_stage(query, ordered=False)
    if lowering.built.carried:
        # The order of the stage the walk starts from (`order by x limit 3
        # where ...`): the rows of a walk come in no order. (An `order by`
        # of this SELECT, written to no effect, is refused below.)
        lowering.no_order(query)
    source = _recursion_source(query)
    lowering.no_order(query)
    where = query.args.get("where")
    earlier = query.args.get("with_")
    if _walked_already(source.name, earlier):
        raise ASQLCompilationError.from_code(RECURSE_OVER_RECURSE)

    taken = {cte.alias for cte in earlier.expressions} if earlier else set()
    cte_name = f"_recurse_{source.name}"
    while cte_name in taken:
        cte_name += "_"
    # The recursive half names the table's rows by the user's alias, else by
    # the table's initial.
    row = source.alias or source.name[0].lower()
    walked = source.copy()
    walked.set("alias", exp.TableAlias(this=exp.to_identifier(row)))

    # Anchor: SELECT *, 1 AS _level FROM table WHERE ...
    anchor_query = exp.select(
        exp.Star(), exp.Alias(this=exp.Literal.number(1), alias="_level")
    ).from_(source.copy(), copy=False)
    if where is not None:
        anchor_query.where(where.this.copy(), copy=False)

    recursive_query = (
        exp.select(
            exp.Column(this=exp.Star(), table=exp.to_identifier(row)),
            exp.Add(
                this=exp.column("_level", table=cte_name),
                expression=exp.Literal.number(1),
            ),
        )
        .from_(walked, copy=False)
        .join(
            cte_name,
            on=exp.EQ(
                this=exp.column(fk_col_name, table=row),
                expression=exp.column("id", table=cte_name),
            ),
            copy=False,
        )
        .where(
            exp.LT(
                this=exp.column("_level", table=cte_name),
                expression=exp.Literal.number(max_depth),
            ),
            copy=False,
        )
    )

    # Combine with UNION ALL
    cte_body = exp.Union(this=anchor_query, expression=recursive_query, distinct=False)
    cte_expr = exp.CTE(
        this=cte_body, alias=exp.TableAlias(this=exp.to_identifier(cte_name))
    )
    cte_expr.meta[_WALKED] = True

    # Final query: SELECT * FROM cte_name, after the stages already there
    new_query = exp.select("*").from_(cte_name, copy=False)
    ctes = [*(earlier.expressions if earlier else []), cte_expr]
    new_query.set("with_", exp.With(expressions=ctes, recursive=True))

    return lowering.no_order(new_query)


# =============================================================================
# Registrations
# =============================================================================


plugin.step(
    "EXTEND",
    writes=("window",),
    doc="Add computed columns and keep the existing ones: `extend expr as name, ...`.",
    example="from orders extend amount * 1.1 as amount_with_tax",
    shape="<columns:expressions>",
    slot="expressions",
    recognise=columns.extend,
    foreign=("derive", "mutate", "with_columns"),
)(extend)
plugin.step(
    "EXPLODE",
    writes=("joins",),
    doc="One row per element of an array column: `explode tags as tag`.",
    example="from posts explode tags as tag",
    shape="<array:term> as <name:name>",
    slot="joins",
    recognise=joins.explode,
)(explode)

plugin.step(
    "PIVOT",
    writes=("source",),
    token=TokenType.PIVOT,
    doc="Rows to columns, one per listed value: `pivot aggregate by col values "
    "('a', 'b')`, then `group by` the columns that stay as rows.",
    example=(
        "from sales pivot sum(amount) by channel values ('web', 'store') "
        "group by region"
    ),
    parse=read_pivot,
    print=print_pivot,
    slot="pivots",
    recognise=sugar.pivot,
)(pivot)
plugin.step(
    "UNPIVOT",
    writes=("source",),
    token=TokenType.UNPIVOT,
    doc="Columns to rows: `unpivot jan, feb into month, amount`.",
    example="from quarterly_metrics unpivot q1, q2, q3, q4 into quarter, value",
    parse=read_pivot,
    print=print_unpivot,
)(pivot)

# Column operators adjust the projection in place, so they may follow a limit
# and may trail a SELECT-first query. The three are found in one projection.
plugin.step(
    "EXCEPT",
    writes=("projection",),
    token=TokenType.EXCEPT,
    guard=lambda p: not _except_is_set_operation(p),
    trailing=True,
    doc="Drop the named columns and keep the rest.",
    example="from users except password_hash, internal_notes",
    shape="<columns:names>",
    slot="expressions",
    recognise=columns.column_operator,
)(except_)
plugin.step(
    "RENAME",
    writes=("projection",),
    trailing=True,
    doc="Rename columns and keep the rest: `rename old as new, ...`.",
    example="from users rename id as user_id, name as full_name",
    parse=lambda p: _pairs(
        p, "rename", "as", p._parse_id_var, "the new column name", Renamed
    ),
    print=print_rename,
)(rename)
plugin.step(
    "REPLACE",
    writes=("projection",),
    trailing=True,
    doc="Recompute a column in place and keep the rest: `replace col with expr, ...`.",
    example="from users replace email with lower(email)",
    parse=lambda p: _pairs(
        p, "replace", "with", p._parse_assignment, "an expression", Replaced
    ),
    print=print_replace,
)(replace)

plugin.step(
    "SAMPLE",
    writes=(),
    starts_with=lambda p: bool(p._next and p._next.token_type == TokenType.NUMBER),
    doc="Random rows: `sample 100` for a count, `sample 10%` for a share.",
    example="from events sample 100",
    parse=read_sample,
    print=print_sample,
    slot=("sample", "order", "qualify"),
    recognise=sugar.sample,
)(sample)

plugin.step(
    "PER",
    writes=("window",),
    doc="Within each group of rows: `per keys first by -col, -id` keeps one row "
    "per group (the second column breaks ties); `per keys number by col` (or "
    "`rank by`) numbers them.",
    example="from orders per customer_id first by -created_at",
    parse=read_per,
    print=print_per,
)(rank)
# `rank`, `number` and `spine` are a step before `by` and names elsewhere
# (`rank()`, `spine(x)`, a column `number`).
_RANKING = "by <ordering:sortcolumns> [as <name:name>]"
plugin.step(
    "NUMBER",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a row number in the given order: `number by -col [as name]`.",
    example="from orders number by -amount as position",
    shape=_RANKING,
)(ranking("number"))
plugin.step(
    "RANK",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a rank, ties sharing a rank and leaving gaps: `rank by -col [as name]`.",
    example="from orders rank by -amount as amount_rank",
    shape=_RANKING,
)(ranking("rank"))
plugin.step(
    "DENSE",
    writes=("window",),
    guard=followed_by("RANK", "BY"),
    doc="Add a rank with no gaps after ties: `dense rank by -col [as name]`.",
    example="from orders dense rank by -amount as amount_rank",
    shape=f"rank {_RANKING}",
)(ranking("dense rank"))
plugin.step(
    "DEDUPLICATE",
    writes=("window",),
    starts_with=("BY",),
    doc="Keep one row per key, the first by the ordering: `deduplicate by keys "
    "order by -col`.",
    example="from events deduplicate by user_id, event_type order by -created_at",
    shape="by <partition:columns> order by <ordering:sortcolumns>",
)(rank)

plugin.step(
    "RECURSE",
    writes=(),
    starts_with=_recurse_starts,
    doc="Walk a hierarchy down from the rows so far: "
    "`recurse(parent_key [, max_depth])`; adds a `_level` column.",
    example="from employees where id = 1 recurse(manager_id)",
    shape="( <key:column> [, <depth:whole>] )",
)(recurse)
# spine by month(date) ( aggregates ): group by, with gaps filled
plugin.step(
    "SPINE",
    writes=("group",),
    guard=followed_by("BY"),
    doc="`spine by key ( aggregate, ... )`: a `group by` that fills gaps, so "
    "every period in the range gets a row.",
    example="from orders spine by month(created_at) (sum(amount) as revenue)",
    parse=read_spine,
    print=grouping_printer("spine by"),
)(spine_by)
