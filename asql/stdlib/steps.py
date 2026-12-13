"""Pipeline steps that are sugar over SQL: `extend`, `per`, `sample`, ...

Each step is a function `(p, query) -> query`: `p` is the parser, positioned
just after the step's keyword, and `query` is the SELECT built so far. The
registrations at the bottom say how each step is staged (see
`asql.core.hooks.StepDef`); the clauses SQL itself has (`where`, `group by`,
joins, ...) are registered in `asql/stdlib/pipeline.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import Plugin, followed_by
from asql.dialect.staging import (
    clauses,
    end_stage_order,
    except_columns,
    expression_list,
    find_stage,
    is_plain_star_projection,
    output_identifiers,
    passthrough_cte_name,
    reads_all_rows,
    relation_of,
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
from asql.stdlib.diagnostics.targets import RENAME_NAME_TAKEN
from asql.stdlib.writing import columns, grouping as written_grouping, joins, sugar

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.steps")


# PER clause: qualify operations (FIRST/LAST) - maps to (reverse_order,)
# FIRST: keep order as-is, LAST: reverse the order
_PER_QUALIFY_OPS: dict[tuple[str, ...], bool] = {
    ("FIRST",): False,  # Don't reverse order
    ("LAST",): True,  # Reverse order for "last"
}


# PER clause: window function operations - maps to (expr_class, default_alias)
_PER_WINDOW_OPS: dict[tuple[str, ...], tuple[type[exp.Func], str]] = {
    ("NUMBER",): (exp.RowNumber, "row_num"),
    ("RANK",): (exp.Rank, "rank"),
    ("DENSE", "RANK"): (exp.DenseRank, "dense_rank"),
    ("DENSE_RANK",): (exp.DenseRank, "dense_rank"),
}


def extend(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`extend expr as name, ...`: add columns to the rows so far."""
    expressions = expression_list(p, "extend")

    # EXTEND adds columns: SELECT *, new_col
    all_exprs = [exp.Star()] + list(expressions)
    return p.close_stage(query.select(*all_exprs, append=False, copy=False))


def explode(p: ASQLParser, query: exp.Select) -> exp.Select:
    """Parse EXPLODE clause: explode array_expr as alias.

    We parse into a CROSS JOIN UNNEST(...) AS alias. Dialect-specific differences
    (e.g. Snowflake FLATTEN) are handled in the compiler stage.
    """
    array_expr = p._parse_unary()
    if not array_expr:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after="explode")

    if not p._match(TokenType.ALIAS):  # AS
        p.raise_coded(dx.MISSING_KEYWORD, keyword="as", after="`explode <expression>`")

    alias = p._parse_id_var()
    if alias is None:
        p.raise_coded(dx.MISSING_NAME, what="an alias name", after="explode ... as")

    unnest = exp.Unnest(
        expressions=[array_expr],
        # The name is the element's: with only a table alias, DuckDB reads
        # `tag` as the row (a struct) and Snowflake has no such column.
        alias=exp.TableAlias(
            this=alias.copy(),
            columns=[alias.copy()],
        ),
    )

    return query.join(unnest, join_type="CROSS", copy=False)


def per(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse PER command for window operations.

    Syntax:
    - per <partition_cols> first by <order_expr>  → QUALIFY ROW_NUMBER()=1
    - per <partition_cols> last by <order_expr>   → QUALIFY ROW_NUMBER()=1 (reversed order)
    - per <partition_cols> number by <order_expr> [as alias] → add ROW_NUMBER() to SELECT
    - per <partition_cols> rank by <order_expr> [as alias]   → add RANK() to SELECT
    - per <partition_cols> dense rank by <order_expr> [as alias] → add DENSE_RANK() to SELECT
    """
    # Parse partition columns (comma-separated)
    partition_cols: list[exp.Expr] = []
    while True:
        col = p._parse_column()
        if col:
            partition_cols.append(col)
        if not p._match(TokenType.COMMA):
            break

    if not partition_cols:
        p.raise_coded(dx.MISSING_EXPRESSION, what="one or more columns", after="per")

    # Check for operation type: first/last/number/rank/dense rank
    # Use dict lookups instead of elif chains (SQLGlot idiomatic pattern)

    # Check FIRST token type first (it has a dedicated TokenType)
    if p._match(TokenType.FIRST):
        return _per_qualify(
            p, t.cast(exp.Select, query), partition_cols, reverse_order=False
        )

    # Check qualify operations (FIRST, LAST)
    for tokens, reverse_order in _PER_QUALIFY_OPS.items():
        if p._match_text_seq(*tokens):
            return _per_qualify(
                p, t.cast(exp.Select, query), partition_cols, reverse_order
            )

    # Check window operations (NUMBER, RANK, DENSE RANK)
    for tokens, (expr_class, default_alias) in _PER_WINDOW_OPS.items():
        if p._match_text_seq(*tokens):
            return _per_window(
                p,
                query,
                partition_cols,
                expr_class,
                default_alias,
                written=" ".join(tokens).lower(),
            )

    p.raise_coded(
        dx.PER_OPERATION,
        found=f"`{p._curr.text}`" if p._curr else "the end of the query",
    )


def _per_qualify(
    p: ASQLParser,
    query: exp.Select,
    partition_cols: list[exp.Expr],
    reverse_order: bool,
) -> exp.Query:
    """Handle PER ... FIRST/LAST BY ... → QUALIFY ROW_NUMBER() = 1."""
    if not p._match_text_seq("BY"):
        p.raise_coded(
            dx.MISSING_KEYWORD,
            keyword="by",
            after="`per ... last`" if reverse_order else "`per ... first`",
        )
    ordering = _order_columns(p)
    if reverse_order:
        for ordered in ordering:
            ordered.set("desc", not ordered.args.get("desc"))
    return _keep_first_row(p, query, partition_cols, ordering)


def _per_window(
    p: ASQLParser,
    query: exp.Query,
    partition_cols: list[exp.Expr],
    expr_class: type[exp.Func],
    default_alias: str,
    written: str,
) -> exp.Query:
    """Handle PER ... NUMBER/RANK/DENSE RANK BY ... → add window function to SELECT.

    `written` is the operation word as the query has it (`number`, `dense rank`).
    """
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after=f"`per ... {written}`")
    ordering = _order_columns(p)
    alias = _alias_after_as(p)
    return _add_window(
        p, query, expr_class, partition_cols, ordering, alias or default_alias
    )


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


def _keep_first_row(
    p: ASQLParser,
    query: exp.Query,
    partition_cols: list[exp.Expr],
    ordering: list[exp.Ordered],
) -> exp.Query:
    """Add QUALIFY ROW_NUMBER() OVER (...) = 1 to query."""
    # Build window: ROW_NUMBER() OVER (PARTITION BY ... ORDER BY ...)
    row_num = exp.Window(
        this=exp.RowNumber(),
        partition_by=partition_cols,
        order=exp.Order(expressions=ordering),
    )

    # QUALIFY ROW_NUMBER() = 1
    qualify_cond = exp.EQ(this=row_num, expression=exp.Literal.number(1))

    assert isinstance(query, exp.Select)
    return query.qualify(qualify_cond, copy=False)


def _add_window(
    p: ASQLParser,
    query: exp.Query,
    window_func: type[exp.Func],
    partition_cols: list[exp.Expr],
    ordering: list[exp.Ordered],
    alias: str | exp.Identifier,
) -> exp.Query:
    """Add a window function to the SELECT list."""
    # Build window: func() OVER (PARTITION BY ... ORDER BY ...)
    window = exp.Window(
        this=window_func(),
        partition_by=partition_cols,
        order=exp.Order(expressions=ordering),
    )

    # Add as aliased column to SELECT
    aliased = exp.Alias(this=window, alias=exp.to_identifier(alias))

    return query.select(aliased, append=True, copy=False)


def _rank_step(
    p: ASQLParser,
    query: exp.Query,
    window_func: type[exp.Func],
    default_alias: str,
    after: str,
) -> exp.Query:
    """`number by <col> [as alias]`, `rank by ...`, `dense rank by ...`: the
    step is the word before `by` (`rank()` and a column `number` are names),
    so where the step was started without one, `by` is what is missing."""
    p.expect_word("by", after=after)

    ordering = _order_columns(p)
    alias = _alias_after_as(p)

    # Build window: func() OVER (ORDER BY ...)
    window = exp.Window(this=window_func(), order=exp.Order(expressions=ordering))

    # Add as aliased column to SELECT
    aliased = exp.Alias(this=window, alias=exp.to_identifier(alias or default_alias))

    return query.select(aliased, append=True, copy=False)


def dense_rank(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse dense rank by <col> [as alias] (handles the space in 'dense rank')."""
    if not p._match_text_seq("RANK"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="rank", after="`dense`")
    return _rank_step(p, query, exp.DenseRank, "dense_rank", "dense rank")


def deduplicate(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse deduplicate by <cols> order by <col>.

    This is syntactic sugar for: per <cols> first by <col>
    """
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after="`deduplicate`")

    # Parse partition columns
    partition_cols: list[exp.Expr] = []
    while True:
        col = p._parse_column()
        if col:
            partition_cols.append(col)
        if not p._match(TokenType.COMMA):
            break

    if not partition_cols:
        p.raise_coded(
            dx.MISSING_EXPRESSION, what="one or more columns", after="deduplicate by"
        )

    # Expect ORDER BY
    if not p._match(TokenType.ORDER_BY) and not p._match_text_seq("ORDER", "BY"):
        p.raise_coded(
            dx.MISSING_KEYWORD,
            keyword="order by",
            after="the columns of `deduplicate by`",
        )

    # Parse order expression with optional - prefix
    # Same as: per <cols> first by <order_cols>
    return _keep_first_row(p, query, partition_cols, _order_columns(p))


def spine_by(p: ASQLParser, query: exp.Select) -> exp.Select:
    """`spine by key, ... [( aggregate, ... )]`: a `group by` whose keys are
    marked for gap filling.

        spine by month(created_at) (sum(amount))
    """
    if not p._match_text_seq("BY"):
        p.raise_coded(dx.MISSING_KEYWORD, keyword="by", after="`spine`")

    keys, aggregates = grouping.keys_and_block(p, "spine by", query)
    # `quarter(d) as quarter` keeps the alias outside the Spine, so every
    # later stage (and the visual form) sees a normal aliased key.
    marked: list[exp.Expr] = [
        exp.Alias(this=Spine(this=key.this), alias=key.args["alias"])
        if isinstance(key, exp.Alias)
        else Spine(this=key)
        for key in keys
    ]
    query.set("group", exp.Group(expressions=marked))
    return grouping._project(query, marked, aggregates)


def pivot(p: ASQLParser, query: exp.Query) -> exp.Query:
    """`pivot agg by col values (...)` and `unpivot a, b into name, value`
    after other steps.

    Straight after `from table` the pivot is read with the table, as SQL
    has it. Here the rows so far become a stage and the pivot reads that:

        WITH __tmp1 AS (... joins, filters ...) SELECT * FROM __tmp1 PIVOT(...)
    """
    p._retreat(p._index - 1)  # `_parse_pivot` starts at the keyword
    keyword = p._curr.text.lower() if p._curr else "pivot"
    node = p._parse_pivot()
    if node is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="what to pivot", after=keyword)
    if passthrough_cte_name(query) is None:
        query = p.close_stage(query)
    query.args["from_"].this.set("pivots", [node])
    return query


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


def except_(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse EXCEPT column operator."""
    # EXCEPT col1, col2 - exclude columns
    wrapped = p._match(TokenType.L_PAREN)  # `except (a, b)`, as SQL has it
    columns = p._parse_csv(p._parse_column)
    if wrapped:
        p._match_r_paren()
    # Anything but a column name would be left out of the list, and the
    # query would compile with the column still there.
    if not columns or not all(isinstance(c, exp.Column) and c.name for c in columns):
        p.raise_coded(dx.MISSING_NAME, what="one or more column names", after="except")

    # In maintainer-style dialects, prefer mutating the query projection in-place
    # rather than wrapping in synthetic CTEs unless semantics require it.
    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    star.set("except_", except_columns([*existing, *columns]))

    query.set("expressions", expressions)
    return query


def rename(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse RENAME column operator."""
    # Syntax:
    #   rename old as new
    #   rename old as new, old2 as new2
    rename_pairs: list[tuple[exp.Column, exp.Expr]] = []

    while True:
        old = p._parse_column()
        if not old or not isinstance(old, exp.Column):
            p.raise_coded(dx.MISSING_NAME, what="a column name", after="rename")

        if not p._match(TokenType.ALIAS) and not p._match_text_seq("AS"):
            p.raise_coded(
                dx.MISSING_KEYWORD, keyword="as", after=f"`rename {old.name}`"
            )

        new = p._parse_id_var()
        if not new:
            p.raise_coded(
                dx.MISSING_NAME,
                what="the new column name",
                after=f"rename {old.name} as",
            )

        rename_pairs.append((old, new))

        if not p._match(TokenType.COMMA):
            break

    _refuse_taken_names(p, query, rename_pairs)
    if any(
        old.name.lower() == new.name.lower()
        for at, (old, _) in enumerate(rename_pairs)
        for other, (_, new) in enumerate(rename_pairs)
        if at != other
    ):
        # `rename a as b, b as a`: each name is read from the rows the step
        # was given, which one SELECT cannot say (a `b` beside `a as b` is
        # the renamed one). Through names of their own, in a stage before.
        held = [exp.to_identifier(f"_renamed_{n}") for n in range(len(rename_pairs))]
        news = [new for _, new in rename_pairs]
        first = [(old, name) for (old, _), name in zip(rename_pairs, held, strict=True)]
        query = p.close_stage(_renamed(query, first))
        rename_pairs = [
            (exp.column(name.copy()), new) for name, new in zip(held, news, strict=True)
        ]
    return _renamed(query, rename_pairs)


def _refuse_taken_names(
    p: ASQLParser, query: exp.Query, rename_pairs: list[tuple[exp.Column, exp.Expr]]
) -> None:
    """`rename a as b` where the result has two columns `b`: another rename
    of the step gives the name, or the rows the step is given have a `b`
    that stays. The second where the step knows their columns, from the
    schema or from a step that names them; a name spelled another way is
    left to the database, whose rule for that it is."""
    known = (
        output_identifiers(query, p.setting("schema"))
        if isinstance(query, exp.Select)
        else None
    )
    renamed = {old.name for old, _ in rename_pairs}
    stay = {name.name for name in known or ()} - renamed
    given: set[str] = set()
    for old, new in rename_pairs:
        if new.name in given:
            where = "another rename of the step"
        elif new.name in stay:
            source = relation_of(query, None) if isinstance(query, exp.Select) else None
            plain = (
                isinstance(query, exp.Select)
                and isinstance(source, exp.Table)
                and is_plain_star_projection(query)
                and find_stage(query, source.name) is None
            )
            where = f"`{source.name}`" if plain and source else "the step before it"
        else:
            given.add(new.name)
            continue
        raise ASQLCompilationError.from_code(
            RENAME_NAME_TAKEN, old=old.sql(dialect="asql"), new=new.name, relation=where
        )


def _renamed(
    query: exp.Query, rename_pairs: t.Sequence[tuple[exp.Column, exp.Expr]]
) -> exp.Query:
    """`query` returning each column of the pairs under its new name."""
    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    # Renames must exclude the original columns to avoid duplicates
    renamed = [old.copy() for old, _ in rename_pairs]
    star.set("except_", except_columns([*existing, *renamed]))

    expressions.extend(
        exp.Alias(this=old.copy(), alias=new) for old, new in rename_pairs
    )
    query.set("expressions", expressions)
    return query


def replace(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse REPLACE column operator."""
    # Syntax:
    #   replace col with expr
    #   replace col with expr, col2 with expr2
    replace_pairs: list[tuple[exp.Column, exp.Expr]] = []

    while True:
        col = p._parse_column()
        if not col or not isinstance(col, exp.Column):
            p.raise_coded(dx.MISSING_NAME, what="a column name", after="replace")

        if not p._match_text_seq("WITH"):
            p.raise_coded(
                dx.MISSING_KEYWORD, keyword="with", after=f"`replace {col.name}`"
            )

        expr = p._parse_assignment()
        if not expr:
            p.raise_coded(
                dx.MISSING_EXPRESSION,
                what="an expression",
                after=f"replace {col.name} with",
            )

        replace_pairs.append((col, expr))

        if not p._match(TokenType.COMMA):
            break

    if any(reads_all_rows(value) for _, value in replace_pairs):
        # `limit 2 replace a with sum(a) over ()`: the sum of the two rows.
        query = p.stage_for(query, "window")

    expressions: list[exp.Expr] = list(query.expressions)
    star = next((e for e in expressions if isinstance(e, exp.Star)), None)
    if not star:
        star = exp.Star()
        expressions.insert(0, star)

    existing = star.args.get("except_") or star.args.get("except") or []
    replaced = [col.copy() for col, _ in replace_pairs]
    star.set("except_", except_columns([*existing, *replaced]))

    expressions.extend(
        exp.Alias(this=expr, alias=col.this.copy()) for col, expr in replace_pairs
    )
    query.set("expressions", expressions)
    return query


# What a sample must not be merged into: it samples the rows these produce.
_SAMPLE_READS = ("group", "order", "qualify", "distinct", "limit", "offset")


def sample(p: ASQLParser, query: exp.Select) -> exp.Query:
    """Sample the rows of the query so far.

    - `sample N`: N random rows (ORDER BY RANDOM() LIMIT N)
    - `sample N%`: each row with that probability (TABLESAMPLE BERNOULLI)
    - `sample N per col`: N random rows of each `col`
    """
    if not p._match(TokenType.NUMBER):
        p.raise_coded(dx.MISSING_NUMBER, after="sample")

    assert p._prev is not None  # _match(NUMBER) returned True: token consumed
    n = exp.Literal.number(p._prev.text)
    percent = p._match(TokenType.MOD)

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
        query = p.close_stage(query, ordered=False)
    end_stage_order(query)  # a sample is drawn in no order

    if percent:
        # A filter and a per-row sample commute, so the table is sampled in
        # place when the query is only `from t [where ...]`.
        query.args["from_"].this.set(
            "sample", exp.TableSample(method="BERNOULLI", percent=n)
        )
        return query

    # sample N per col (stratified)
    if p._match_text_seq("PER"):
        partition_col = p._parse_column()
        if not partition_col:
            p.raise_coded(
                dx.MISSING_EXPRESSION, what="a column", after=f"sample {n.name} per"
            )

        rand = exp.Rand()
        window = exp.Window(
            this=exp.RowNumber(),
            partition_by=exp.Partition(expressions=[partition_col]),
            order=exp.Order(expressions=[exp.Ordered(this=rand)]),
        )
        condition = exp.LTE(this=window, expression=n)
        sampled_query = query.qualify(condition, copy=False)
        sampled_query.meta[SAMPLE_META] = {
            "size": n.this,
            "per": partition_col.copy(),
        }
        return p.close_stage(sampled_query)

    # sample N
    rand = exp.Rand()
    sampled_query = query.order_by(
        exp.Order(expressions=[exp.Ordered(this=rand)]), copy=False
    ).limit(n, copy=False)
    sampled_query.meta[SAMPLE_META] = {"size": n.this, "per": None}
    return p.close_stage(sampled_query)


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


def recurse(p: ASQLParser, query: exp.Query) -> exp.Query:
    """Parse recurse(fk_column [, max_depth]) for recursive CTEs.

    Syntax:
        from employees where id = 1 recurse(manager_id)
        from employees where id = 1 recurse(manager_id, 5)

    Generates a WITH RECURSIVE CTE for hierarchical traversal: the rows the
    `where` keeps, then level by level the rows of the same table whose
    `fk_column` is the `id` of a row already found. The table is taken as
    written (schema, alias), and the stages before it stay in the WITH.
    """
    # Expect ( after RECURSE
    if not p._match(TokenType.L_PAREN):
        p.raise_coded(dx.MISSING_OPEN_PAREN, after="recurse")

    # Parse FK column
    fk_column = p._parse_column()
    if not fk_column:
        p.raise_coded(dx.MISSING_NAME, what="the foreign-key column", after="recurse(")

    fk_col_name = fk_column.name

    # Optional max depth
    max_depth = 100  # Default
    if p._match(TokenType.COMMA):
        depth = (
            p._curr.text if p._curr and p._curr.token_type == TokenType.NUMBER else ""
        )
        if not depth.isdigit():
            p.raise_coded(dx.MISSING_NUMBER, after=f"recurse({fk_col_name},")
        max_depth = int(depth)
        p._advance()

    if not p._match(TokenType.R_PAREN):
        p.raise_coded(dx.UNCLOSED, closer=")", opened="`recurse(`")

    if query.args.get("limit") or query.args.get("offset"):
        # the walk is over the rows kept (in their order: the stage keeps it)
        query = p.close_stage(query, ordered=False)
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

    return new_query


# =============================================================================
# Registrations
# =============================================================================


def _ends_the_order(
    parse: t.Callable[[ASQLParser, t.Any], exp.Query | None],
) -> t.Callable[[ASQLParser, t.Any], exp.Query | None]:
    """A step whose rows are in no order (a sample is drawn in none, a walk
    returns its rows in none), though it declares no part that ends one:
    the SELECT it returns is marked so (`staging.ORDER_ENDED`), and the
    parser does not look for an order to keep there."""

    def parsed(p: ASQLParser, query: t.Any) -> exp.Query | None:
        result = parse(p, query)
        if result is not None:
            end_stage_order(result)
        return result

    parsed.__doc__ = parse.__doc__
    return parsed


plugin.step(
    "EXTEND",
    writes=("window",),
    doc="Add computed columns and keep the existing ones: `extend expr as name, ...`.",
    example="from orders extend amount * 1.1 as amount_with_tax",
    **columns.EXTEND,
)(extend)
plugin.step(
    "EXPLODE",
    writes=("joins",),
    doc="One row per element of an array column: `explode tags as tag`.",
    example="from posts explode tags as tag",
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
    **sugar.PIVOT,
)(pivot)
plugin.step(
    "UNPIVOT",
    writes=("source",),
    token=TokenType.UNPIVOT,
    doc="Columns to rows: `unpivot jan, feb into month, amount`.",
    example="from quarterly_metrics unpivot q1, q2, q3, q4 into quarter, value",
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
    **columns.EXCEPT,
)(except_)
plugin.step(
    "RENAME",
    writes=("projection",),
    trailing=True,
    doc="Rename columns and keep the rest: `rename old as new, ...`.",
    example="from users rename id as uid, name as full_name",
    **columns.RENAME,
)(rename)
plugin.step(
    "REPLACE",
    writes=("projection",),
    trailing=True,
    doc="Recompute a column in place and keep the rest: `replace col with expr, ...`.",
    example="from users replace email with lower(email)",
    **columns.REPLACE,
)(replace)

plugin.step(
    "SAMPLE",
    writes=(),
    starts_with=lambda p: bool(p._next and p._next.token_type == TokenType.NUMBER),
    doc="Random rows: `sample 100` for a count, `sample 10%` for a share.",
    example="from events sample 100",
    **sugar.SAMPLE,
)(_ends_the_order(sample))

plugin.step(
    "PER",
    writes=("window",),
    doc="Within each group of rows: `per keys first by -col, -id` keeps one row "
    "per group (the second column breaks ties); `per keys number by col` (or "
    "`rank by`) numbers them.",
    example="from orders per customer_id first by -created_at",
    **sugar.PER,
)(per)
# `rank`, `number` and `spine` are a step before `by` and names elsewhere
# (`rank()`, `spine(x)`, a column `number`).
plugin.step(
    "NUMBER",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a row number in the given order: `number by -col [as name]`.",
    example="from orders number by -amount as position",
    **sugar.NUMBER,
)(lambda p, query: _rank_step(p, query, exp.RowNumber, "row_num", "number"))
plugin.step(
    "RANK",
    writes=("window",),
    guard=followed_by("BY"),
    doc="Add a rank, ties sharing a rank and leaving gaps: `rank by -col [as name]`.",
    example="from orders rank by -amount as amount_rank",
    **sugar.RANK,
)(lambda p, query: _rank_step(p, query, exp.Rank, "rank", "rank"))
plugin.step(
    "DENSE",
    writes=("window",),
    guard=followed_by("RANK", "BY"),
    doc="Add a rank with no gaps after ties: `dense rank by -col [as name]`.",
    example="from orders dense rank by -amount as amount_rank",
    **sugar.DENSE,
)(dense_rank)
plugin.step(
    "DEDUPLICATE",
    writes=("window",),
    starts_with=("BY",),
    doc="Keep one row per key, the first by the ordering: `deduplicate by keys "
    "order by -col`.",
    example="from events deduplicate by user_id, event_type order by -created_at",
    **sugar.DEDUPLICATE,
)(deduplicate)

plugin.step(
    "RECURSE",
    writes=(),
    starts_with=_recurse_starts,
    doc="Walk a hierarchy down from the rows so far: "
    "`recurse(parent_key [, max_depth])`; adds a `_level` column.",
    example="from employees where id = 1 recurse(manager_id)",
)(_ends_the_order(recurse))
# spine by month(date) ( aggregates ): group by, with gaps filled
plugin.step(
    "SPINE",
    writes=("group",),
    guard=followed_by("BY"),
    doc="`spine by key ( aggregate, ... )`: a `group by` that fills gaps, so "
    "every period in the range gets a row.",
    example="from orders spine by month(created_at) (sum(amount) as revenue)",
    **written_grouping.SPINE,
)(spine_by)
