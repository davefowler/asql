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
from asql.core.diagnostics import DiagnosticDef
from asql.core.macros import nested_too_deeply
from asql.core.steps import (
    NAME_SLOT,
    SOURCE_SLOTS,
    Stage,
    StepNotWritten,
    lines,
    stage_continued,
)
from asql.dialect import diagnostics as dx, language, reads_back
from asql.dialect.staging import (
    AUTO_CTE_RE,
    HIDES_HELPERS_OF,
    PipelineStage,
    find_stage,
    stage_order,
)
from asql.errors import ASQLCompilationError
from asql.functions import (
    ALIAS_FUNC_META,
    DATE_DIFF_UNITS,
    DATE_TRUNC_FUNCS,
    unit_function_arg,
)

if t.TYPE_CHECKING:
    from asql.core import Registry
    from asql.core.hooks import StepDef

# ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
# `MONTH(x)`. Value: (documented `<unit> of <period>` spelling, EXTRACT part).
EXTRACTION_SPELLINGS: dict[type[exp.Expr], tuple[str | None, str]] = {
    exp.Month: ("month of year", "MONTH"),
    exp.Quarter: ("quarter of year", "QUARTER"),
    exp.Day: ("day of month", "DAY"),
    exp.DayOfMonth: ("day of month", "DAY"),
    # `WEEK(d)` read from SQL is that database's week number, as its
    # EXTRACT(WEEK) is; WeekOfYear is the ISO week, which ASQL spells.
    exp.Week: (None, "WEEK"),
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
    if isinstance(expression, exp.WeekOfYear):
        return f"week_of_year({generator.sql(arg)})"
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


def null_ordering(expression: exp.Ordered) -> str:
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

    # Integer division is `a div b`. Without it sqlglot writes a division and
    # a cast, `(a / b)::BIGINT`, which rounds where `//` truncates.
    INT_DIV_OPERATOR = "div"

    # The steps, and how each is written; `bind` sets it.
    REGISTRY: t.ClassVar[Registry]

    # What this generator wrote by a spelling (see `asql.dialect.reads_back`).
    _spelled: reads_back.Spelled | None = None
    # Whether a statement it wrote is read again before it is returned.
    READS_BACK = True

    # Set while a statement whose carried orders are written out is printed.
    _written_out = False
    _copy_of: t.Mapping[int, int] = {}

    def generate(self, expression: exp.Expr, copy: bool = True) -> str:
        """`expression` as ASQL. A statement written with a step's spelling
        is read again and compared with `expression` before it is returned
        (`asql.dialect.reads_back`)."""
        try:
            if (
                not self.READS_BACK
                or self._spelled is not None
                or not isinstance(expression, exp.Query)
            ):
                # A part of a statement: the statement is what is checked.
                return super().generate(expression, copy=copy)
            if copy:
                expression = expression.copy()
            self._spelled = reads_back.Spelled()
            try:
                return reads_back.checked(
                    expression,
                    lambda: Generator.generate(self, expression, copy=False),
                    str,
                    self._spelled,
                    self.dialect,
                    self.REGISTRY,
                )
            finally:
                self._spelled = None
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
        nulls = null_ordering(expression)

        if expression.args.get("desc"):
            # A position is written `2 desc`, as SQL has it.
            position = (
                isinstance(expression.this, exp.Literal) and expression.this.is_int
            )
            if descending_style == "prefix" and not position:
                # `--y` would start a comment
                return f"-({col}){nulls}" if col.startswith("-") else f"-{col}{nulls}"
            # A leading `-` is read as descending with either setting.
            col = f"({col})" if col.startswith("-") else col
            return f"{col} DESC{nulls}"
        # An ascending `-y` would read as `y`, descending.
        return f"({col}){nulls}" if col.startswith("-") else f"{col}{nulls}"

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
        [NOT] MATERIALIZED, and after a set operation it names the last
        branch: a WITH clause that has one keeps SQL's shape,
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
        if _kept_in_sql_shape(expression):
            return self.maybe_comment(
                self._with_clause_sql(expression, ctes), expression, separated=True
            )

        # The stage's name is a step too: `stash as name`.
        named = self.REGISTRY.steps_at(NAME_SLOT)[-1]
        assert named.print is not None
        written: list[str] = []
        index = 0
        while index < len(ctes):
            cte = stashed = ctes[index]
            index += 1
            if index < len(ctes) and self._names_the_rows_of(ctes[index], cte):
                # `stash as s` of rows sorted by a key they do not have: the
                # pipeline goes on from the compiler's stage, `s` is its rows.
                # Printed as the user wrote it, `... stash as s` and the steps
                # after it, which read back the same (see `stash`).
                stashed = ctes[index]
                index += 1
            inner_sql = self.sql(cte.this)
            reader = ctes[index].this if index < len(ctes) else expression.parent
            if stashed is cte and self.continued(reader) is cte:
                # The next stage is more steps of this pipeline: the step
                # that wrote it closes this one itself.
                written.append(f"{inner_sql}\n")
            elif self.read_in_order(reader) is cte:
                # More steps of this pipeline, after its `stash as`.
                written.append(f"{inner_sql} {self.step_print(named, None, stashed)}\n")
            else:
                written.append(
                    f"{inner_sql} {self.step_print(named, None, stashed)}\n\n"
                )
        result = "".join(written).rstrip("\n")

        # Preserve comments from the WITH clause (e.g., header comments before CTEs)
        return self.maybe_comment(result, expression, separated=True)

    @staticmethod
    def _names_the_rows_of(cte: exp.CTE, previous: exp.CTE) -> bool:
        """`cte` is what `stash as s` names when the rows were sorted by a
        key they do not have (`staging.HIDES_HELPERS_OF`): the rows of the
        stage `previous`, which the pipeline goes on reading."""
        return (
            isinstance(cte.this, exp.Select)
            and cte.this.meta.get(HIDES_HELPERS_OF) == previous.alias
        )

    @classmethod
    def _stage_continued(cls, ctes: list[exp.CTE]) -> exp.CTE | None:
        """The CTE a SELECT after `ctes` goes on from: the last, or the one
        before it when the last names its rows (`_names_the_rows_of`)."""
        if len(ctes) > 1 and cls._names_the_rows_of(ctes[-1], ctes[-2]):
            return ctes[-2]
        return ctes[-1] if ctes else None

    @staticmethod
    def _goes_on_from(
        select: exp.Expr, cte: exp.CTE | None, named: str | None = None
    ) -> bool:
        """Whether `select` is printed as the steps after `cte`, in one
        pipeline with it: `select` reads the rows of the stage `cte` (one
        the compiler closed, or a `stash as` of the user's) in their order
        (`staging.ORDER_OF_STAGE`). Printed as `stash as name` and the
        steps after it, the order is recorded again when the text is read;
        `from name` would start a pipeline over a table, whose rows have
        no order. `named`: the `stash as` that names `cte`'s rows, which
        `select` reads `cte` as (`FROM __tmp1 AS s`)."""
        if not isinstance(select, exp.Select) or not isinstance(cte, exp.CTE):
            return False
        from_ = select.args.get("from_")
        name = stage_order(select)
        return (
            name is not None
            and cte.alias == name
            and not cte.args["alias"].columns
            and cte.args.get("materialized") is None
            and from_ is not None
            and isinstance(from_.this, exp.Table)
            and from_.this.name == name
            and (not from_.this.alias or from_.this.alias == named)
            and not from_.this.db
        )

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

    def continued(self, select: exp.Expr | None) -> exp.CTE | None:
        return continued_stage(select, self.REGISTRY)

    def read_in_order(self, select: exp.Expr | None) -> exp.CTE | None:
        """The stage `select` is written as the steps after, behind its
        `stash as`: the one it reads in the order of its rows
        (`_goes_on_from`). None in a WITH that keeps SQL's shape."""
        if not isinstance(select, exp.Select):
            return None
        parent = select.parent
        if isinstance(parent, exp.CTE):
            with_ = parent.parent
            ctes = list(with_.expressions) if isinstance(with_, exp.With) else []
            before = ctes[: ctes.index(parent)] if parent in ctes else []
        else:
            with_ = select.args.get("with_")
            before = list(with_.expressions) if with_ is not None else []
        if not before or not isinstance(with_, exp.With) or _kept_in_sql_shape(with_):
            return None
        last = self._stage_continued(before)
        named = before[-1].alias if last is not before[-1] else None
        return last if self._goes_on_from(select, last, named) else None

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

        # The CTE this SELECT is the body of names the stage.
        stage_id = self._copy_of.get(id(expression), id(expression))
        cte = expression.parent
        stage_name: str | None = cte.alias if isinstance(cte, exp.CTE) else None
        with_ = expression.args.get("with_")
        if not self._written_out and (
            (with_ is not None and _kept_in_sql_shape(with_))
            or reads_a_subquery_in_order(expression)
        ):
            # No pipeline goes on from a stage there (nor from a subquery a
            # plugin's step read), so the order a SELECT reads one in is
            # written out, as the compiler writes it.
            written, copies = language.installed().written_out(
                expression, self._get_setting("schema")
            )
            if written is not expression:
                self._written_out = True
                # What was noted of a SELECT of the tree (`Spelled`, by id)
                # is asked of its copy under the id it was noted by.
                self._copy_of = {id(copy): of for of, copy in copies.items()}
                try:
                    return self.select_sql(t.cast(exp.Select, written))
                finally:
                    self._written_out = False
                    self._copy_of = {}

        # Whether this SELECT is more steps of the stage before it (asked of
        # the tree as given: a copy has no stage before it).
        continues = self.continued(expression) is not None
        goes_on = continues or self.read_in_order(expression) is not None
        joins = expression.args.get("joins") or []
        if expression.args.get("windows") or any(j.args.get("using") for j in joins):
            # Rewritten on a copy: `generate(copy=False)` prints the caller's tree.
            expression = expression.copy()
            eliminate_window_clause(expression)
            using_to_on(expression)

        parts: list[str] = []

        # CTEs first, each a pipeline that ends in `stash as`, a blank line
        # between them and the query.
        # ... unless this SELECT is more steps of the last one.
        if with_ := expression.args.get("with_"):
            parts.append(self.with_sql(with_))
            if not goes_on:
                parts.append("")

        # The steps are written before the source: one found on the source
        # (a pivot over a subquery) says what the source is.
        stage = PipelineStage(expression, self.REGISTRY, name=stage_name)
        stage.continues = continues
        stage.id = stage_id
        if self._spelled is not None:
            stage.skip = self._spelled.skip(stage_id)
            stage.as_built = self._spelled.as_built
        steps = [
            line
            for slot, node in stage.pieces()
            if not stage.is_taken(node)
            for line in self.step_lines(stage, slot, node)
        ]
        if stage.source is not None and not goes_on:
            parts.append(f"from {self.sql(stage.source_left())}")
        parts.extend(steps)
        return "\n".join(parts)

    def step_lines(self, stage: Stage, slot: str, node: exp.Expr) -> list[str]:
        """The step that `node`, in `slot` of `stage`, is, as lines of ASQL.

        The registry says which step (`asql.core.steps`) and the step's
        `print` hook how it is written. A step with no hook is written as
        the text it was parsed from, or refused.
        """
        origin = stage.unwritten(slot, node)
        if origin is not None:
            try:
                replayed = stage.replay(origin, self)
            except StepNotWritten as error:
                raise step_not_written(error, node) from None
            self.spelled(stage, self.REGISTRY.steps.get(origin.keyword), origin.keyword)
            return [replayed]
        stage.take_node(node)
        for step in stage.steps_for(slot, node):
            if step.print is None:
                continue
            written = self.step_print(step, stage, node)
            if written is not None:
                self.spelled(stage, step, step.keyword)
                return printed_lines(step, written, node)
        if slot in SOURCE_SLOTS:
            stage.release(node)  # printed with the source, as SQL
            return []
        raise no_spelling(f"this {node.key.upper()}", "Keep this query in SQL.")

    def step_print(self, step: StepDef, stage: Stage | None, node: exp.Expr) -> t.Any:
        """`step`'s `print` hook, called as a hook is (`asql.core.checked`)."""
        assert step.print is not None
        hook = self.REGISTRY.hook(step).of("`print` hook")
        return hook.call(step.print, stage, node, self)

    def spelled(self, stage: Stage, step: StepDef | None, keyword: str) -> None:
        """Note that `step` was written by its spelling in `stage`."""
        if self._spelled is not None:
            self._spelled.note(stage.id, step, keyword)

    def join_sql(self, expression: exp.Join, join_op: str | None = None) -> str:
        """A join on its own, as its step writes it (`& t on ...`)."""
        stage = PipelineStage(exp.Select(), self.REGISTRY)
        return "\n".join(self.step_lines(stage, "joins", expression))


def continued_stage(select: exp.Expr | None, registry: Registry) -> exp.CTE | None:
    """The stage `select` is written as more steps of: one that the step
    which wrote `select` closed itself (`p.close_stage`), under a name the
    parser gave it. See `asql.core.steps.stage_continued`."""
    if not isinstance(select, exp.Select):
        return None
    cte = stage_continued(PipelineStage(select, registry))
    if cte is None or not AUTO_CTE_RE.fullmatch(cte.alias):
        return None
    return cte


def printed_lines(
    step: StepDef, written: str | t.Sequence[str], node: exp.Expr
) -> list[str]:
    """A `print` hook's result as lines. An empty text is no step: None is
    how a hook leaves a node to another step, and an empty list how it says
    the node needs no text (a GROUP BY ALL with no keys)."""
    found = lines(written)
    if any(not line.strip() for line in found):
        raise ASQLCompilationError.from_code(
            dx.STEP_PRINT_HOOK,
            node=node,
            step=step.keyword.lower(),
            why="it returned no text (it returns None to leave a node to another step)",
        )
    return lines(written)


def step_not_written(error: StepNotWritten, node: exp.Expr) -> ASQLCompilationError:
    """The coded error for a step no writer can write back."""
    return ASQLCompilationError.from_code(
        dx.STEP_NOT_WRITTEN,
        node=node,
        step=error.origin.keyword.lower(),
        why=error.why,
    )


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
    """Install `registry`'s spellings on `cls`, and the registry itself:
    its steps say how each is written."""
    cls.REGISTRY = registry
    cls.TRANSFORMS = {
        **Generator.TRANSFORMS,
        **{node: _spelling(fn) for node, fn in registry.spellings().items()},
    }


def reads_a_subquery_in_order(select: exp.Select) -> bool:
    """Whether `select` reads, in its order, the rows of a subquery of its
    FROM (a plugin's step that wrapped the query it was given)."""
    name = stage_order(select)
    stage = find_stage(select, name) if name else None
    return stage is not None and not isinstance(stage.parent, exp.CTE)


def _kept_in_sql_shape(with_: exp.With) -> bool:
    """A WITH clause ASQL prints in SQL's shape (see `with_sql`)."""
    return bool(with_.args.get("recursive")) or any(
        cte.args["alias"].columns
        or cte.args.get("materialized") is not None
        # `stash as` after a set operation would name its last branch only
        or isinstance(cte.this, exp.SetOperation)
        for cte in with_.expressions
    )
