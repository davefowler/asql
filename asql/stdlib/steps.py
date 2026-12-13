"""Pipeline steps that are sugar over SQL: `extend`, `per`, `sample`, ...

Each step is two halves (`asql.core.hooks.StepDef`): `read_*(p)` takes its
operands from the tokens after the keyword, and the function of the step's
name writes them onto the SELECT built so far when the pipeline is lowered.
The registrations at the bottom say how each is staged; the clauses SQL
itself has (`where`, `group by`, joins, ...) are registered in
`asql/stdlib/pipeline.py`.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Plugin, followed_by
from asql.dialect.staging import (
    clauses,
    end_stage_order,
    except_columns,
    expression_list,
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
from asql.stdlib.writing import columns, grouping as written_grouping, joins, sugar

if t.TYPE_CHECKING:
    from asql.dialect.lowering import Lowering
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.steps")


def extend(lowering: Lowering, query: exp.Query, added: list[exp.Expr]) -> exp.Query:
    """`extend expr as name, ...`: `select *, expr as name`, read as a stage."""
    return lowering.close_stage(
        query.select(exp.Star(), *added, append=False, copy=False)
    )


@dataclass
class Exploded:
    """`explode <array> as <name>`."""

    array: exp.Expr
    name: exp.Expr


def read_explode(p: ASQLParser) -> Exploded:
    array_expr = p._parse_unary()
    if not array_expr:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after="explode")

    if not p._match(TokenType.ALIAS):  # AS
        p.raise_coded(dx.MISSING_KEYWORD, keyword="as", after="`explode <expression>`")

    alias = p._parse_id_var()
    if alias is None:
        p.raise_coded(dx.MISSING_NAME, what="an alias name", after="explode ... as")
    return Exploded(array_expr, alias)


def explode(_: Lowering, query: exp.Select, exploded: Exploded) -> exp.Select:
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


@dataclass
class Ranked:
    """What the ranking steps read: `[per <keys>] <operation> by <ordering>
    [as <name>]`.

    - `function`: the window function, and `name` the column it is added
      as; None for `first` / `last` / `deduplicate`, which keep one row.
    - `partition`: the `per` columns, if any.
    - `ordering`: the keys, already reversed for `last`.
    """

    function: type[exp.Func] | None
    ordering: list[exp.Ordered]
    partition: list[exp.Expr]
    name: exp.Identifier | str | None = None


# The operations of `per`, and the steps of their own: words → (window
# function, the column's default name).
_RANKINGS: dict[tuple[str, ...], tuple[type[exp.Func], str]] = {
    ("NUMBER",): (exp.RowNumber, "row_num"),
    ("RANK",): (exp.Rank, "rank"),
    ("DENSE", "RANK"): (exp.DenseRank, "dense_rank"),
    ("DENSE_RANK",): (exp.DenseRank, "dense_rank"),
}


def _columns(p: ASQLParser, after: str) -> list[exp.Expr]:
    found: list[exp.Expr] = [c for c in p._parse_csv(p._parse_column) if c]  # type: ignore[truthy-bool]
    if not found:
        p.raise_coded(dx.MISSING_EXPRESSION, what="one or more columns", after=after)
    return found


def read_per(p: ASQLParser) -> Ranked:
    """`per <keys> first|last by <ordering>` keeps one row of each key;
    `per <keys> number|rank|dense rank by <ordering> [as name]` numbers them."""
    partition = _columns(p, "per")
    for word, reverse in (("FIRST", False), ("LAST", True)):
        if p._match_text_seq(word):
            ordering = _by_ordering(p, f"`per ... {word.lower()}`")
            if reverse:
                for ordered in ordering:
                    ordered.set("desc", not ordered.args.get("desc"))
            return Ranked(None, ordering, partition)
    for words in _RANKINGS:
        if p._match_text_seq(*words):
            return read_ranking(words, f"per ... {' '.join(words).lower()}", partition)(
                p
            )
    p.raise_coded(
        dx.PER_OPERATION,
        found=f"`{p._curr.text}`" if p._curr else "the end of the query",
    )


def read_ranking(
    words: tuple[str, ...], written: str, partition: t.Sequence[exp.Expr] = ()
) -> t.Callable[[ASQLParser], Ranked]:
    """The `parse` half of `number by ...`, `rank by ...`: `by <ordering>
    [as name]`, after the operation's words (`written`, for a message)."""
    function, default = _RANKINGS[words]

    def parse(p: ASQLParser) -> Ranked:
        ordering = _by_ordering(p, f"`{written}`")
        return Ranked(
            function, ordering, list(partition), _alias_after_as(p) or default
        )

    return parse


def read_dense_rank(p: ASQLParser) -> Ranked:
    """`dense rank by ...`: the keyword is `dense`."""
    if not p._match_text_seq("RANK"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="rank", after="`dense`")
    return read_ranking(("DENSE", "RANK"), "dense rank")(p)


def read_deduplicate(p: ASQLParser) -> Ranked:
    """`deduplicate by <cols> order by <ordering>`: `per <cols> first by
    <ordering>`."""
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after="`deduplicate`")
    partition = _columns(p, "deduplicate by")
    if not p._match(TokenType.ORDER_BY) and not p._match_text_seq("ORDER", "BY"):
        p.raise_coded(
            dx.MISSING_KEYWORD,
            keyword="order by",
            after="the columns of `deduplicate by`",
        )
    return Ranked(None, _order_columns(p), partition)


def rank(_: Lowering, query: exp.Select, ranked: Ranked) -> exp.Query:
    """The window of a ranking step: added as a column, or (for a step that
    keeps the first row) as `QUALIFY ROW_NUMBER() OVER (...) = 1`."""
    window = exp.Window(
        this=(ranked.function or exp.RowNumber)(),
        partition_by=ranked.partition or None,
        order=exp.Order(expressions=ranked.ordering),
    )
    if ranked.function is None:
        return query.qualify(window.eq(exp.Literal.number(1)), copy=False)
    aliased = exp.Alias(this=window, alias=exp.to_identifier(ranked.name))
    return query.select(aliased, append=True, copy=False)


def _by_ordering(p: ASQLParser, after: str) -> list[exp.Ordered]:
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after=after)
    return _order_columns(p)


def _order_columns(p: ASQLParser) -> list[exp.Ordered]:
    """The ordering of a ranking step: `-col`, `col desc`, and more of them
    after commas (`first by -order_date, -id`)."""
    ordering: list[exp.Ordered] = []
    while True:
        dashed = descending = bool(p._match(TokenType.DASH))
        column = p._parse_column()
        if column is None:
            p.raise_coded(
                dx.MISSING_EXPRESSION,
                what="a column to order by",
                after="`,`" if ordering else "by",
            )
        word = p._curr
        if p._match(TokenType.DESC) or p._match(TokenType.ASC):
            if dashed:
                # `-col desc`: descending said twice, or `-(col desc)`.
                raise p.coded_error(
                    dx.ORDER_DIRECTION_TWICE,
                    token=word,
                    column=column.sql(dialect="asql"),
                    word=word.text.lower(),
                )
            descending = word.token_type == TokenType.DESC
        ordering.append(exp.Ordered(this=column, desc=descending))
        if not p._match(TokenType.COMMA):
            return ordering


def _alias_after_as(p: ASQLParser) -> exp.Identifier | None:
    """Parse optional AS alias, as written (quoted or not)."""
    if p._match(TokenType.ALIAS):
        alias_expr = p._parse_id_var()
        return alias_expr if isinstance(alias_expr, exp.Identifier) else None
    return None


# -- grouping, pivoting -------------------------------------------------------


def read_spine(p: ASQLParser) -> grouping.Grouping:
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after="`spine`")
    return grouping.read_keys_and_block(p, "spine by")


def spine_by(
    lowering: Lowering, query: exp.Select, written: grouping.Grouping
) -> exp.Select:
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
        for key in written.keys
    ]
    query.set("group", exp.Group(expressions=marked))
    return grouping.project(lowering, query, marked, written.aggregates)


def read_pivot(p: ASQLParser) -> exp.Expr:
    p._retreat(p._index - 1)  # `_parse_pivot` starts at the keyword
    keyword = p._curr.text.lower() if p._curr else "pivot"
    node = p._parse_pivot()
    if node is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="what to pivot", after=keyword)
    return t.cast(exp.Expr, node)


def pivot(lowering: Lowering, query: exp.Query, node: exp.Expr) -> exp.Query:
    """`pivot agg by col values (...)` and `unpivot a, b into name, value`
    after other steps.

    Straight after `from table` the pivot is read with the table, as SQL
    has it. Here the rows so far become a stage and the pivot reads that:

        WITH __tmp1 AS (... joins, filters ...) SELECT * FROM __tmp1 PIVOT(...)
    """
    if passthrough_cte_name(query) is None:
        query = lowering.close_stage(query)
    query.args["from_"].this.set("pivots", [node])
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


def read_except(p: ASQLParser) -> list[exp.Expr]:
    """`except a, b`, or `except (a, b)` as SQL has it."""
    wrapped = p._match(TokenType.L_PAREN)
    columns = p._parse_csv(p._parse_column)
    if wrapped:
        p._match_r_paren()
    # Anything but a column name would be left out of the list, and the
    # query would compile with the column still there.
    if not columns or not all(isinstance(c, exp.Column) and c.name for c in columns):
        p.raise_coded(dx.MISSING_NAME, what="one or more column names", after="except")
    return columns


def _pairs(
    p: ASQLParser, step: str, word: str, value: t.Callable[[], t.Any], what: str
) -> list[tuple[exp.Column, exp.Expr]]:
    """`<column> <word> <value>, ...` of `rename` and `replace`."""
    pairs: list[tuple[exp.Column, exp.Expr]] = []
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
        pairs.append((column, given))
        if not p._match(TokenType.COMMA):
            return pairs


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


def except_(_: Lowering, query: exp.Query, columns: list[exp.Expr]) -> exp.Query:
    """`except a, b`: the columns left out of the `*`."""
    return _star_without(query, columns)


def rename(
    _: Lowering, query: exp.Query, pairs: list[tuple[exp.Column, exp.Expr]]
) -> exp.Query:
    """`rename old as new, ...`: the old names leave the `*`, so no column
    is there twice."""
    return _star_without(
        query,
        [old.copy() for old, _ in pairs],
        [exp.Alias(this=old.copy(), alias=new) for old, new in pairs],
    )


def replace(
    lowering: Lowering, query: exp.Query, pairs: list[tuple[exp.Column, exp.Expr]]
) -> exp.Query:
    """`replace col with expr, ...`."""
    if any(reads_all_rows(value) for _, value in pairs):
        # `limit 2 replace a with sum(a) over ()`: the sum of the two rows.
        query = lowering.stage_for(query, "window")
    return _star_without(
        query,
        [column.copy() for column, _ in pairs],
        [exp.Alias(this=value, alias=column.this.copy()) for column, value in pairs],
    )


# -- sampling -----------------------------------------------------------------


@dataclass
class Sample:
    """`sample N`, `sample N%`, `sample N per col`."""

    size: exp.Expr
    percent: bool = False
    per: exp.Expr | None = None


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
    # `order by a sample 2` samples the ordered rows: on the same SELECT the
    # random order would be appended to the ORDER BY, and a percentage would
    # sample the table before the grouping or the join.
    if (
        any(query.args.get(clause) for clause in _SAMPLE_READS)
        or not is_plain_star_projection(query)
        or (percent and query.args.get("joins"))
        # a FROM that is pivoted, or sampled already, takes no TABLESAMPLE
        or (percent and "source" in clauses(query))
    ):
        query = lowering.close_stage(query, ordered=False)
    end_stage_order(query)  # a sample is drawn in no order

    if percent:
        # A filter and a per-row sample commute, so the table is sampled in
        # place when the query is only `from t [where ...]`.
        query.args["from_"].this.set(
            "sample", exp.TableSample(method="BERNOULLI", percent=n)
        )
        return _in_no_order(query)

    if sampled.per is not None:
        window = exp.Window(
            this=exp.RowNumber(),
            partition_by=exp.Partition(expressions=[sampled.per]),
            order=exp.Order(expressions=[exp.Ordered(this=exp.Rand())]),
        )
        sampled_query = query.qualify(exp.LTE(this=window, expression=n), copy=False)
        sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": sampled.per.copy()}
        return _in_no_order(lowering.close_stage(sampled_query))

    sampled_query = query.order_by(
        exp.Order(expressions=[exp.Ordered(this=exp.Rand())]), copy=False
    ).limit(n, copy=False)
    sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": None}
    return _in_no_order(lowering.close_stage(sampled_query))


def _in_no_order(query: exp.Query) -> exp.Query:
    """The rows of a step that are in no order (a sample is drawn in none, a
    walk returns its rows in none), though the step declares no part that
    ends one: the SELECT is marked so (`staging.ORDER_ENDED`), and lowering
    does not look for an order to keep there."""
    end_stage_order(query)
    return query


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


@dataclass
class Walk:
    """`recurse(<foreign key> [, <max depth>])`."""

    key: exp.Expr
    depth: int = 100


def read_recurse(p: ASQLParser) -> Walk:
    if not p._match(TokenType.L_PAREN):
        p.raise_coded(dx.MISSING_OPEN_PAREN, after="recurse")

    fk_column = p._parse_column()
    if not fk_column:
        p.raise_coded(dx.MISSING_NAME, what="the foreign-key column", after="recurse(")

    max_depth = 100
    if p._match(TokenType.COMMA):
        depth = (
            p._curr.text if p._curr and p._curr.token_type == TokenType.NUMBER else ""
        )
        if not depth.isdigit():
            p.raise_coded(dx.MISSING_NUMBER, after=f"recurse({fk_column.name},")
        max_depth = int(depth)
        p._advance()

    if not p._match(TokenType.R_PAREN):
        p.raise_coded(dx.UNCLOSED, closer=")", opened="`recurse(`")
    return Walk(fk_column, max_depth)


def recurse(lowering: Lowering, query: exp.Query, walk: Walk) -> exp.Query:
    """`recurse(fk_column [, max_depth])`:

        from employees where id = 1 recurse(manager_id)
        from employees where id = 1 recurse(manager_id, 5)

    A WITH RECURSIVE CTE for hierarchical traversal: the rows the
    `where` keeps, then level by level the rows of the same table whose
    `fk_column` is the `id` of a row already found. The table is taken as
    written (schema, alias), and the stages before it stay in the WITH.
    """
    fk_col_name, max_depth = walk.key.name, walk.depth
    if query.args.get("limit") or query.args.get("offset"):
        # the walk is over the rows kept (in their order: the stage keeps it)
        query = lowering.close_stage(query, ordered=False)
    end_stage_order(query)  # the rows of a walk come in no order
    source = _recursion_source(query)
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

    return _in_no_order(new_query)


# =============================================================================
# Registrations
# =============================================================================


plugin.step(
    "EXTEND",
    writes=("window",),
    doc="Add computed columns and keep the existing ones: `extend expr as name, ...`.",
    example="from orders extend amount * 1.1 as amount_with_tax",
    parse=lambda p: expression_list(p, "extend"),
    **columns.EXTEND,
)(extend)
plugin.step(
    "EXPLODE",
    writes=("joins",),
    doc="One row per element of an array column: `explode tags as tag`.",
    example="from posts explode tags as tag",
    parse=read_explode,
    **joins.EXPLODE,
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
    **sugar.PIVOT,
)(pivot)
plugin.step(
    "UNPIVOT",
    writes=("source",),
    token=TokenType.UNPIVOT,
    doc="Columns to rows: `unpivot jan, feb into month, amount`.",
    example="from quarterly_metrics unpivot q1, q2, q3, q4 into quarter, value",
    parse=read_pivot,
    **sugar.UNPIVOT,
)(pivot)

# Column operators adjust the projection in place, so they may follow a limit
# and may trail a SELECT-first query.
plugin.step(
    "EXCEPT",
    writes=("projection",),
    token=TokenType.EXCEPT,
    guard=lambda p: not _except_is_set_operation(p),
    trailing=True,
    doc="Drop the named columns and keep the rest.",
    example="from users except password_hash, internal_notes",
    parse=read_except,
    **columns.EXCEPT,
)(except_)
plugin.step(
    "RENAME",
    writes=("projection",),
    trailing=True,
    doc="Rename columns and keep the rest: `rename old as new, ...`.",
    example="from users rename id as user_id, name as full_name",
    parse=lambda p: _pairs(p, "rename", "as", p._parse_id_var, "the new column name"),
    **columns.RENAME,
)(rename)
plugin.step(
    "REPLACE",
    writes=("projection",),
    trailing=True,
    doc="Recompute a column in place and keep the rest: `replace col with expr, ...`.",
    example="from users replace email with lower(email)",
    parse=lambda p: _pairs(p, "replace", "with", p._parse_assignment, "an expression"),
    **columns.REPLACE,
)(replace)

plugin.step(
    "SAMPLE",
    writes=(),
    starts_with=lambda p: bool(p._next and p._next.token_type == TokenType.NUMBER),
    doc="Random rows: `sample 100` for a count, `sample 10%` for a share.",
    example="from events sample 100",
    parse=read_sample,
    **sugar.SAMPLE,
)(sample)

plugin.step(
    "PER",
    writes=("window",),
    doc="Within each group of rows: `per keys first by -col, -id` keeps one row "
    "per group (the second column breaks ties); `per keys number by col` (or "
    "`rank by`) numbers them.",
    example="from orders per customer_id first by -created_at",
    parse=read_per,
)(rank)
# `rank`, `number` and `spine` are a step before `by` and names elsewhere
# (`rank()`, `spine(x)`, a column `number`).
plugin.step(
    "NUMBER",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a row number in the given order: `number by -col [as name]`.",
    example="from orders number by -amount as position",
    parse=read_ranking(("NUMBER",), "number"),
)(rank)
plugin.step(
    "RANK",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a rank, ties sharing a rank and leaving gaps: `rank by -col [as name]`.",
    example="from orders rank by -amount as amount_rank",
    parse=read_ranking(("RANK",), "rank"),
)(rank)
plugin.step(
    "DENSE",
    writes=("window",),
    guard=followed_by("RANK", "BY"),
    doc="Add a rank with no gaps after ties: `dense rank by -col [as name]`.",
    example="from orders dense rank by -amount as amount_rank",
    parse=read_dense_rank,
)(rank)
plugin.step(
    "DEDUPLICATE",
    writes=("window",),
    starts_with=("BY",),
    doc="Keep one row per key, the first by the ordering: `deduplicate by keys "
    "order by -col`.",
    example="from events deduplicate by user_id, event_type order by -created_at",
    parse=read_deduplicate,
)(rank)

plugin.step(
    "RECURSE",
    writes=(),
    starts_with=_recurse_starts,
    doc="Walk a hierarchy down from the rows so far: "
    "`recurse(parent_key [, max_depth])`; adds a `_level` column.",
    example="from employees where id = 1 recurse(manager_id)",
    parse=read_recurse,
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
    **written_grouping.SPINE,
)(spine_by)
