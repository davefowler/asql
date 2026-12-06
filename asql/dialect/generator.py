"""ASQL Generator.

Converts SQLGlot AST back to ASQL syntax.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.generator import Generator
from sqlglot.optimizer.scope import find_all_in_scope
from sqlglot.transforms import eliminate_window_clause

from asql import date_differences
from asql.core.diagnostics import Declared, DiagnosticDef
from asql.core.macros import nested_too_deeply
from asql.dialect.staging import ORDER_BEFORE_PROJECTION
from asql.errors import ASQLCompilationError
from asql.functions import (
    ALIAS_FUNC_META,
    DATE_DIFF_UNITS,
    DATE_TRUNC_FUNCS,
    unit_function_arg,
)

if t.TYPE_CHECKING:
    from asql.stdlib.diagnostics import reverse as dx
else:
    # The standard library's modules import this one.
    dx = Declared("asql.stdlib.diagnostics.reverse")

if t.TYPE_CHECKING:
    from asql.core import Registry

# ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
# `MONTH(x)`. Value: (documented `<unit> of <period>` spelling, EXTRACT part).
EXTRACTION_SPELLINGS: dict[type[exp.Expr], tuple[str | None, str]] = {
    exp.Month: ("month of year", "MONTH"),
    exp.Quarter: ("quarter of year", "QUARTER"),
    exp.Day: ("day of month", "DAY"),
    exp.DayOfMonth: ("day of month", "DAY"),
    exp.Week: ("week of year", "WEEK"),
    exp.WeekOfYear: ("week of year", "WEEK"),
    exp.DayOfYear: ("day of year", "DOY"),
    exp.Year: (None, "YEAR"),
    exp.Hour: (None, "HOUR"),
    exp.Minute: (None, "MINUTE"),
    exp.Second: (None, "SECOND"),
}

_TRUNC_UNIT_FUNCTIONS = frozenset(
    {"year", "quarter", "month", "week", "day", "hour", "minute", "second"}
)


def extraction_sql(expression: exp.Expr, generator: Generator) -> str:
    spelling, part = EXTRACTION_SPELLINGS[type(expression)]
    arg = expression.this
    if spelling and isinstance(arg, exp.Column):
        return f"{spelling} {generator.sql(arg)}"
    return f"EXTRACT({part} FROM {generator.sql(arg)})"


def paren_sql(expression: exp.Paren, generator: Generator) -> str:
    written = expression.meta.get(ALIAS_FUNC_META)  # shifted Sunday week
    if written:
        return f"{written}({generator.sql(unit_function_arg(expression))})"
    return generator.paren_sql(expression)


def trunc_sql(
    expression: exp.DateTrunc | exp.TimestampTrunc, generator: Generator
) -> str:
    unit = expression.args["unit"]
    if isinstance(unit, exp.WeekStart):
        # A parsed `week(x)` keeps its written name; its start is the setting's.
        name = expression.meta.get(ALIAS_FUNC_META) or f"week_{unit.name.lower()}"
    elif unit.name.lower() == "week":
        name = (
            "week_monday"  # plain DATE_TRUNC('week') is Monday-start outside BigQuery
        )
    else:
        name = unit.name.lower()
    if expression.args.get("zone") is None and (
        name in _TRUNC_UNIT_FUNCTIONS or name.startswith("week_") or name == "week"
    ):
        return f"{name}({generator.sql(expression.this)})"
    return generator.function_fallback_sql(expression)


# The SELECT clauses `select_sql` prints. Any other clause on a query raises:
# printing the query without it would change what it returns.
_PRINTED_SELECT_ARGS = frozenset(
    {
        "with_",
        "expressions",
        "distinct",
        "from_",
        "joins",
        "where",
        "group",
        "having",
        "qualify",
        "windows",
        "order",
        "limit",
        "offset",
    }
)
_SELECT_CLAUSE_NAMES = {
    "hint": "an optimizer hint",
    "into": "SELECT INTO",
    "match": "MATCH_RECOGNIZE",
    "laterals": "LATERAL VIEW",
    "connect": "CONNECT BY",
    "pivots": "PIVOT",
    "prewhere": "PREWHERE",
    "distribute": "DISTRIBUTE BY",
    "sort": "SORT BY",
    "cluster": "CLUSTER BY",
    "locks": "FOR UPDATE / FOR SHARE",
    "sample": "TABLESAMPLE on a query",
    "settings": "SETTINGS",
    "format": "FORMAT",
    "options": "OPTION (...)",
    "for_": "FOR XML / FOR JSON",
    "exclude": "SELECT ... EXCLUDE",
    "operation_modifiers": "SELECT modifiers",
}
_PRINTED_JOIN_ARGS = frozenset({"this", "on", "side", "kind", "using", "method"})
_GROUPING_SETS: dict[str, tuple[type[exp.Expr], str]] = {
    "rollup": (exp.Rollup, "GROUP BY ROLLUP"),
    "cube": (exp.Cube, "GROUP BY CUBE"),
    "grouping_sets": (exp.GroupingSets, "GROUP BY GROUPING SETS"),
}
# Nodes whose `safe` flag is a TRY_ function (on `||`, CONCAT and `/` the
# flag is about NULL and zero handling instead) and that print without it.
_TRY_VARIANTS = (
    exp.Decrypt,
    exp.DecryptRaw,
    exp.JSONCast,
    exp.ParseJSON,
    exp.StrToDate,
    exp.StrToTime,
    exp.ToBinary,
    exp.ToBoolean,
    exp.ToFile,
    exp.ToNumber,
    exp.TsOrDsToDate,
    exp.TsOrDsToTime,
)
_ONE_QUERY_PER_LEVEL = (
    "Write one query per grouping level and combine them with `union all`."
)
_WRITE_ON = "Write the join with ON, naming the table each column comes from."


def no_spelling(
    what: str,
    instead: str,
    definition: DiagnosticDef | None = None,
    node: exp.Expr | None = None,
) -> ASQLCompilationError:
    """The error for SQL that ASQL cannot say: never print the query without it.

    `definition` is the code for this kind of clause (`ERR-NO-ASQL-SPELLING`
    when it has none of its own); `node`, when given, places the error.
    """
    return ASQLCompilationError.from_code(
        definition or dx.NO_ASQL_SPELLING, node=node, clause=what, advice=instead
    )


def _source_identifier(source: exp.Expr) -> exp.Identifier | None:
    """The name columns of a FROM or JOIN source are qualified with."""
    alias = source.args.get("alias")
    if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier):
        return alias.this
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return source.this
    return None


def _unqualified_star(projection: exp.Expr) -> bool:
    """`*`, `* EXCLUDE (...)`, `COLUMNS(*)`; not `t.*` and not `COUNT(*)`."""
    return any(
        not isinstance(star.parent, (exp.Column, exp.Count))
        for star in projection.find_all(exp.Star)
    )


def using_to_on(select: exp.Select) -> None:
    """Rewrite `JOIN u USING (a)` as `JOIN u ON t.a = u.a`, in place.

    ASQL joins take a condition. USING also merges the two columns into one,
    so a bare `a` elsewhere in the query is qualified with the side whose
    value it has. An unqualified `*` has no such rewrite: over USING it
    returns the merged column once, over ON once per table (and for RIGHT and
    FULL joins the first of the two is NULL where the merged one is not), so
    it is refused. `t.*` and `count(*)` mean the same either way.
    """
    for index, join in enumerate(select.args.get("joins") or []):
        using = join.args.get("using")
        if not using:
            continue
        if any(_unqualified_star(projection) for projection in select.expressions):
            raise no_spelling(
                "SELECT * over a JOIN ... USING, which returns the USING column once",
                "List the columns in the SELECT, or write the join with ON.",
                dx.SQL_JOIN_USING,
                join,
            )
        from_ = select.args.get("from_")
        left = _source_identifier(from_.this) if from_ else None
        right = _source_identifier(join.this)
        if index > 0 or left is None or right is None:
            # With several tables before it, USING does not say which one
            # the column is read from.
            raise no_spelling(
                "USING on a join that follows another join",
                _WRITE_ON,
                dx.SQL_JOIN_USING,
                join,
            )
        names = {identifier.name.lower() for identifier in using}
        merged = [
            column
            for column in find_all_in_scope(select, exp.Column)
            if not column.table and column.name.lower() in names
        ]
        side = join.side.upper()
        if merged and side == "FULL":
            raise no_spelling(
                "a column merged by FULL JOIN ... USING",
                f"Write `coalesce({left.name}.{merged[0].name}, "
                f"{right.name}.{merged[0].name})` and join with ON.",
                dx.SQL_JOIN_USING,
                join,
            )
        owner = right if side == "RIGHT" else left
        for column in merged:
            column.set("table", owner.copy())
        join.set("using", None)
        join.set(
            "on",
            exp.and_(
                *(
                    exp.column(identifier.copy(), table=left.copy()).eq(
                        exp.column(identifier.copy(), table=right.copy())
                    )
                    for identifier in using
                )
            ),
        )


def _null_ordering(expression: exp.Ordered) -> str:
    """` nulls first` / ` nulls last` when it is not what ASQL does anyway.

    ASQL sorts NULL as the smallest value: first ascending, last descending.
    sqlglot's parsers record the source dialect's default on the node, so a
    PostgreSQL `ORDER BY a` (NULLs last) prints its ordering.
    """
    nulls_first = expression.args.get("nulls_first")
    if nulls_first is None or bool(nulls_first) is not bool(
        expression.args.get("desc")
    ):
        return ""
    return " nulls first" if nulls_first else " nulls last"


# What `::` can follow as printed: it binds tighter than every operator.
_CAST_OPERAND_ATOMS = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Paren,
    exp.Subquery,
    exp.Cast,
    exp.Bracket,
    exp.Dot,
    exp.Null,
    exp.Boolean,
    exp.Var,
    exp.Placeholder,
    exp.Parameter,
)


def _is_single_call(text: str) -> bool:
    """Whether `text` is one word or one call `name(...)`, as opposed to an
    operator spelling (`a ?? b`, `7 days ago`) or `f(a) ?? g(b)`."""
    name, paren, rest = text.partition("(")
    if not name.replace(".", "").replace("_", "").isalnum():
        return False
    if not paren:
        return True
    depth, quote = 1, ""
    for position, char in enumerate(rest):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return position == len(rest) - 1
    return False


def cast_operand_sql(operand: exp.Expr | None, text: str) -> str:
    """`text` in parentheses unless `::` applies to all of it as printed:
    `(a + 1)::INT`, because `a + 1::INT` casts the 1."""
    if isinstance(operand, exp.Window):
        tight = text.endswith(")")
    elif isinstance(operand, exp.Func) and not isinstance(operand, exp.Cast):
        tight = _is_single_call(text)
    else:
        tight = isinstance(operand, _CAST_OPERAND_ATOMS) and not text.startswith("-")
    return text if tight else f"({text})"


class ASQLGenerator(Generator):
    """Generator for ASQL. Converts SQLGlot AST back to ASQL syntax.

    Settings are read from self.dialect.settings:
        asql = ASQL(cast="function", equality="double")
        sqlglot.transpile(sql, read="postgres", write=asql)

    Style settings:
        - equality: "single" (=) or "double" (==)
        - count: "hash" (#) or "function" (count(*))
        - coalesce: "operator" (??) or "function" (coalesce())
        - descending: "prefix" (-col) or "suffix" (col DESC)
        - cast: "double_colon" (::) or "function" (CAST())
        - quotes: "double" (") or "single" (')
        - function_shorthand: "underscore", "space", or "parens"

    Handles ASQL-specific output formatting:
    - CAST(x AS TYPE) → x::TYPE (if cast="double_colon")
    - WITH cte AS (...) → from ... stash as cte
    - SELECT * FROM → from
    - Joins with symbols: INNER JOIN → &
    - Pipeline-style formatting with newlines between stages
    """

    # `day of week d` counts from 0 (Sunday); SQL that counts from 1 prints
    # as `(DAY_OF_WEEK(d) + 1)`.
    DAYOFWEEK_ZERO_BASED = True

    def generate(self, expression: exp.Expr, copy: bool = True) -> str:
        try:
            return super().generate(expression, copy=copy)
        except RecursionError:
            # sqlglot prints the tree on the Python stack.
            raise nested_too_deeply() from None

    def maybe_comment(
        self,
        sql: str,
        expression: exp.Expr | None = None,
        comments: list[str] | None = None,
        separated: bool = False,
    ) -> str:
        """Override to always put comments on their own line for readability.

        ASQL output should be readable pipeline-style, so comments get their own line:
            /* header comment */
            from users
            where status = 'active'
        """
        if not self.comments:
            comments = None
        elif comments is None and expression is not None:
            comments = expression.comments

        if not comments or isinstance(expression, self.EXCLUDE_COMMENTS):
            return sql

        comments_sql = " ".join(
            f"/*{self.sanitize_comment(comment)}*/" for comment in comments if comment
        )

        if not comments_sql:
            return sql

        # For ASQL, always put comments on their own line (before the SQL)
        # This makes the pipeline output much more readable
        if sql and not sql[0].isspace():
            return f"{comments_sql}\n{sql}"
        return f"{comments_sql}{sql}"

    def _get_setting(self, name: str, default: t.Any = None) -> t.Any:
        """Get a style setting from dialect.settings with fallback to default."""
        if hasattr(self.dialect, "settings"):
            return self.dialect.settings.get(name, default)
        return default

    # Per-node spellings come from the registry (asql/stdlib/spellings.py
    # for the built-in ones); `bind` installs them.
    @classmethod
    def for_registry(cls, registry: Registry) -> type[ASQLGenerator]:
        """A generator class with `registry`'s spellings."""
        extended = type(cls.__name__, (cls,), {})
        bind(extended, registry)
        return extended

    # Join symbols for ASQL output
    # Maps (side, kind) combinations to ASQL syntax
    JOIN_SYMBOLS: dict[str, str] = {
        "INNER": "&",
        "LEFT": "&?",
        "LEFT OUTER": "&?",
        "RIGHT": "?&",
        "RIGHT OUTER": "?&",
        "FULL": "?&?",
        "FULL OUTER": "?&?",
        "CROSS": "cross join",
    }

    def count_sql(self, expression: exp.Count) -> str:
        """Generate count syntax based on settings.

        If count="hash" (default): #
        If count="function": COUNT(*)
        """
        count_style = self._get_setting("count", "hash")

        # Check if it's COUNT(*)
        this = expression.this
        is_star = isinstance(this, exp.Star) or this is None

        # `# FILTER(WHERE ...)` does not parse; COUNT(*) FILTER(...) does.
        filtered = isinstance(expression.parent, exp.Filter)
        if count_style == "hash" and is_star and not filtered:
            return "#"
        else:
            # Standard count function
            if is_star:
                return "COUNT(*)"
            else:
                return f"COUNT({self.sql(this)})"

    def coalesce_sql(self, expression: exp.Coalesce) -> str:
        """Generate coalesce syntax based on settings.

        If coalesce="operator" (default): a ?? b
        If coalesce="function": COALESCE(a, b)
        """
        coalesce_style = self._get_setting("coalesce", "operator")

        # Coalesce has 'this' (first arg) and 'expressions' (remaining args)
        first = expression.this
        rest = expression.expressions or []

        all_args = [first] + list(rest) if first else list(rest)
        args = [self.sql(e) for e in all_args]

        if coalesce_style == "operator" and len(args) == 2:
            return f"{args[0]} ?? {args[1]}"
        else:
            return f"COALESCE({', '.join(args)})"

    def eq_sql(self, expression: exp.EQ) -> str:
        """Generate equality syntax based on settings.

        If equality="single" (default): a = b
        If equality="double": a == b
        """
        equality_style = self._get_setting("equality", "single")
        left = self.sql(expression, "this")
        right = self.sql(expression, "expression")

        if equality_style == "double":
            return f"{left} == {right}"
        else:
            return f"{left} = {right}"

    def ordered_sql(self, expression: exp.Ordered) -> str:
        """Generate ORDER BY column syntax based on settings.

        If descending="prefix" (default): -col
        If descending="suffix": col DESC
        """
        if expression.args.get("with_fill"):
            raise no_spelling(
                "ORDER BY ... WITH FILL", "Use `spine by` to fill gaps in a series."
            )
        descending_style = self._get_setting("descending", "prefix")
        col = self.sql(expression, "this")
        nulls = _null_ordering(expression)

        if expression.args.get("desc"):
            if descending_style == "prefix":
                return f"-{col}{nulls}"
            return f"{col} DESC{nulls}"
        return f"{col}{nulls}"

    def cast_sql(self, expression: exp.Cast, safe_prefix: str | None = None) -> str:
        """Generate ASQL cast syntax based on settings.

        If cast="double_colon" (default): x::TYPE
        If cast="function": CAST(x AS TYPE)

        TRY_CAST (BigQuery's SAFE_CAST) returns NULL where CAST fails, and
        `::` is a plain cast, so it always prints as TRY_CAST(x AS TYPE).
        """
        cast_style = self._get_setting("cast", "double_colon")
        expr_sql = self.sql(expression, "this")
        type_sql = self.sql(expression, "to")

        if safe_prefix:
            return f"{safe_prefix}CAST({expr_sql} AS {type_sql})"
        if cast_style == "function":
            return f"CAST({expr_sql} AS {type_sql})"
        else:
            return f"{cast_operand_sql(expression.this, expr_sql)}::{type_sql}"

    def datediff_sql(self, expression: exp.Expr) -> str:
        """Keep what a date difference counts (see `asql.date_differences`).

        ASQL's `datediff(end, start, unit)` is the whole units elapsed. One
        that counts the unit boundaries crossed (Dec 31 to Jan 1 is 1 year)
        is, in ASQL, the difference of the two values truncated to the unit:
        `DATEDIFF(year(end), year(start), YEAR)`.
        """
        what = date_differences.counts(expression)
        unit_node = expression.args.get("unit")
        end, start = expression.this, expression.expression
        if what == date_differences.TARGET:
            return self.func("DATEDIFF", end, start, unit_node)
        if what is None and expression.meta.get(date_differences.EITHER_FORM_META):
            written = expression.sql(
                dialect=expression.meta.get(date_differences.READ_META)
            )
            raise no_spelling(
                f"a DATEDIFF in days that may be either of two forms ({written})",
                "`datediff(end, start)` counts the dates crossed and "
                "`datediff(DAY, start, end)` the whole days, and they are "
                "told apart by where the values stand in the SQL, which a "
                "bare keyword does not record: write `current_date()` with "
                "its parentheses. Or write it in ASQL: "
                "`datediff(day(end), day(start), day)` for the dates "
                "crossed, `datediff(end, start, day)` for the whole days.",
            )
        if what is None:
            raise no_spelling(
                "a date difference that is not known to count whole units "
                "or unit boundaries "
                # As the dialect it was read from writes it; sqlglot's
                # generic form when that is not known.
                f"({expression.sql(dialect=expression.meta.get(date_differences.READ_META))})",
                "`asql.transpile(sql, read=<dialect>, write='asql')` knows "
                "what the DATEDIFF of DuckDB, Snowflake, Redshift, BigQuery, "
                "MySQL, SQL Server, ClickHouse, Databricks and Spark counts. "
                "Otherwise write `datediff(end, start, month)` for "
                "the whole months elapsed, or "
                "`datediff(month(end), month(start), month)` for the month "
                "boundaries crossed.",
            )
        start_day = None
        if isinstance(unit_node, exp.WeekStart):
            # BigQuery's WEEK (Sunday) and WEEK(MONDAY) say where a week starts.
            unit, start_day = "WEEK", unit_node.name.upper()
        elif unit_node is None:
            unit = "DAY"
        else:
            unit = date_differences.date_diff_unit(unit_node.name) or (
                unit_node.name.upper()
            )
            if unit in ("ISOWEEK", "WEEKISO"):
                unit, start_day = "WEEK", "MONDAY"
        plain = unit_node and exp.var(unit)
        if unit in date_differences.SUBSECOND_UNITS:
            return self.func("DATEDIFF", end, start, plain)
        if what == date_differences.WHOLE:
            if unit not in DATE_DIFF_UNITS:
                raise no_spelling(
                    f"the whole {unit.lower()}s elapsed between two values",
                    "ASQL counts whole seconds, minutes, hours, days, weeks, "
                    "months and years: write it from one of those "
                    "(`datediff(end, start, month) / 3` for quarters).",
                )
            return self.func("DATEDIFF", end, start, plain)
        if unit == "WEEK" and start_day is None:
            # Where a plain WEEK begins is the source database's rule.
            start_day = expression.meta.get(date_differences.WEEK_META)
        truncation = f"WEEK_{start_day}" if start_day else unit
        if start_day == "DAY":
            # DuckDB: the midnights crossed, over seven.
            truncation = "DAY"
        if unit == "WEEK" and start_day is None:
            # A plain WEEK starts on the source database's own day
            # (Snowflake: a session parameter), which the node does not say.
            raise no_spelling(
                "a difference in weeks that counts week boundaries "
                "(DATEDIFF(..., WEEK))",
                "Write `datediff(end, start, week)` for the whole weeks "
                "elapsed, or the difference of the truncated dates, "
                "`datediff(week(end), week(start), week)`, for the weeks "
                "crossed from the week start ASQL uses (`week_sunday(x)` "
                "and `week_monday(x)` name one).",
            )
        if truncation not in DATE_TRUNC_FUNCS:
            named = (
                f"weeks that start on {start_day.capitalize()} (WEEK({start_day}))"
                if start_day
                else f"{unit.lower()}s"
            )
            raise no_spelling(
                f"a difference that counts the boundaries of {named}",
                "ASQL truncates to a second, minute, hour, day, month, "
                "quarter or year, and to a week that starts on Sunday or "
                "Monday (`week_sunday(x)`, `week_monday(x)`); the boundaries "
                "crossed are the difference of the truncated values, "
                "`datediff(month(end), month(start), month)`.",
            )
        truncate = DATE_TRUNC_FUNCS[truncation]
        return self.func(
            "DATEDIFF", truncate([end.copy()]), truncate([start.copy()]), plain
        )

    def _other_difference_sql(self, expression: exp.Func) -> str:
        """TIMESTAMPDIFF, DATETIME_DIFF and Redshift's DATEDIFF node, read
        from another dialect: a date difference by what it counts there, and
        refused when that is not known (printed by name it would swap its
        operands and mean something else on each target). Written in ASQL it
        is the call it was."""
        if date_differences.COUNTS_META not in expression.meta:
            return self.function_fallback_sql(expression)
        return self.datediff_sql(expression)

    def datetimediff_sql(self, expression: exp.DatetimeDiff) -> str:
        return self._other_difference_sql(expression)

    def timestampdiff_sql(self, expression: exp.TimestampDiff) -> str:
        return self._other_difference_sql(expression)

    def tsordsdiff_sql(self, expression: exp.TsOrDsDiff) -> str:
        return self._other_difference_sql(expression)

    def preprocess(self, expression: exp.Expr) -> exp.Expr:
        """Refuse the TRY_/SAFE variants that would print as the failing form.

        sqlglot keeps `TRY_TO_NUMBER(x)` as the plain function's node with
        `safe` set, and prints these without it: the query would raise where
        the original returned NULL. TRY_CAST has a spelling (see `cast_sql`).
        """
        expression = super().preprocess(expression)
        for node in expression.walk():
            if isinstance(node, exp.SafeFunc):
                raise no_spelling(
                    "BigQuery's SAFE. prefix",
                    "Guard the argument instead, for example with `when`.",
                    dx.SQL_SAFE_FUNCTION,
                    node,
                )
            if isinstance(node, _TRY_VARIANTS) and node.args.get("safe"):
                raise no_spelling(
                    f"the TRY_ (or SAFE_) variant of {node.sql_name()}",
                    "Use TRY_CAST(x AS type) where a cast will do.",
                    dx.SQL_SAFE_FUNCTION,
                    node,
                )
        return expression

    def with_sql(self, expression: exp.With) -> str:
        """Convert CTEs to stash statements for ASQL output.

        WITH cte AS (SELECT ...) SELECT ... FROM cte
        →
        from ... stash as cte

        from cte

        `stash as` has nowhere to put RECURSIVE, a column list or
        [NOT] MATERIALIZED, so a WITH clause that uses one keeps SQL's shape,
        which ASQL also reads:

        with recursive cte(n) as (
        ...
        )

        Comments on the WITH clause are preserved at the start of output.
        """
        for arg, name in (("search", "SEARCH"), ("cycle", "CYCLE")):
            if expression.args.get(arg):
                raise no_spelling(
                    f"the {name} clause of a recursive CTE",
                    "Track the path in a column of the CTE.",
                )
        ctes = [cte for cte in expression.expressions if isinstance(cte, exp.CTE)]
        if expression.args.get("recursive") or any(
            cte.args["alias"].columns or cte.args.get("materialized") is not None
            for cte in ctes
        ):
            return self.maybe_comment(
                self._with_clause_sql(expression, ctes), expression, separated=True
            )

        cte_parts: list[str] = []

        for cte in ctes:
            cte_alias = cte.alias
            cte_query = cte.this

            # Generate the inner query
            inner_sql = self.sql(cte_query)

            # Format as: inner_query stash as cte_name
            cte_name = self.sql(cte.args["alias"], "this") if cte_alias else ""
            cte_parts.append(f"{inner_sql} stash as {cte_name}")

        result = "\n\n".join(cte_parts)

        # Preserve comments from the WITH clause (e.g., header comments before CTEs)
        return self.maybe_comment(result, expression, separated=True)

    def _with_clause_sql(self, expression: exp.With, ctes: list[exp.CTE]) -> str:
        """`with [recursive] name(columns) as [materialized] ( query ), ...`."""
        parts: list[str] = []
        for cte in ctes:
            alias = cte.args["alias"]
            name = self.sql(alias, "this")
            if alias.columns:
                name += f"({', '.join(self.sql(column) for column in alias.columns)})"
            materialized = cte.args.get("materialized")
            hint = (
                ""
                if materialized is None
                else "materialized "
                if materialized
                else "not materialized "
            )
            parts.append(f"{name} as {hint}(\n{self.sql(cte.this)}\n)")
        keyword = "with recursive" if expression.args.get("recursive") else "with"
        return f"{keyword} " + ",\n".join(parts)

    def from_sql(self, expression: exp.From) -> str:
        """Generate ASQL-style FROM clause (lowercase 'from')."""
        table_sql = self.sql(expression, "this")
        return f"from {table_sql}"

    def select_sql(self, expression: exp.Select) -> str:
        """Generate ASQL-style SELECT with FROM first.

        For SELECT * FROM table → from table
        For SELECT cols FROM table → from table select cols
        For SELECT DISTINCT cols → from table select distinct cols

        Outputs pipeline-style formatting with newlines between stages:
            from table
            where condition
            group by col1, col2
            select col1, col2, agg1

        Every clause of the query is printed, rewritten into something ASQL
        has (a named WINDOW is inlined, USING becomes ON, DISTINCT ON becomes
        `per ... first by`), or refused by name. None is left out.
        """
        for arg, value in expression.args.items():
            if value and arg not in _PRINTED_SELECT_ARGS:
                name = (
                    f"SELECT AS {expression.text('kind').upper()}"
                    if arg == "kind"
                    else _SELECT_CLAUSE_NAMES.get(arg, arg.upper())
                )
                raise no_spelling(name, "Keep this query in SQL.")

        joins = expression.args.get("joins") or []
        if expression.args.get("windows") or any(j.args.get("using") for j in joins):
            # Rewritten on a copy: `generate(copy=False)` prints the caller's tree.
            expression = expression.copy()
            eliminate_window_clause(expression)
            using_to_on(expression)
            joins = expression.args.get("joins") or []

        # Get components - note SQLGlot uses from_ (underscore) due to Python reserved word
        from_ = expression.args.get("from_")
        where = expression.args.get("where")
        group = expression.args.get("group")
        order = expression.args.get("order")
        limit = expression.args.get("limit")
        having = expression.args.get("having")
        with_ = expression.args.get("with_")
        distinct = expression.args.get("distinct")
        qualify = expression.args.get("qualify")

        # Build FROM clause first
        parts: list[str] = []

        # Handle CTEs first if present (separated by blank lines)
        if with_:
            cte_sql = self.with_sql(with_)
            parts.append(cte_sql)
            # Add blank line separator before main query
            parts.append("")

        # FROM clause - output "from table"
        if from_:
            table_sql = self.sql(from_.this)  # Get just the table expression
            parts.append(f"from {table_sql}")

        # Handle joins - each join on its own line
        for join in joins:
            parts.append(self.join_sql(join))

        # WHERE clause
        if where:
            where_cond = self.sql(where.this)
            parts.append(f"where {where_cond}")

        # DISTINCT ON keeps one row per key: a dedupe step, before or after
        # the projection depending on which columns it reads.
        dedupe = self._distinct_on_step(expression) if distinct else None
        if dedupe and dedupe[1]:
            parts.append(dedupe[0])

        # GROUP BY clause
        if group:
            group_keys = self._group_keys(expression, group)
            if group_keys:
                parts.append(f"group by {', '.join(group_keys)}")

        # HAVING clause (note: ASQL typically uses WHERE after GROUP BY)
        if having:
            having_cond = self.sql(having.this)
            parts.append(f"having {having_cond}")

        # SELECT columns (only if not SELECT *)
        select_expressions = expression.expressions
        is_select_star = (
            len(select_expressions) == 1
            and isinstance(select_expressions[0], exp.Star)
            # A star with EXCEPT / REPLACE / RENAME needs the select
            and not any(select_expressions[0].args.values())
        )

        distinct_keyword = ""
        if distinct and not distinct.args.get("on"):
            distinct_keyword = "distinct "

        # An `order by` written before the select reads the input columns,
        # and is printed where it was written: after the select its keys
        # would read the select's aliases (`order by created_at select amount
        # as created_at`), which is another query.
        if order and order.meta.get(ORDER_BEFORE_PROJECTION):
            parts.append(self._order_step(expression, order))
            order = None

        if not is_select_star and select_expressions:
            # Format columns - if many columns, put each on its own line
            col_strs = [self.sql(e) for e in select_expressions]
            if len(col_strs) > 3:
                # Multi-line format with indented columns
                cols = ",\n    ".join(col_strs)
                parts.append(f"select {distinct_keyword}{cols}")
            else:
                cols = ", ".join(col_strs)
                parts.append(f"select {distinct_keyword}{cols}")
        elif distinct_keyword and is_select_star:
            # SELECT DISTINCT * → select distinct *
            parts.append(f"select {distinct_keyword}*")

        # QUALIFY filters on window functions, after the projection's aliases exist
        if qualify:
            parts.append(f"qualify {self.sql(qualify.this)}")
        if dedupe and not dedupe[1]:
            parts.append(dedupe[0])

        # ORDER BY clause
        if order:
            parts.append(self._order_step(expression, order))

        # LIMIT clause (FETCH FIRST n ROWS ONLY is the same thing)
        if limit:
            parts.append(f"limit {self._limit_count(limit)}")

        # OFFSET clause
        offset = expression.args.get("offset")
        if offset:
            offset_val = self.sql(offset.expression)
            parts.append(f"offset {offset_val}")

        return "\n".join(parts)

    def _order_step(self, select: exp.Select, order: exp.Order) -> str:
        if order.args.get("siblings"):
            raise no_spelling("ORDER SIBLINGS BY", "Keep this query in SQL.")
        keys = ", ".join(self.sql(e) for e in self._order_keys(select, order))
        return f"order by {keys}"

    def _group_keys(self, select: exp.Select, group: exp.Group) -> list[str]:
        """The keys of a GROUP BY; `GROUP BY ALL` is spelled out."""
        if group.args.get("totals"):
            raise no_spelling(
                "GROUP BY ... WITH TOTALS",
                _ONE_QUERY_PER_LEVEL,
                dx.SQL_GROUPING_SETS,
                group,
            )
        for arg, (node_type, name) in _GROUPING_SETS.items():
            if group.args.get(arg) or any(
                isinstance(key, node_type) for key in group.expressions
            ):
                raise no_spelling(
                    name, _ONE_QUERY_PER_LEVEL, dx.SQL_GROUPING_SETS, group
                )
        if not group.args.get("all"):
            return [self.sql(key) for key in group.expressions]

        # GROUP BY ALL: every projection that is not an aggregate is a key.
        keys: list[str] = []
        for projection in select.expressions:
            value = projection.unalias()
            if value.is_star or value.find(exp.Window):
                raise no_spelling(
                    "GROUP BY ALL over `*` or a window function",
                    "List the grouping columns.",
                    dx.SQL_ALL_SHORTHAND,
                    value,
                )
            if not value.find(exp.AggFunc):
                keys.append(self.sql(value))
        return keys

    def _order_keys(self, select: exp.Select, order: exp.Order) -> list[exp.Expr]:
        """The keys of an ORDER BY; DuckDB's `ORDER BY ALL` is spelled out."""
        keys: list[exp.Expr] = []
        for key in order.expressions:
            if not (isinstance(key.this, exp.Var) and key.name.upper() == "ALL"):
                keys.append(key)
                continue
            # ORDER BY ALL: every output column, left to right.
            for projection in select.expressions:
                name = projection.output_name
                if projection.is_star or not name:
                    raise no_spelling(
                        "ORDER BY ALL over `*` or an unnamed column",
                        "List the columns to order by.",
                        dx.SQL_ALL_SHORTHAND,
                        projection,
                    )
                column = exp.column(name, quoted=projection.find(exp.Identifier).quoted)
                each = key.copy()
                each.set("this", column)
                keys.append(each)
        return keys

    def _limit_count(self, limit: exp.Expr) -> str:
        options = limit.args.get("limit_options")
        if options and options.args.get("percent"):
            raise no_spelling(
                "LIMIT ... PERCENT",
                "Use `sample` or a row count.",
                dx.SQL_LIMIT_VARIANT,
                limit,
            )
        if options and options.args.get("with_ties"):
            raise no_spelling(
                "FETCH ... WITH TIES",
                "Use `rank by` and filter on the rank.",
                dx.SQL_LIMIT_VARIANT,
                limit,
            )
        if isinstance(limit, exp.Fetch):
            return self.sql(limit, "count") or "1"  # FETCH FIRST ROW ONLY
        if limit.args.get("expressions"):
            raise no_spelling(
                "LIMIT ... BY",
                "Use `per ... number by` and filter.",
                dx.SQL_LIMIT_VARIANT,
                limit,
            )
        return self.sql(limit, "expression")

    def _distinct_on_step(self, select: exp.Select) -> tuple[str, bool] | None:
        """`SELECT DISTINCT ON (keys) ... ORDER BY keys, tie_breaks` as a step.

        Returns the step and whether it goes before the projection. The row
        kept per key is the first by the ORDER BY keys that follow the DISTINCT
        ON keys: `per keys first by tie_break`, or the ROW_NUMBER filter that
        is short for when `per` cannot hold the keys.
        """
        on = select.args["distinct"].args.get("on")
        if on is None:
            return None
        keys: list[exp.Expr] = (
            list(on.expressions) if isinstance(on, exp.Tuple) else [on]
        )
        order = select.args.get("order")
        tie_breaks: list[exp.Expr] = list(order.expressions) if order else []
        while tie_breaks and tie_breaks[0].this in keys:
            tie_breaks.pop(0)
        if any(node.is_int for node in (*keys, *(o.this for o in tie_breaks))):
            raise no_spelling(
                "DISTINCT ON with a column position",
                "Name the columns instead.",
                dx.SQL_DISTINCT_ON,
                select,
            )
        if select.args.get("qualify"):
            raise no_spelling(
                "DISTINCT ON together with QUALIFY",
                "Write the dedupe as a ROW_NUMBER() filter in a later step.",
                dx.SQL_DISTINCT_ON,
                select,
            )

        # Which rows does it read? Source columns → dedupe, then project.
        # Columns of the projection only → project, then dedupe.
        outputs = {p.alias_or_name.lower(): p for p in select.expressions}
        computed = {
            name for name, p in outputs.items() if not isinstance(p, exp.Column)
        }
        read = [
            column
            for node in (*keys, *tie_breaks)
            for column in node.find_all(exp.Column)
        ]
        plain = not (
            select.args.get("group")
            or select.args.get("having")
            or any(p.find(exp.Window, exp.AggFunc) for p in select.expressions)
        )
        if plain and not any(
            not column.table and column.name.lower() in computed for column in read
        ):
            before_select = True
        elif not select.is_star and all(
            not column.table and column.name.lower() in outputs for column in read
        ):
            before_select = False
        else:
            raise no_spelling(
                "this DISTINCT ON",
                "Its keys and ORDER BY mix source columns with computed ones; "
                "select the columns it needs in a subquery first.",
                dx.SQL_DISTINCT_ON,
                select,
            )

        # An arbitrary row per key when nothing orders the rows within one.
        ordering = tie_breaks or keys
        if (
            len(ordering) == 1
            and all(isinstance(key, exp.Column) for key in keys)
            and not (
                isinstance(ordering[0], exp.Ordered) and _null_ordering(ordering[0])
            )
        ):
            step = (
                f"per {', '.join(self.sql(key) for key in keys)} "
                f"first by {self.sql(ordering[0])}"
            )
        else:
            step = (
                "qualify ROW_NUMBER() OVER ("
                f"PARTITION BY {', '.join(self.sql(key) for key in keys)} "
                f"ORDER BY {', '.join(self.sql(o) for o in ordering)}) = 1"
            )
        return step, before_select

    def join_sql(self, expression: exp.Join, join_op: str | None = None) -> str:
        """Generate ASQL join syntax with symbols.

        Converts SQL joins to ASQL notation:
        - INNER JOIN → &
        - LEFT [OUTER] JOIN → &?
        - RIGHT [OUTER] JOIN → ?&
        - FULL [OUTER] JOIN → ?&?
        - CROSS JOIN, and `FROM a, b` → cross join
        - NATURAL, SEMI, ANTI, ASOF → an error: ASQL has no such join
        """
        method = expression.text("method").upper()
        if method:
            raise no_spelling(f"{method} JOIN", _WRITE_ON, dx.SQL_JOIN_KIND, expression)
        if expression.args.get("using"):
            # `select_sql` rewrites USING; a join printed on its own cannot be.
            raise no_spelling(
                "JOIN ... USING outside a SELECT",
                _WRITE_ON,
                dx.SQL_JOIN_USING,
                expression,
            )
        for arg, value in expression.args.items():
            if value and arg not in _PRINTED_JOIN_ARGS:
                raise no_spelling(
                    f"a join's {arg.strip('_').upper().replace('_', ' ')}",
                    "Keep this query in SQL.",
                )

        kind = (expression.args.get("kind") or "").upper()
        side = (expression.args.get("side") or "").upper()
        on = expression.args.get("on")

        # Build the key for lookup: "LEFT OUTER", "RIGHT", "INNER", etc.
        if side and kind:
            lookup_key = f"{side} {kind}"
        elif side:
            lookup_key = side
        elif kind:
            lookup_key = kind
        elif on is None:
            # `FROM a, b`: every pair of rows. `& b` would ask ASQL to find
            # a relationship to join on.
            lookup_key = "CROSS"
        else:
            lookup_key = "INNER"  # Default to INNER JOIN

        join_word = self.JOIN_SYMBOLS.get(lookup_key)
        if join_word is None:
            raise no_spelling(
                f"{lookup_key} JOIN",
                "Filter with `in (...)` or `exists (...)` on a subquery instead.",
                dx.SQL_JOIN_KIND,
                expression,
            )

        table_sql = self.sql(expression.this)
        on_sql = f" on {self.sql(on)}" if on is not None else ""

        return f"{join_word} {table_sql}{on_sql}"


def _spelling(fn: t.Callable[[t.Any, t.Any], str | None]) -> t.Callable[..., str]:
    """A registered spelling as a sqlglot TRANSFORMS entry: the node printed
    by `fn`, or the default way when `fn` declines."""

    def transform(generator: Generator, expression: exp.Expr) -> str:
        written = fn(expression, generator)
        if written is not None:
            return written
        default = getattr(generator, f"{expression.key}_sql", None)
        if default is not None:
            return t.cast(str, default(expression))
        return generator.function_fallback_sql(t.cast(exp.Func, expression))

    return transform


def bind(cls: type[ASQLGenerator], registry: Registry) -> None:
    """Install `registry`'s spellings on `cls`."""
    cls.TRANSFORMS = {
        **Generator.TRANSFORMS,
        **{node: _spelling(fn) for node, fn in registry.spellings().items()},
    }
