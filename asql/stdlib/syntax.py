"""Expression syntax shaped by tokens, not words.

A function, a step or a word operator is looked up by name. What is here has
no name to look up: `a ? b : c`, `x == null`, `7 days ago`, `d + 7 days`,
`#`, `@2024-01-15`, `col::PST`, `when ... then ...`, `s[1:5]`,
`[x for x in xs]`, `pivot ... by ...`. Each is a layer around one of the
parser's methods (`plugin.syntax`) or an entry in one of its token tables
(`plugin.table`); the registrations are at the bottom.

In a layer, `p` is the parser and `parse_next(...)` continues to the layer
below, ending at sqlglot's own method.
"""

from __future__ import annotations

import datetime
import decimal
import functools
import typing as t

from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokens import Token, TokenType

from asql import expressions as own, units
from asql.core import REMOVE, Plugin
from asql.core.provenance import remember
from asql.errors import ASQLCompilationError
from asql.stdlib import grouping
from asql.stdlib.diagnostics import syntax as dx
from asql.stdlib.diagnostics.dates import QUARTERS_NOT_WHOLE_MONTHS
from asql.stdlib.rewrites.count_entity import ENTITY_CANDIDATE

if t.TYPE_CHECKING:
    from asql.dialect.parser import ASQLParser

plugin = Plugin("asql.syntax")

Next = t.Callable[..., t.Any]


# `col::PST` names a region, not a fixed offset: warehouses other than Postgres
# accept only IANA names, so each abbreviation means its region's zone.
TIMEZONE_ABBREVIATIONS: dict[str, str] = {
    "UTC": "UTC",
    "GMT": "UTC",
    **dict.fromkeys(("PT", "PST", "PDT"), "America/Los_Angeles"),
    **dict.fromkeys(("MT", "MST", "MDT"), "America/Denver"),
    **dict.fromkeys(("CT", "CST", "CDT"), "America/Chicago"),
    **dict.fromkeys(("ET", "EST", "EDT"), "America/New_York"),
}


def _dcolon(parser: Parser, this: exp.Expr, to: exp.Expr) -> exp.Expr:
    if isinstance(to, exp.Literal) and to.is_string:
        return exp.ConvertTimezone(target_tz=to, timestamp=this)
    return parser.build_cast(strict=parser.STRICT_CAST, this=this, to=to)


def dangling_coalesce(p: ASQLParser, parse_next: Next) -> exp.Expr | None:
    """`a ??` with nothing after the operator is an error, not COALESCE(a)."""
    this = parse_next()
    # The function form `coalesce(a)` is fine; only a dangling operator
    # (the last token consumed) has nothing on its right.
    if (
        isinstance(this, exp.Coalesce)
        and not this.expressions
        and p._prev.token_type == TokenType.DQMARK
    ):
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after="??")
    return this


# Time unit keywords for date expressions
TIME_UNITS = frozenset(units.BY_WORD)


def _reject_hive_only_modifier(p: ASQLParser, keyword: str) -> None:
    # sqlglot calls a modifier parser standing on the keyword.
    p.raise_coded(dx.HIVE_ORDERING, keyword=keyword)


def timezone_cast(p: ASQLParser, parse_next: Next) -> exp.Expr | None:
    """`col::"Europe/London"` and `col::PST` are timezones; anything else is a type."""
    if p._match(TokenType.STRING):
        return exp.Literal.string(p._prev.text)
    zone = p._curr and TIMEZONE_ABBREVIATIONS.get(p._curr.text.upper())
    if zone and not (p._next and p._next.token_type == TokenType.L_PAREN):
        p._advance()
        return exp.Literal.string(zone)
    return parse_next()


def pivot(p: ASQLParser, parse_next: Next) -> exp.Pivot | None:
    """Parse PIVOT/UNPIVOT expressions.

    Handles both standard SQL syntax and ASQL's simplified syntax:

    PIVOT:
      SQL:  PIVOT (AGG FOR col IN (values))
      ASQL: pivot agg by col values (values)
      ASQL: pivot agg by col  (dynamic pivot)

    UNPIVOT:
      SQL:  UNPIVOT (value_col FOR name_col IN (col1, col2, ...))
      ASQL: unpivot col1, col2, ... into name_col, value_col
    """
    # Try standard SQL PIVOT first (starts with PIVOT keyword followed by paren)
    if p._match(TokenType.PIVOT):
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            # Standard SQL PIVOT syntax
            p._retreat(p._index - 1)  # Go back to before PIVOT
            return parse_next()

        # ASQL syntax: pivot agg by col [values (...)]
        return _pivot(p)

    elif p._match(TokenType.UNPIVOT):
        if p._curr and p._curr.token_type == TokenType.L_PAREN:
            # Standard SQL UNPIVOT syntax
            p._retreat(p._index - 1)  # Go back to before UNPIVOT
            return parse_next()

        # ASQL syntax: unpivot col1, col2, ... into name_col, value_col
        return _unpivot(p)

    elif p._match_text_seq("PIVOT"):
        return _pivot(p)
    elif p._match_text_seq("UNPIVOT"):
        return _unpivot(p)
    else:
        return None


def _pivot(p: ASQLParser) -> exp.Pivot | None:
    """Parse ASQL's simplified pivot syntax: pivot agg by col [values (...)]"""
    index = p._index

    # Parse aggregate expression (e.g., sum(amount) or just amount)
    agg_expr = p._parse_unary()

    # Expect 'by' keyword
    if not p._match_text_seq("BY"):
        # Not ASQL syntax, retreat and try standard parsing
        p._retreat(index)
        return None

    # Parse the pivot column
    pivot_col = p._parse_column()
    if pivot_col is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column", after="pivot ... by")

    # Check for optional 'values' clause
    values: list[exp.Expr] = []
    if p._match_text_seq("VALUES"):
        p._match_l_paren()
        values = p._parse_csv(p._parse_primary)
        p._match_r_paren()

    if not values:
        # PIVOT with no IN list is DuckDB's alone, and its columns depend on
        # the data: nothing after it can be checked.
        raise ASQLCompilationError.at_node(
            dx.NOT_IMPLEMENTED,
            pivot_col,
            p.sql,
            what="`pivot ... by` without `values`, a pivot that finds its own columns,",
            instead="List the values that become columns: `pivot "
            f"{agg_expr.sql(dialect=p.dialect) if agg_expr else '<aggregate>'} by "
            f"{pivot_col.sql(dialect=p.dialect)} values ('a', 'b')`.",
        )

    # A bare column pivots its value as-is (spec: "non-aggregate pivot uses
    # MAX"), which also works for strings; SUM would reject them.
    if isinstance(agg_expr, exp.Column):
        agg_expr = exp.Max(this=agg_expr)

    # Build the Pivot expression matching SQLGlot's structure
    fields: list[exp.Expr] = [exp.In(this=pivot_col, expressions=values)]
    return p.expression(exp.Pivot(expressions=[agg_expr], fields=fields, unpivot=False))


def _unpivot(p: ASQLParser) -> exp.Pivot | None:
    """Parse ASQL's simplified unpivot syntax: unpivot col1, col2, ... into name, value"""
    # Parse column list until we hit 'into'
    columns: list[exp.Expr] = []
    while True:
        col = p._parse_column()
        if col:
            columns.append(col)
        if not p._match(TokenType.COMMA):
            break

    # Expect 'into' keyword
    if not p._match_text_seq("INTO"):
        p.raise_coded(
            dx.MISSING_KEYWORD, keyword="into", after="the columns of `unpivot`"
        )

    # Parse name and value column identifiers
    name_col = p._parse_id_var()
    if not p._match(TokenType.COMMA):
        p.raise_coded(
            dx.MISSING_KEYWORD,
            keyword=",",
            after="the name column of `unpivot ... into`",
        )
    value_col = p._parse_id_var()

    # Build SQLGlot UNPIVOT expression
    # Standard SQL: UNPIVOT (value FOR name IN (col1, col2, ...))
    return p.expression(
        exp.Pivot(
            expressions=[value_col],  # Value column
            fields=[
                exp.In(this=name_col, expressions=columns)
            ],  # FOR name IN (columns)
            unpivot=True,
        )
    )


def field_starters(
    p: ASQLParser,
    parse_next: Next,
    any_token: bool = False,
    tokens: t.Collection[TokenType] | None = None,
    anonymous_func: bool = False,
) -> exp.Expr | None:
    """Override to handle ASQL-specific expression starters.

    Handles:
    - `when` conditional expressions
    - `#` count shorthand
    - FIRST(<expr> ORDER BY ...)
    """
    # Check for ASQL's `when` conditional expression
    # Only intercept if we're NOT inside a CASE expression
    # (i.e., previous token was not CASE)
    if (
        p._curr
        and p._curr.token_type == TokenType.WHEN
        and p._prev.token_type != TokenType.CASE
    ):
        p._advance()  # consume WHEN
        return _when(p)

    # FIRST(<expr> ORDER BY ...) should compile to FIRST_VALUE(...) OVER (ORDER BY ...)
    if p._curr and p._curr.token_type == TokenType.FIRST:
        index = p._index
        p._advance()  # consume FIRST
        if p._match(TokenType.L_PAREN):
            return p._parse_window(_first_ordered(p))
        p._retreat(index)

    # Fall back to default field parsing
    return parse_next(any_token=any_token, tokens=tokens, anonymous_func=anonymous_func)


def _first_ordered(p: ASQLParser) -> exp.Expr:
    """Parse FIRST(<value> ORDER BY <order>) into FIRST_VALUE(<value>) OVER (ORDER BY ...),
    or ARG_MIN/ARG_MAX inside an aggregate block."""
    value = p._parse_expression()
    if not value:
        p.raise_coded(dx.MISSING_EXPRESSION, what="an expression", after="first(")

    if not p._match(TokenType.ORDER_BY):
        p.raise_coded(
            dx.MISSING_KEYWORD, keyword="order by", after="the value in `first(`"
        )

    order_expressions = p._parse_csv(p._parse_ordered)
    if not p._match(TokenType.R_PAREN):
        p.raise_coded(dx.UNCLOSED, closer=")", opened="`first(`")

    picked = grouping.ordered_pick(p, value, order_expressions, last=False)
    if picked is not None:
        return picked
    order = exp.Order(expressions=order_expressions)
    return exp.Window(this=exp.FirstValue(this=value), order=order)


def count_shorthand(p: ASQLParser, token: Token | None = None) -> exp.Expr:
    """`#...` as a count, placed at the `#` so an error about it says where."""
    count = _count_shorthand(p)
    if token is not None and "line" not in count.meta:
        count.update_positions(token)
    return count


def _starts_call(p: ASQLParser) -> bool:
    """A function call is next: `try_cast(`, `nullif(`. The name may be a
    keyword token of its own (`left`, `replace`)."""
    return bool(
        p._curr
        and p._next
        and p._next.token_type == TokenType.L_PAREN
        and p._curr.token_type != TokenType.L_PAREN
        and p._curr.text[:1].isalpha()
        # `name (` with a space is a group key and its aggregate block.
        and p._curr.end + 1 == p._next.start
    )


def _starts_a_step(p: ASQLParser) -> bool:
    """The current word is a step word where its step starts (`sample 10`)."""
    return bool(
        p._curr
        and p._curr.text.upper() in p.WORD_STEPS
        and p.word_starts_step(p._index)
        # No step starts inside an aggregate block: `(# stash as n)`.
        and not p.in_aggregate_block
    )


def _column_named_like_a_step(p: ASQLParser) -> bool:
    """`number`, `rename` and `replace` are tokens of their own; where no
    step starts they are column names like any other word."""
    return bool(
        p._curr
        and p._curr.token_type not in (TokenType.VAR, TokenType.STRING)
        and p._curr.text.upper() in p.WORD_STEPS
        and not p.word_starts_step(p._index)
    )


def _count_shorthand(p: ASQLParser) -> exp.Expr:
    """Parse ASQL # count shorthand (called after # is consumed).

    Syntax:
        # → COUNT(*)
        #* or # * → COUNT(*)
        #col or # col → COUNT(col), or COUNT(DISTINCT key) when col names an
            entity table (resolved in transforms/count_entity.py)
        #(col) → COUNT(col)
        #(distinct col) → COUNT(DISTINCT col)
        ##col or ## col → COUNT(DISTINCT col)
    """
    # ## → COUNT(DISTINCT col) - double hash means distinct
    if p._match(TokenType.HASH):
        # We now have ## - parse the column for distinct count
        if p.advance_past_count_star():
            return exp.Count(this=exp.Distinct(expressions=[exp.Star()]))
        if p._curr and (
            p._curr.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
            or _starts_call(p)
            or _column_named_like_a_step(p)
        ):
            return exp.Count(this=exp.Distinct(expressions=[p._parse_column()]))
        p.raise_coded(dx.MISSING_EXPRESSION, what="a column", after="##")

    # #* → COUNT(*)
    if p.advance_past_count_star():
        return exp.Count(this=exp.Star())

    # #(col) → COUNT(col), #(distinct col) → COUNT(DISTINCT col)
    if p._match(TokenType.L_PAREN):
        # Check for DISTINCT
        if p._match(TokenType.DISTINCT):
            col = p._parse_expression()
            p._match(TokenType.R_PAREN)
            return exp.Count(this=exp.Distinct(expressions=[col] if col else []))
        else:
            col = p._parse_expression()
            p._match(TokenType.R_PAREN)
            return exp.Count(this=col)

    # #`quoted name`, #table.column and #f(x) are column counts, never an entity
    if p._curr and (
        p._curr.token_type == TokenType.IDENTIFIER
        or _starts_call(p)
        or (
            p._curr.token_type == TokenType.VAR
            and p._next
            and p._next.token_type == TokenType.DOT
        )
    ):
        return exp.Count(this=p._parse_column())

    # #col or # col → COUNT(col) - single hash followed by identifier
    if p._curr and (
        p._curr.token_type == TokenType.VAR or _column_named_like_a_step(p)
    ):
        # Check if this is a SQL keyword that should trigger standalone # → COUNT(*)
        sql_keywords = {
            "as",
            "from",
            "where",
            "group",
            "by",
            "order",
            "limit",
            "having",
            "select",
            "join",
            "on",
            "and",
            "or",
            "not",
            "in",
            "is",
            "null",
            "true",
            "false",
            "union",
            "except",
            "intersect",
            "with",
        }
        if p._curr.text.lower() not in sql_keywords and not _starts_a_step(p):
            col_name = p._curr.text
            p._advance()
            column = exp.Column(this=exp.to_identifier(col_name))
            count = exp.Count(this=column)
            count.set(ENTITY_CANDIDATE, True)
            # Whether this counts a column or an entity depends on the schema
            # it is compiled with, so a printer has to give `# name` back.
            return remember(count, "prefix", "#", (column,))

    # Standalone # → COUNT(*)
    return exp.Count(this=exp.Star())


def _when(p: ASQLParser) -> exp.Expr:
    """Parse ASQL `when` conditional expression into SQL CASE.

    Syntax (comma-separated branches):
        when <base_expr>
          is <value> then <result>,
          is <value2> then <result2>,
          otherwise <default>

        when <condition> then <result>, <condition2> then <result2>, otherwise <default>

    Examples:
        when status is "active" then 1, otherwise 0
        when age < 18 then "Minor", otherwise "Adult"
        when status is "active" then 1, is "pending" then 0, otherwise -1
    """
    ifs: list[exp.If] = []
    default: exp.Expr | None = None
    base_expr: exp.Expr | None = None

    # Parse first branch to detect simple vs searched case
    # Simple case pattern: `when <column> is/</>/in <value> then <result>`
    # Searched case pattern: `when <full_condition> then <result>`

    # We need to parse carefully to distinguish:
    # - `when status is "active" then 1` (simple case, base_expr = status)
    # - `when age < 18 then "Minor"` (could be simple OR searched)
    # - `when age < 18 and x then "y"` (searched case)

    # Strategy: Parse a column/id, then check what follows
    condition: exp.Expr | None = None
    start = p._index
    maybe_base = p._parse_unary()
    if maybe_base is not None:
        if p._match(TokenType.IS):
            # `is` or `is not` pattern - definitely simple case
            base_expr = maybe_base
            condition = _when_is_condition(p, base_expr, negate=p._match(TokenType.NOT))
            p._match(TokenType.THEN)
            result = _when_result(p)
            ifs.append(exp.If(this=condition, true=result))
        elif p._match(TokenType.IN):
            # `in (values)` pattern - simple case
            base_expr = maybe_base
            values = p._parse_wrapped_csv(p._parse_unary)
            condition = exp.In(this=base_expr.copy(), expressions=values)
            p._match(TokenType.THEN)
            result = _when_result(p)
            ifs.append(exp.If(this=condition, true=result))
        elif p._match_set(
            {
                TokenType.LT,
                TokenType.GT,
                TokenType.LTE,
                TokenType.GTE,
                TokenType.EQ,
                TokenType.NEQ,
            }
        ):
            # Comparison operator - could be simple case OR searched case with AND/OR
            assert p._prev is not None  # _match_set advanced past the matched token
            op_token = p._prev.token_type
            value = p._parse_unary()
            condition = _build_comparison(p, maybe_base.copy(), op_token, value)

            # Check if there's AND/OR after - if so, this is searched case
            if p._match(TokenType.AND):
                # Searched case with compound condition
                right = p._parse_conjunction()
                condition = exp.And(this=condition, expression=right)
                base_expr = None
            elif p._match(TokenType.OR):
                right = p._parse_disjunction()
                condition = exp.Or(this=condition, expression=right)
                base_expr = None
            else:
                # Simple case with comparison
                base_expr = maybe_base

            p._match(TokenType.THEN)
            result = _when_result(p)
            ifs.append(exp.If(this=condition, true=result))
        elif p._match(TokenType.THEN):
            # Just `<column> then <result>` - column itself is the condition (truthy check)
            condition = maybe_base
            result = _when_result(p)
            ifs.append(exp.If(this=condition, true=result))
            base_expr = None  # Searched case
        else:
            # More complex: retreat and parse full condition
            p._retreat(start)
            condition = p._parse_conjunction()
            p._match(TokenType.THEN)
            result = _when_result(p)
            ifs.append(exp.If(this=condition, true=result))
            base_expr = None  # Searched case
    else:
        # Not an identifier - parse as full condition (searched case)
        condition = p._parse_conjunction()
        p._match(TokenType.THEN)
        result = _when_result(p)
        ifs.append(exp.If(this=condition, true=result))
        base_expr = None

    # Parse remaining branches (comma-separated)
    while p._match(TokenType.COMMA):
        # Check for otherwise/else (ELSE token - tokenizer maps otherwise→ELSE)
        if p._match(TokenType.ELSE):
            default = _otherwise(p)
            break

        # Parse next branch
        branch_if = _when_branch(p, base_expr)
        if branch_if:
            ifs.append(branch_if)

    # Check for otherwise/else without preceding comma (optional trailing comma)
    if default is None and p._match(TokenType.ELSE):
        default = _otherwise(p)

    for branch in ifs:
        if branch.args.get("true") is None:
            p.raise_coded(dx.MISSING_EXPRESSION, what="a result", after="then")
    return exp.Case(ifs=ifs, default=default)


def _otherwise(p: ASQLParser) -> exp.Expr:
    default = _when_result(p)
    if default is None:
        p.raise_coded(dx.MISSING_EXPRESSION, what="a result", after="otherwise")
    return t.cast(exp.Expr, default)


def _when_is_condition(p: ASQLParser, base_expr: exp.Expr, negate: bool) -> exp.Expr:
    """`is <value>` in a when branch: IS for NULL and booleans, = otherwise."""
    value = p._parse_unary()
    if isinstance(value, (exp.Null, exp.Boolean)):
        condition: exp.Expr = exp.Is(this=base_expr.copy(), expression=value)
        return exp.Not(this=condition) if negate else condition
    if negate:
        return exp.NEQ(this=base_expr.copy(), expression=value)
    return exp.EQ(this=base_expr.copy(), expression=value)


def _when_result(p: ASQLParser) -> exp.Expr | None:
    """Parse the result part of a when branch, stopping at comma/else/otherwise."""
    # A full expression (`y + 1`, `a ?? b`): commas and `otherwise` (ELSE)
    # are not operators, so parsing stops where the branch ends.
    return p._parse_assignment()


def _when_branch(p: ASQLParser, base_expr: exp.Expr | None) -> exp.If | None:
    """Parse a single when branch: <condition> then <result>."""
    condition: exp.Expr | None = None

    if base_expr is not None:
        # Simple case: branch starts with operator or value
        if p._match(TokenType.IS):
            condition = _when_is_condition(p, base_expr, negate=p._match(TokenType.NOT))
        elif p._match(TokenType.IN):
            values = p._parse_wrapped_csv(p._parse_unary)
            condition = exp.In(this=base_expr.copy(), expressions=values)
        elif p._match_set(
            {
                TokenType.LT,
                TokenType.GT,
                TokenType.LTE,
                TokenType.GTE,
                TokenType.EQ,
                TokenType.NEQ,
            }
        ):
            assert p._prev is not None  # _match_set advanced past the matched token
            op_token = p._prev.token_type
            value = p._parse_unary()
            condition = _build_comparison(p, base_expr.copy(), op_token, value)
        else:
            # Implied equality (`"pending" then …`), or a condition of its
            # own (`when n < 10 then a, n < 100 then b`): a predicate
            # stands alone, anything else compares against the base.
            value = p._parse_conjunction()
            if isinstance(value, (exp.Predicate, exp.Connector, exp.Not)):
                condition = value
            elif value:
                condition = exp.EQ(this=base_expr.copy(), expression=value)
    else:
        # Searched case: full condition
        condition = p._parse_conjunction()

    if condition is None:
        return None

    p._match(TokenType.THEN)
    result = _when_result(p)
    return exp.If(this=condition, true=result)


# Comparison operator token -> expression class mapping
COMPARISON_OPS = {
    TokenType.GT: exp.GT,
    TokenType.GTE: exp.GTE,
    TokenType.LT: exp.LT,
    TokenType.LTE: exp.LTE,
    TokenType.EQ: exp.EQ,
    TokenType.NEQ: exp.NEQ,
    TokenType.NULLSAFE_EQ: exp.NullSafeEQ,
}


def _build_comparison(
    p: ASQLParser, left: exp.Expr, op_token: TokenType, right: exp.Expr | None
) -> exp.Expr:
    """Build a comparison expression from operator token."""
    expr_class = COMPARISON_OPS.get(op_token, exp.EQ)
    return expr_class(this=left, expression=right)


def _is_position(index: exp.Expr) -> bool:
    return isinstance(index, exp.Literal) and index.is_int


def brackets(
    p: ASQLParser, parse_next: Next, this: exp.Expr | None = None
) -> exp.Expr | None:
    """Override to handle:
    1. Python-style list comprehensions: [expr for var in arr]
    2. ASQL slice syntax: expr[start:end]

    List comprehensions are converted to ARRAY(SELECT expr FROM UNNEST(arr) AS var).

    ASQL supports python-style slices for strings:
      - expr[start:end] → SUBSTRING(expr, start, end - start + 1)
      - expr[start:]    → SUBSTRING(expr, start)
      - expr[:end]      → LEFT(expr, end)
      - expr[-n:]       → RIGHT(expr, n)

    SQLGlot natively parses slices as exp.Slice inside exp.Bracket; we translate that AST
    into portable string functions here (parser-level, not regex).
    """
    # Check for list comprehension: [expr for var in arr [if condition]]
    # Only when not indexing (this is None) and we see L_BRACKET
    if this is None and p._match(TokenType.L_BRACKET, advance=False):
        # Check if this is a list comprehension by looking for 'for ... in' pattern
        if _is_list_comprehension(p):
            return _list_comprehension(p)

    parsed = parse_next(this)
    if not isinstance(parsed, exp.Bracket):
        return parsed

    # `a[0]` is the first element on every target: said as a position from
    # zero, sqlglot moves it to the target's base whether or not it knows
    # that `a` is an array. `a[0][1]` arrives as one tree.
    inner: exp.Expr = parsed
    while isinstance(inner, exp.Bracket):
        if len(inner.expressions) == 1 and _is_position(inner.expressions[0]):
            inner.set("offset", 0)
        inner = inner.this

    # Only handle single slice, e.g. email[1:5]
    if len(parsed.expressions) != 1:
        return parsed

    slice_expr = parsed.expressions[0]
    if not isinstance(slice_expr, exp.Slice):
        return parsed

    base = parsed.this
    start = slice_expr.this
    end = slice_expr.expression

    if start is None and end is None:
        return base

    if start is None and end is not None:
        return own.FirstCharacters(this=base, expression=end)

    if start is not None and end is None:
        start_num: int | None = None
        if isinstance(start, exp.Literal) and start.is_number:
            try:
                start_num = int(start.to_py())
            except (ValueError, TypeError):
                start_num = None
        elif (
            isinstance(start, exp.Neg)
            and isinstance(start.this, exp.Literal)
            and start.this.is_number
        ):
            try:
                start_num = -int(start.this.to_py())
            except (ValueError, TypeError):
                start_num = None

        if start_num is not None and start_num < 0:
            return own.LastCharacters(
                this=base, expression=exp.Literal.number(str(-start_num))
            )
        return exp.Substring(this=base, start=start)

    # start and end are present
    if start is not None and end is not None:
        if (
            isinstance(start, exp.Literal)
            and start.is_number
            and isinstance(end, exp.Literal)
            and end.is_number
        ):
            try:
                start_num = int(start.to_py())
                end_num = int(end.to_py())
                length_num = end_num - start_num + 1
                return exp.Substring(
                    this=base,
                    start=start,
                    length=exp.Literal.number(str(length_num)),
                )
            except (ValueError, TypeError):
                pass

        length = exp.Add(
            this=exp.Sub(this=end.copy(), expression=start.copy()),
            expression=exp.Literal.number(1),
        )
        return exp.Substring(this=base, start=start, length=length)

    return parsed


def _is_list_comprehension(p: ASQLParser) -> bool:
    """Check if we're at the start of a list comprehension.

    Looks ahead for pattern: [expr for var in arr [if condition]]
    """
    if not p._match(TokenType.L_BRACKET, advance=False):
        return False

    # Scan ahead to determine if this is list comprehension syntax
    bracket_depth = 0
    found_for = False
    found_in = False

    i = p._index
    while i < len(p._tokens):
        tok = p._tokens[i]

        if tok.token_type == TokenType.L_BRACKET:
            bracket_depth += 1
        elif tok.token_type == TokenType.R_BRACKET:
            bracket_depth -= 1
            if bracket_depth == 0:
                break
        elif bracket_depth == 1:  # Only at top level within the brackets
            if tok.token_type == TokenType.FOR or (
                tok.token_type == TokenType.VAR and tok.text.upper() == "FOR"
            ):
                found_for = True
            elif found_for and (
                tok.token_type == TokenType.IN
                or (tok.token_type == TokenType.VAR and tok.text.upper() == "IN")
            ):
                found_in = True
                break

        i += 1

    return found_for and found_in


def _list_comprehension(p: ASQLParser) -> exp.Expr:
    """Parse Python-style list comprehension: [expr for var in arr [if condition]]

    For DuckDB: keeps as exp.Array(Comprehension) for native [x FOR x IN arr] syntax
    For others: converts to ARRAY(SELECT expr FROM UNNEST(arr) AS var [WHERE condition])

    Uses SQLGlot's built-in _parse_comprehension which returns exp.Comprehension.
    """
    p._advance()  # consume [

    # SQLGlot's _parse_assignment() handles "expr FOR var IN arr [IF cond]"
    # and returns exp.Comprehension
    parsed = p._parse_assignment()

    # Expect ]
    if not p._match(TokenType.R_BRACKET):
        p.raise_coded(dx.UNCLOSED, closer="]", opened="the list comprehension")

    # Keep as Comprehension AST - dialect-specific conversion happens in compile()
    # DuckDB: native [x FOR x IN arr] syntax
    # Others: ARRAY(SELECT ... FROM UNNEST(...))
    if isinstance(parsed, exp.Comprehension):
        return exp.Array(expressions=[parsed])

    # Not a comprehension - return as array literal
    return exp.Array(expressions=[parsed] if parsed else [])


def null_equality(
    p: ASQLParser, parse_next: Next, parse_is: bool = True
) -> exp.Expr | None:
    """Parse equality with NULL handling.

    `== null` becomes `IS NULL`
    """
    eq = parse_next(parse_is=parse_is)
    _reject_comparison_chain(p, eq)
    if not isinstance(eq, (exp.EQ, exp.NEQ)):
        return eq

    # NULL handling: == null → IS NULL, != null → IS NOT NULL
    if isinstance(eq.expression, exp.Null):
        this, null = eq.this, eq.expression
    elif isinstance(eq.this, exp.Null):
        this, null = eq.expression, eq.this
    else:
        return eq
    return exp.Is(this=this, expression=null, negate=isinstance(eq, exp.NEQ))


_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


def _reject_comparison_chain(p: ASQLParser, node: exp.Expr | None) -> None:
    """`1 < x < 10`, `a > 1 & b > 1` (`&` binds tighter than `>`): a
    comparison with a comparison for an operand, not in parentheses."""
    if not isinstance(node, _COMPARISONS):
        return
    inner = next(
        (
            side
            for side in (node.this, node.expression)
            if isinstance(side, _COMPARISONS)
        ),
        None,
    )
    if inner is None:
        return
    bitwise = any(
        isinstance(side, exp.BitwiseAnd)
        for side in (node.this, node.expression, inner.this, inner.expression)
    )
    raise ASQLCompilationError.at_node(
        dx.COMPARISON_CHAIN,
        node,
        p.sql,
        written=node.sql(dialect=p.dialect),
        reading=": `&` inside an expression is the bitwise operator, and "
        "binds tighter than a comparison"
        if bitwise
        else "",
        remedy="Write `and` between two conditions."
        if bitwise
        else "Write two conditions joined with `and` (`1 < x and x < 10`), "
        "or put the comparison that is meant as a value in parentheses: "
        f"`({inner.sql(dialect=p.dialect)})`.",
    )


def is_a_value(
    p: ASQLParser, parse_next: Next, this: exp.Expr | None
) -> exp.Expr | None:
    """`x is 'a'` is `x = 'a'`, and `x is not 'a'` is `x != 'a'`, as in a
    `when` branch. `is null`, `is true` and `is false` stay SQL's IS."""
    parsed = parse_next(this)
    test = parsed.this if isinstance(parsed, exp.Not) else parsed
    if not isinstance(test, exp.Is) or isinstance(
        test.expression, (exp.Null, exp.Boolean)
    ):
        return parsed
    compare = exp.NEQ if isinstance(parsed, exp.Not) else exp.EQ
    return compare(this=test.this, expression=test.expression)


def _interval(p: t.Any, unit: str, number: str) -> exp.Interval:
    """`number` of `unit` (`day`, `days`) as an interval."""
    interval = units.BY_WORD[unit].interval(number)
    if interval is not None:
        return interval
    raise p.coded_error(
        QUARTERS_NOT_WHOLE_MONTHS,
        None,
        ASQLCompilationError,
        number=number,
        months=format((decimal.Decimal(number) * 3).normalize(), "f"),
    )


def ternary(p: ASQLParser, parse_next: Next) -> exp.Expr | None:
    """Parse assignment expressions with ternary operator support.

    Ternary: `condition ? true_value : false_value` → `CASE WHEN condition THEN true_value ELSE false_value END`

    Following ClickHouse's elegant pattern - check for ? AFTER parsing expression,
    then recursively parse true/false values. Handles nested ternaries automatically.
    """
    this = parse_next()

    if p._match(TokenType.PLACEHOLDER):  # Found ?
        true = p._parse_assignment()
        if true is None:
            p.raise_coded(dx.MISSING_EXPRESSION, what="a value", after="?")
        false = None
        if p._match(TokenType.COLON):
            false = p._parse_assignment()
            if false is None:
                p.raise_coded(dx.MISSING_EXPRESSION, what="a value", after=":")
        return p.expression(exp.If(this=this, true=true, false=false))

    return this


def _relative_date(p: ASQLParser, start_index: int) -> exp.Expr | None:
    """Parse relative date literals like `7 days ago` / `3 months from now`."""
    if not p._match(TokenType.NUMBER, advance=False):
        p._retreat(start_index)
        return None

    assert p._curr is not None  # _match(advance=False) matched: _curr is the token
    number_text = p._curr.text
    p._advance()

    if not (p._curr and p._curr.text.lower() in TIME_UNITS):
        p._retreat(start_index)
        return None

    unit_text = p._curr.text.lower()
    p._advance()

    now: exp.Expr = (
        exp.CurrentDate()
        if p.setting("relative_date_type", "timestamp") == "date"
        else exp.CurrentTimestamp()
    )
    if p._match_text_seq("AGO"):
        return exp.Sub(this=now, expression=_interval(p, unit_text, number_text))

    if p._match_text_seq("FROM", "NOW"):
        return exp.Add(this=now, expression=_interval(p, unit_text, number_text))

    p._retreat(start_index)
    return None


def date_arithmetic(
    p: ASQLParser, parse_next: Next, parse_mod: bool = True
) -> exp.Expr | None:
    """Parse factor expressions with ASQL date arithmetic.

    Extensions:
    - Date arithmetic: `created_at + 7 days` → `created_at + INTERVAL '7' DAY`
    - Date arithmetic: `due_date - 1 month` → `due_date - INTERVAL '1' MONTH`

    Uses idiomatic SQLGlot save/retreat pattern for lookahead.
    """
    this = parse_next(parse_mod=parse_mod)

    # Check for date arithmetic: expr +/- NUMBER TIME_UNIT
    while p._curr:
        op_class: type[exp.Add | exp.Sub] | None = None
        if p._match(TokenType.PLUS):
            op_class = exp.Add
        elif p._match(TokenType.DASH):
            op_class = exp.Sub
        else:
            break

        # Save position after operator
        index = p._index

        # Check for NUMBER TIME_UNIT pattern
        if p._match(TokenType.NUMBER, advance=False):
            number = p._curr.text
            p._advance()

            if p._curr and p._curr.text.lower() in TIME_UNITS:
                unit = p._curr.text.lower()

                # Check next token - make sure it's not "ago" or "from now"
                # (those are standalone relative date patterns, not date arithmetic)
                p._advance()  # Move to check what comes after TIME_UNIT
                if p._curr and p._curr.text.lower() in ("ago", "from"):
                    # Retreat to before operator - let _parse_unary handle it
                    p._retreat(index - 1)
                    break

                interval = _interval(p, unit, number)
                assert op_class is not None
                this = op_class(this=this, expression=interval)
                continue

        # Not a date arithmetic pattern, retreat and let normal parsing handle it
        p._retreat(index - 1)  # Back to before operator
        break

    return this


def date_literal(p: ASQLParser) -> exp.Expr | None:
    """Parse @ date literal.

    @2024-01-15 → exp.Date(this='2024-01-15')
    @2024-01-15T10:30:00 → exp.Timestamp(this='2024-01-15 10:30:00')

    Following DuckDB's PLACEHOLDER_PARSERS pattern.
    """
    # Check if we have a date pattern: NUMBER - NUMBER - NUMBER
    if not p._match(TokenType.NUMBER, advance=False):
        return None

    index = p._index

    # Parse year
    if not p._curr or not p._curr.text.isdigit():
        return None
    year = p._curr.text
    if len(year) != 4:
        return None  # Not a 4-digit year
    p._advance()

    # Parse first dash
    if not p._match(TokenType.DASH):
        p._retreat(index)
        return None

    # Parse month
    if not p._match(TokenType.NUMBER, advance=False):
        p._retreat(index)
        return None
    month = p._curr.text
    p._advance()

    # Parse second dash
    if not p._match(TokenType.DASH):
        p._retreat(index)
        return None

    # Parse day
    if not p._match(TokenType.NUMBER, advance=False):
        p._retreat(index)
        return None
    day = p._curr.text
    p._advance()

    date_str = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
    try:
        datetime.date.fromisoformat(date_str)
    except ValueError:
        p.raise_coded(dx.INVALID_DATE_LITERAL, literal=date_str, kind="a date")

    # A time follows as `T10`, `T10:30` or `T10:30:15`; the tokenizer joins
    # the T with the hour.
    if not (
        p._curr
        and p._curr.token_type == TokenType.VAR
        and p._curr.text[:1].upper() == "T"
        and p._curr.text[1:].isdigit()
    ):
        return exp.Date(this=exp.Literal.string(date_str))
    parts = [p._curr.text[1:]]
    p._advance()
    while len(parts) < 3 and p._match(TokenType.COLON):
        if not p._match(TokenType.NUMBER):
            p.raise_coded(dx.MISSING_NUMBER, after=f"@{date_str}T{':'.join(parts)}:")
        parts.append(p._prev.text)
    parts += ["00"] * (3 - len(parts))
    time_str = ":".join(part.zfill(2) for part in parts)
    try:
        datetime.time.fromisoformat(time_str)
    except ValueError:
        p.raise_coded(
            dx.INVALID_DATE_LITERAL,
            literal=f"{date_str}T{time_str}",
            kind="a time of day",
        )
    return exp.Timestamp(this=exp.Literal.string(f"{date_str} {time_str}"))


def relative_date(p: ASQLParser, parse_next: Next) -> exp.Expr | None:
    """`7 days ago` / `3 months from now`, before anything else at this level."""
    found = _relative_date(p, p._index)
    return found if found is not None else parse_next()


def row_number(p: ASQLParser, parse_next: Next) -> exp.Expr | None:
    """`row number()` for ROW_NUMBER(), with its window."""
    index = p._index
    if p._match_text_seq("ROW", "NUMBER") and p._match(TokenType.L_PAREN):
        if not p._match(TokenType.R_PAREN):
            p.raise_coded(dx.UNCLOSED, closer=")", opened="`row number(`")
        return t.cast("exp.Expr | None", p._parse_window(exp.RowNumber()))
    p._retreat(index)
    return parse_next()


# =============================================================================
# Registrations
# =============================================================================

# -- layers around parser methods ---------------------------------------------

plugin.syntax("_parse_assignment")(ternary)
plugin.syntax("_parse_equality")(null_equality)
plugin.syntax("_parse_is")(is_a_value)
plugin.syntax("_parse_bitwise")(dangling_coalesce)
plugin.syntax("_parse_factor")(date_arithmetic)
plugin.syntax("_parse_unary")(row_number)
plugin.syntax("_parse_unary")(relative_date)
plugin.syntax("_parse_field")(field_starters)
plugin.syntax("_parse_bracket")(brackets)
plugin.syntax("_parse_pivot")(pivot)
plugin.syntax("_parse_dcolon")(timezone_cast)

# -- token tables -------------------------------------------------------------

# `&&` is AND.
plugin.table("CONJUNCTION", TokenType.DAMP, exp.And)

# `#` starts the count shorthand; `@` a date literal.
plugin.table(
    "PRIMARY_PARSERS", TokenType.HASH, lambda p, token: count_shorthand(p, token)
)
plugin.table("PLACEHOLDER_PARSERS", TokenType.PARAMETER, date_literal)

# `?` is the ternary operator, so it is not a column operator; `::` casts, or
# converts a timezone.
plugin.table("COLUMN_OPERATORS", TokenType.PLACEHOLDER, REMOVE)
plugin.table("COLUMN_OPERATORS", TokenType.DCOLON, _dcolon)

# Hive-only ordering modifiers: every non-Hive generator silently drops them,
# so a `sort by` typo would vanish without a trace. Error instead.
for _token, _keyword in (
    (TokenType.SORT_BY, "sort by"),
    (TokenType.CLUSTER_BY, "cluster by"),
    (TokenType.DISTRIBUTE_BY, "distribute by"),
):
    plugin.table(
        "QUERY_MODIFIER_PARSERS",
        _token,
        functools.partial(_reject_hive_only_modifier, keyword=_keyword),
    )
