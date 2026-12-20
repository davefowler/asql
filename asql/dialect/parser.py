"""The ASQL parser: the FROM-first pipeline, on top of sqlglot's SQL parser.

What this class keeps for itself is the pipeline skeleton:

- starting a query at `from`, telling where one step ends and the next
  begins, and reading each step into a pipeline (`asql/core/pipeline.py`),
  which `asql/dialect/lowering.py` makes the SELECT;
- the payload readers a step's `parse` uses to take its part of the token stream
  (`parse_step_expression`, `parse_within`);
- set operations between pipelines;
- `def` and `SET` statements;
- the dispatchers that consult the registry at each precedence level.

Everything with a name comes from the registry (`asql/stdlib/`): functions,
steps (the SQL clauses included: `asql/stdlib/pipeline.py`, `grouping.py`,
`joins.py`), word operators. Token-shaped expression syntax is layered onto this
class from `asql/stdlib/syntax.py`. `bind`, at the bottom, is where the
registry is read.
"""

# mypy: disable-error-code="no-untyped-call"
# This file subclasses sqlglot.Parser and calls its private _match* methods
# throughout.  sqlglot ships py.typed but those internal methods carry no return
# annotations, so every inherited call would fire no-untyped-call.

from __future__ import annotations

import contextlib
import functools
import re
import typing as t

from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError
from sqlglot.parser import Parser
from sqlglot.tokens import Token, TokenType

from asql.core import REMOVE, Context, Registry, macros
from asql.core.checked import PASSES_THROUGH, Hook
from asql.core.diagnostics import (
    DEFINITION_RECURSION,
    SPAN_META,
    DiagnosticDef,
    ignored_codes,
    span_at,
)
from asql.core.hooks import (
    ARGUMENTS_CHECKED_META,
    OperatorDef,
    StepDef,
    arguments_checked,
    is_aggregate,
    takes_dialect,
)
from asql.core.passes import run_passes
from asql.core.pipeline import PIPELINE_META, Call, Pipeline, Step
from asql.core.provenance import (
    DEFINITIONS_META,
    SETTINGS_META,
    WRITTEN_META,
    Written,
    origin_of,
    remember,
    remember_call,
)
from asql.core.settings import SettingError
from asql.core.targets import building
from asql.dialect import diagnostics as dx, staging, step_words
from asql.dialect.lowering import Lowering
from asql.dialect.staging import (
    folded,
    select_all,
    unwrap_spine,
)
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError
from asql.expressions import Definition
from asql.functions import ALIAS_FUNC_META

_T = t.TypeVar("_T")
_E = t.TypeVar("_E", bound=exp.Expr)

# The tables a `def` adds to, shadowed per parser instance.
_DEFINITION_TABLES = ("FUNCTIONS", "STEPS", "WORD_STEPS", "RESERVED_STEP_WORDS")
# How many settings' worth of a plugin set's `def` blocks are kept parsed.
_DEFINITION_CACHE_SIZE = 8


def _setting_path(target: exp.Expr) -> tuple[str, str | None] | None:
    """What a `SET` names: the setting, lowercased, and the entry of it for
    `name.entry` (as written when quoted, else lowercased). None for
    anything else (`a.b.c`, `a[1]`): no setting is named that way."""
    parts: list[exp.Expr] = (
        list(target.parts) if isinstance(target, exp.Column) else [target]
    )
    if len(parts) > 2 or not all(
        isinstance(part, exp.Identifier)
        or (isinstance(part, exp.Literal) and part.is_string)
        for part in parts
    ):
        return None
    names = [
        part.name
        if isinstance(part, exp.Literal) or part.args.get("quoted")
        else part.name.lower()
        for part in parts
    ]
    return names[0].lower(), names[1] if len(names) == 2 else None


class ASQLParser(Parser):
    """ASQL Parser that reads settings from dialect.settings.

    Settings are passed via the ASQL dialect constructor:
        asql = ASQL(extend_dialect="postgres", auto_spine=False)
        sqlglot.transpile(query, read=asql, write="postgres")

    Or via inline SET statements in the query:
        SET extend_dialect = 'postgres';
        SET auto_spine = false;
        from orders group by month(date)

    What steps and syntax layers (asql/stdlib, plugins) call besides
    sqlglot's own methods has no underscore: `raise_coded`, `coded_error`,
    `expect`, `expect_word`, `unexpected`, `setting`, `sources`,
    `stage_name`, `pivots_as_steps`,
    `aggregate_block` / `in_aggregate_block`, `step_end`, `parse_within`,
    `parse_step_expression`, `parse_step_projections`, `word_starts_step`,
    `starts_join_step`, `parenthesis_ends_step`,
    `apply_star_column_override`, `advance_past_count_star`. The table in
    docs/learn-more/plugins.md describes them.
    """

    # The plugin set this parser reads its tables from. A parser built for a
    # user's plugins is a subclass with another registry.
    REGISTRY: t.ClassVar[Registry]

    @staticmethod
    def _place_multiline_tokens(
        statements: t.Sequence[exp.Expr | None], sql: str
    ) -> None:
        """Record where a token that spans lines starts: sqlglot keeps the
        line and column it ends on, and the start cannot be worked out from
        those without the text."""
        for statement in statements:
            for node in statement.walk() if statement is not None else ():
                start, end = node.meta.get("start"), node.meta.get("end")
                if start is not None and end is not None and "\n" in sql[start:end]:
                    span = span_at(sql, start)
                    node.meta[SPAN_META] = (span.line, span.column)

    def coded_error(
        self,
        definition: DiagnosticDef,
        token: Token | None = None,
        error: type[ASQLError] = ASQLSyntaxError,
        **fields: t.Any,
    ) -> ASQLError:
        """The error `definition` at `token` (default: the token the parser
        stands on, or the last one at the end of the text)."""
        token = token or self._curr or self._prev or Token.string("")
        return error.at_token(
            definition, token, self.sql, self.error_message_context, **fields
        )

    def raise_coded(
        self,
        definition: DiagnosticDef,
        token: Token | None = None,
        error: type[ASQLError] = ASQLSyntaxError,
        **fields: t.Any,
    ) -> t.NoReturn:
        """Stop parsing with a coded error: `raise_error` with a code.

            p.raise_coded(MISSING_NUMBER, after="limit")

        The error is an `ASQLSyntaxError`, which is a sqlglot `ParseError`,
        so a speculative parse (`_try_parse`) backtracks over it as over any
        other. Unlike `raise_error` it always raises, whatever the parser's
        `error_level`: no ASQL parse continues past an error. Pass
        `error=ASQLCompilationError` where the text reads fine and its
        meaning is refused; that one is not a `ParseError` and is never
        backtracked over.
        """
        raise self.coded_error(definition, token, error, **fields)

    def validate_expression(
        self, expression: _E, args: list[t.Any] | None = None
    ) -> _E:
        """sqlglot checks a built function node against the arguments of the
        call: more arguments than the node has slots is an error. That holds
        for `Sum.from_arg_list`; a registered function with parameters of its
        own (`revenue(amount, status)` → `SUM(...)`) has checked the call
        against those, and its node is validated for what it requires only."""
        if expression.meta.pop(ARGUMENTS_CHECKED_META, False):
            args = None
        return super().validate_expression(expression, args)

    def unexpected(self, expected: str) -> t.NoReturn:
        """The current token does not belong: `expected` says what would."""
        found = repr(self._curr.text) if self._curr else "end of the query"
        self.raise_coded(dx.UNEXPECTED_TOKEN, found=found, expected=expected)

    def expect(
        self, parsed: _T | None, what: str, after: str, missing: str = "expression"
    ) -> _T:
        """`parsed`, or an error where the parser stands that says what is
        missing: ERR-MISSING-EXPRESSION, or ERR-MISSING-NAME /
        ERR-MISSING-NUMBER for `missing="name"` / `"number"`.

            n = p.expect(p._parse_number(), "a number", after="top")

        sqlglot's parse methods return None for a part that is not there;
        a step that goes on with the None fails somewhere else, with a
        message about the SQL and not the query (`SQL cannot be None`).
        """
        if parsed is None:
            if missing == "number":
                self.raise_coded(dx.MISSING_NUMBER, after=after)
            code = dx.MISSING_NAME if missing == "name" else dx.MISSING_EXPRESSION
            self.raise_coded(code, what=what, after=after)
        return parsed

    def expect_word(self, *words: str, after: str) -> None:
        """Consume `words`, or an error where the parser stands:
        ERR-MISSING-KEYWORD, or the one of a parenthesis that is missing.

        p.expect_word("by", after="top 5")
        """
        if self._match_text_seq(*(word.upper() for word in words)):
            return
        if words == ("(",):
            self.raise_coded(dx.MISSING_OPEN_PAREN, after=after)
        if words == (")",):
            self.raise_coded(dx.UNCLOSED, closer=")", opened=f"`{after}`")
        self.raise_coded(
            dx.MISSING_KEYWORD,
            keyword=" ".join(word.lower() for word in words),
            after=f"`{after}`",
        )

    def trailing_comma(self) -> t.NoReturn:
        """The list just read ended in a comma: point at the comma."""
        staging.trailing_comma(self)

    def stage_name(self, taken: t.Collection[str]) -> str:
        """The next `__tmpN` for a stage a pipeline closes: one count for
        the whole parse, and never a name in `taken`."""
        self._pipe_cte_counter += 1
        while f"__tmp{self._pipe_cte_counter}" in taken:
            self._pipe_cte_counter += 1
        return f"__tmp{self._pipe_cte_counter}"

    @contextlib.contextmanager
    def pivots_as_steps(self) -> t.Iterator[None]:
        """While a table is parsed inside this, a `pivot` or `unpivot` after
        it is not read as part of the table: it is left to start a step."""
        before, self._pivots_are_steps = self._pivots_are_steps, True
        try:
            yield
        finally:
            self._pivots_are_steps = before

    _pivots_are_steps = False

    @contextlib.contextmanager
    def _nested_query(self) -> t.Iterator[None]:
        """A query inside another starts with none of what the parser holds
        about the place the outer one was at: `join (from b pivot ...) as b`
        is inside `pivots_as_steps`, and the pivot is the inner query's."""
        before = (self._pivots_are_steps, self._one_pivot)
        self._pivots_are_steps = self._one_pivot = False
        try:
            yield
        finally:
            self._pivots_are_steps, self._one_pivot = before

    # While the FROM of a pipeline is parsed: `from t unpivot ... pivot ...`
    # is the table with its first pivot, and the second is the next step,
    # over the rows of the first (SQL reads both with the table).
    _one_pivot = False
    _semicolons: list[int] = []  # noqa: RUF012 (replaced, never mutated)
    _pipeline: Pipeline | None = None

    def _parse_pivots(self) -> list[exp.Pivot] | None:
        if self._pivots_are_steps:
            return None
        if self._one_pivot:
            pivot = self._parse_pivot()
            return [pivot] if pivot else None
        return super()._parse_pivots()

    @contextlib.contextmanager
    def aggregate_block(self) -> t.Iterator[None]:
        """While the items of `group by k ( ... )` are parsed:
        `in_aggregate_block` is true, and there `first(x order by k)` is an
        aggregate and no step starts."""
        self.in_aggregate_block = True
        try:
            yield
        finally:
            self.in_aggregate_block = False

    def setting(self, name: str, default: t.Any = None) -> t.Any:
        """A setting as it stands where the parser is: the keyword argument,
        or an inline `SET` before this statement; else `default`."""
        if (
            hasattr(self, "dialect")
            and self.dialect
            and hasattr(self.dialect, "settings")
        ):
            return self.dialect.settings.get(name, default)
        return default

    def _set_setting(self, name: str, value: t.Any) -> None:
        """Set a setting in dialect.settings (mutates dialect)."""
        if (
            hasattr(self, "dialect")
            and self.dialect
            and hasattr(self.dialect, "settings")
        ):
            self.dialect.settings[name] = value

    # A parse error is looked at for a misspelt step word (`step_words`),
    # which reads the query again with the step written: not that time.
    offers_steps = True
    # Where the last word of each step read as a step ends, when it is asked
    # for (`step_words` asks, of the second reading).
    steps_read: list[int] | None = None

    def parse(self, raw_tokens: list[Token], sql: str) -> list[exp.Expr | None]:
        """Parse tokens and apply ASQL transforms.

        This overrides the base parse() to:
        1. Run the parse-stage passes on each statement
        2. Drop SET and `def` statements from the result (ASQL config, not SQL)
        """
        self._shared_definitions = self._load_shared_definitions()
        # A `SET` of the query changes the dialect's settings as it is read.
        self.settings_at_start = {
            key: dict(value) if isinstance(value, dict) else value
            for key, value in self.dialect.settings.items()
        }
        try:
            return self._parse_and_transform(raw_tokens, sql)
        except ParseError as error:
            if macros.ran_out_of_stack(error):
                raise macros.nested_too_deeply() from None
            # Where the parser stopped is often one token past the mistake.
            misspelt = (
                step_words.misspelt_step(self, error) if self.offers_steps else None
            )
            if misspelt is None:
                raise
            raise misspelt from error
        except RecursionError:
            # The passes walk the tree on the Python stack.
            raise macros.nested_too_deeply() from None

    def _parse_and_transform(
        self, raw_tokens: list[Token], sql: str
    ) -> list[exp.Expr | None]:
        # Where the statements end, to keep each as it was written.
        self._semicolons = [
            token.start
            for token in raw_tokens
            if token.token_type == TokenType.SEMICOLON
        ]
        statements = super().parse(raw_tokens, sql)
        if any("\n" in token.text for token in raw_tokens):
            self._place_multiline_tokens(statements, sql)

        # Process statements: extract SETs, apply transforms
        result: list[exp.Expr | None] = []
        stashed: set[str] = set()
        for stmt in statements:
            if stmt is None:
                result.append(stmt)
            elif isinstance(stmt, (exp.Set, Definition)):
                # ASQL configuration, already applied while parsing
                # (_parse_statement); neither is SQL to emit.
                pass
            else:
                self._reject_stash_of_another_statement(stmt, stashed)
                # Apply ASQL transforms
                transformed = self._apply_asql_transforms(stmt)
                record = stmt.meta.get(WRITTEN_META)
                if record is not None:
                    # The tree the text stands for is the one the passes left.
                    transformed.meta[WRITTEN_META] = record
                    record.tree = hash(transformed)
                result.append(transformed)

        return result

    def _apply_set_to_dialect(self, set_stmt: exp.Set) -> None:
        """Mutate self.dialect.settings based on SET statement.

        Handles:
            SET extend_dialect = 'postgres'
            SET auto_spine = false
            SET alias_prefixes.count = 'num'  (one entry of a mapping setting)

        Validates setting values where applicable.
        """
        for item in set_stmt.expressions:
            if not hasattr(item, "this") or not isinstance(item.this, exp.EQ):
                continue

            eq = item.this
            written = eq.this.sql(dialect=self.dialect)
            # `name`, or `name.entry` for one entry of a setting that is a
            # mapping. Quotes mark off a part and are no part of it; an
            # entry in quotes keeps its case.
            path = _setting_path(eq.this)
            value_at: Token | None = None
            if path is None:
                self.raise_coded(dx.UNKNOWN_SETTING, setting=written)
            key, entry = path
            value_expr = eq.expression

            # Extract value
            if isinstance(value_expr, exp.Boolean):
                value = value_expr.this
            elif isinstance(value_expr, exp.Literal):
                value = value_expr.this.strip("\"'")
                if isinstance(value, str):
                    if value.lower() == "true":
                        value = True
                    elif value.lower() == "false":
                        value = False
            elif isinstance(value_expr, exp.Var):
                value = value_expr.this
            elif isinstance(value_expr, Definition):
                # No value: what the setting takes is said by its
                # declaration below, at the `def`.
                value_at = self._def_of_this_set()
                value = "def"
            else:
                value = value_expr.sql().strip("\"'")

            if key == "dialect":
                # It was read as `extend_dialect`, and the target stayed
                # what the caller gave.
                self.raise_coded(
                    dx.NOT_IMPLEMENTED,
                    error=ASQLCompilationError,
                    what="`SET dialect`, the target set from the query,",
                    instead="Give the target where the query is compiled: "
                    "`asql.transpile(query, write='postgres')`, `asql compile "
                    "--dialect postgres`. For SQL of another dialect inside "
                    f"the query, write `SET extend_dialect = '{value}'`.",
                )
            name = key
            declared = self.REGISTRY.settings.get(key)
            if declared is None:
                self.raise_coded(dx.UNKNOWN_SETTING, setting=written)
            elif (entry is not None) != isinstance(declared.default, dict):
                self.raise_coded(
                    dx.SETTING_VALUE,
                    problem=f"`{name}` is a mapping: set one entry of it, "
                    f"`SET {name}.name = 'value'`"
                    if entry is None
                    else f"`{name}` has no entries: write `SET {name} = ...`",
                )
            elif key == "schema":
                # The one setting that is an object, not a value.
                self.raise_coded(dx.SCHEMA_SET_INLINE, setting=key)
            elif key == macros.EXPANSION_LIMIT_SETTING:
                # The host's guard against the query; the query cannot lift it.
                self.raise_coded(dx.SETTING_NOT_INLINE, setting=key)
            try:
                if entry is not None:
                    # An entry is the one value written: text (in quotes,
                    # also 'true' and '5'; or a bare word), a number, true,
                    # false or null. The mapping's declaration says which
                    # of those it takes. Anything else is not a value.
                    if value_at is not None:
                        raise SettingError(
                            f"Invalid value for {name}.{entry}: a `def` - "
                            "write one value: text in quotes, a number, true, "
                            "false or null"
                        )
                    if isinstance(value_expr, exp.Null):
                        value = None
                    elif isinstance(value_expr, exp.Literal) or value_expr.is_number:
                        value = value_expr.to_py()
                    elif not isinstance(value_expr, (exp.Boolean, exp.Var)):
                        raise SettingError(
                            f"Invalid value for {name}.{entry}: "
                            f"`{value_expr.sql(dialect=self.dialect)}` - write "
                            "one value: text in quotes, a number, true, false "
                            "or null"
                        )
                    value = {**self.setting(key, {}), entry: value}
                value = self.normalize_setting(key, value)
                if key == "ignore_diagnostics":
                    ignored_codes(value, self.REGISTRY.diagnostics)
            except SettingError as error:
                self.raise_coded(dx.SETTING_VALUE, value_at, problem=str(error))
            if value_at is not None:
                # A setting that takes any text: a `def` is still none.
                self.raise_coded(
                    dx.SETTING_VALUE,
                    value_at,
                    problem=f"Invalid value for {name}: a `def` is a statement "
                    "of its own, written after the `;`",
                )

            self._set_setting(key, value)

    def _def_of_this_set(self) -> Token | None:
        """The `def` written as the value of the SET just read."""
        at = self._index - 1
        while at > 0 and self._tokens[at].token_type != TokenType.SET:
            at -= 1
        for token in self._tokens[at : self._index]:
            if token.text.lower() == "def":
                return token
        return None

    @classmethod
    def normalize_setting(cls, key: str, value: t.Any) -> t.Any:
        """Validate a setting value against its declaration (see
        `asql.core.settings.Setting`). Raises ValueError for invalid values."""
        return cls.REGISTRY.normalize_setting(key, value)

    def _apply_asql_transforms(self, stmt: exp.Expr) -> exp.Expr:
        """Run the parse-stage passes (declared in asql/stdlib/passes.py).

        They need no target dialect, so SQL → ASQL and the visual editor see
        their effect as well as `asql.transpile()`.
        """
        ctx = Context.from_dialect(self.dialect)
        return run_passes(stmt, self.REGISTRY.passes, "parse", ctx)

    # Token types that are join operators (should not be parsed as table aliases)
    _JOIN_OPERATOR_TOKENS = frozenset(
        {
            TokenType.AMP,  # &
            TokenType.QMARK_AMP,  # &? or ?&
            TokenType.PLACEHOLDER,  # ?&? (when text is ?&?)
            TokenType.STAR,  # * for CROSS JOIN
        }
    )

    def _parse_table_alias(
        self, alias_tokens: t.Collection[TokenType] | None = None
    ) -> exp.TableAlias | None:
        """Override to prevent ASQL transform keywords and join operators from being treated as table aliases.

        Examples that must work:
            from orders per customer_id first by created_at
            from customers & orders on customers.id = orders.customer_id

        Without this, 'per' is parsed as table alias: FROM orders AS per
        And join operators would be consumed incorrectly.
        """
        # Check if current token is a join operator
        if self._curr and self._curr.token_type in self._JOIN_OPERATOR_TOKENS:
            # Special check for PLACEHOLDER - only skip if it's ?&?
            if self._curr.token_type == TokenType.PLACEHOLDER:
                if self._curr.text == "?&?":
                    return None
            else:
                return None

        # Check if current token is a transform keyword
        if self._curr and self._curr.text.upper() in self.RESERVED_STEP_WORDS:
            return None
        # `from t unpivot ... pivot ...`: the second pivot is the next step,
        # not the name of the first.
        if self._curr and self._curr.token_type in (TokenType.PIVOT, TokenType.UNPIVOT):
            return None
        return super()._parse_table_alias(alias_tokens)

    def _match(
        self,
        token_type: TokenType,
        advance: bool = True,
        expression: exp.Expr | None = None,
    ) -> bool:
        """`<table> * <table>` is ASQL's CROSS JOIN operator.

        SQLGlot's ``_parse_table`` consumes a ``*`` right after a table name as
        Postgres's no-op wildcard suffix. Refusing a star that a name (bare or in backticks)
        follows leaves it for the join parser; no other sqlglot ``_match(STAR)``
        site (``SELECT *`` and ``a * b`` go through ``_match_set``) can see
        that token pair. ASQL's own ``#*`` shorthand steps past its star with
        ``advance_past_count_star`` so an implicit alias after it is not
        mistaken for a joined table.
        """
        if (
            token_type == TokenType.STAR
            and self._curr.token_type == TokenType.STAR
            and self._next.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
        ):
            return False
        return super()._match(token_type, advance, expression)

    def advance_past_count_star(self) -> bool:
        """Consume the ``*`` of ``#*``/``##*`` without the cross-join hook."""
        if self._curr.token_type != TokenType.STAR:
            return False
        self._advance()
        return True

    def _parse_alias(
        self, this: exp.Expr | None, explicit: bool = False
    ) -> exp.Expr | None:
        """Prevent ASQL transform keywords from being treated as implicit aliases.

        Example that must work:
            from t select x stash as tmp

        Without this, `stash` can be parsed as an implicit alias for `x`, leaving
        `as tmp` as an unexpected token.
        """
        if (
            not explicit
            and this is not None
            and self._curr
            and self._curr.token_type != TokenType.IDENTIFIER
            and self._curr.text.upper() in self.STEPS
        ):
            return this
        explicit_as = bool(self._curr and self._curr.token_type == TokenType.ALIAS)
        at = self._curr
        aliased = super()._parse_alias(this, explicit=explicit)
        if explicit_as and aliased is this:
            self.raise_coded(dx.MISSING_NAME, what="a name", after="as")
        if isinstance(aliased, exp.Aliases) and not explicit_as:
            # `name (a, b)`: sqlglot reads a list of column aliases with no
            # `as`. ASQL has no such form; the name is a word that takes no
            # parenthesis here.
            name = this.name.lower() if isinstance(this, exp.Column) else ""
            if name in ("rollup", "cube"):
                keys = ", ".join(
                    key.sql(dialect=self.dialect) for key in aliased.expressions
                )
                self.raise_coded(
                    dx.NOT_IMPLEMENTED,
                    at,
                    ASQLCompilationError,
                    what=f"`{name}(...)` as a grouping key",
                    instead="Write the query SELECT-first, where SQL's own "
                    f"GROUP BY is read: `select {keys}, count(*) as n from "
                    f"<table> group by {name} ({keys})`; or one `group by` "
                    "per level, joined with `union all`.",
                )
            self.raise_coded(
                dx.UNEXPECTED_TOKEN,
                at,
                found="'('",
                expected="a comma, an operator or the next pipeline step",
            )
        return aliased

    @staticmethod
    def apply_star_column_override(
        select_expressions: list[exp.Expr],
        source_columns: set[str] | None = None,
    ) -> None:
        """
        Apply ASQL's "star override" behavior:

            select *, upper(name) as name

        becomes an AST equivalent of:

            select * EXCEPT(name), upper(name) as name

        so explicit aliases replace columns from the star expansion instead of duplicating them.
        When ``source_columns`` is known, only aliases that name one of them are excluded
        (engines reject excluding a column that does not exist).
        """
        if not select_expressions:
            return

        star_expr: exp.Star | None = None
        for select_expression in select_expressions:
            if isinstance(select_expression, exp.Star):
                star_expr = select_expression
                break

        if not star_expr:
            return

        except_names: list[exp.Identifier] = []
        for select_expression in select_expressions:
            alias = select_expression.args.get("alias")
            if not isinstance(select_expression, exp.Alias) or not alias:
                continue
            if source_columns is not None:
                overrides = alias.name in source_columns
            else:
                # Columns unknown: `upper(name) as name` reads the column it
                # replaces; `1 as flag` adds one (excluding a column that does
                # not exist is an error on every engine).
                overrides = any(
                    folded(column) == folded(alias) and not column.table
                    for column in select_expression.find_all(exp.Column)
                )
            if overrides and folded(alias) not in {folded(a) for a in except_names}:
                except_names.append(alias)

        if not except_names:
            return

        # Added to the columns the `*` already leaves out (`* except (x),
        # y * 2 as y`): those stay out.
        written = list(star_expr.args.get("except_") or [])
        excluded = {folded(column) for column in written}
        star_expr.set(
            "except_",
            written
            + [
                exp.Column(this=alias.copy())
                for alias in except_names
                if folded(alias) not in excluded
            ],
        )

    # Where the set operation being read by `parse_set_operation` started,
    # until its right operand is reached; None otherwise.
    _set_operation_start: int | None = None

    def parse_set_operation(
        self,
        this: exp.Expr | None,
        consume_pipe: bool = False,
        intersect_only: bool = False,
    ) -> exp.SetOperation | None:
        """sqlglot's set operation, with ASQL's reading of the right operand.

        sqlglot parses the operator, its modifiers (ALL, BY NAME, ...) and
        wraps VALUES operands; ASQL differs in two places only. The right
        operand may be a FROM-first pipeline:

            from a select x
            union all
            from b select x

        which `_parse_select` reads (see `_parse_set_operand`) when sqlglot
        asks for the operand. And either side may be a pipeline that staged
        CTEs: `UNION ALL WITH ...` is not SQL, so they all go to one WITH at
        the head of the operation.
        """
        outer_start = self._set_operation_start
        self._set_operation_start = self._index
        try:
            combined = super().parse_set_operation(
                this, consume_pipe=consume_pipe, intersect_only=intersect_only
            )
        finally:
            self._set_operation_start = outer_start
        if combined is None:
            return None

        # The rows of a set operation have no order, and SQL takes no ORDER
        # BY on a side of one: an ordering carried for a stage ends here.
        # (sqlglot reads `a union b union c` in one call: every side of it.)
        operation: exp.Expr | None = combined
        while isinstance(operation, exp.SetOperation) and operation is not this:
            for side_query in (operation.this, operation.expression):
                if isinstance(side_query, exp.Expr):
                    staging.end_stage_order(side_query)
            operation = operation.this
        withs = [
            side_query.args["with_"].pop()
            for side_query in (combined.this, combined.expression)
            if side_query is not None and side_query.args.get("with_") is not None
        ]
        if withs:
            combined.set("with_", staging.merged_with(*withs))
        return combined

    def _parse_select(
        self,
        nested: bool = False,
        table: bool = False,
        parse_subquery_alias: bool = True,
        parse_set_operation: bool = True,
        consume_pipe: bool = True,
    ) -> exp.Expr | None:
        start = self._set_operation_start
        if start is not None and nested and not parse_set_operation:
            # The call sqlglot's `parse_set_operation` makes for its right
            # operand, and the only one it makes with these arguments.
            self._set_operation_start = None
            return self._parse_set_operand(start, consume_pipe)
        return super()._parse_select(
            nested=nested,
            table=table,
            parse_subquery_alias=parse_subquery_alias,
            parse_set_operation=parse_set_operation,
            consume_pipe=consume_pipe,
        )

    def _parse_set_operand(self, start: int, consume_pipe: bool) -> exp.Expr:
        """The right side of the set operation whose tokens begin at `start`."""
        rhs_index = self._index
        expression: exp.Expr | None = None
        if not (self._curr and self._curr.token_type == TokenType.FROM):
            misplaced = self._clause_after_limit(rhs_index + 1)
            if misplaced is not None:
                # In SQL the limit belongs to the whole set operation, which
                # is not built yet; the clause could also be meant for this
                # branch alone.
                clause = self._tokens[misplaced]
                self.raise_coded(
                    dx.STEP_AFTER_LIMIT, token=clause, clause=clause.text.lower()
                )
            expression = self._try_parse(
                lambda: self._parse_select(
                    nested=True,
                    parse_set_operation=False,
                    consume_pipe=consume_pipe,
                )
            )
        if not expression:
            # A pipeline: sqlglot's own reader would accept the bare `FROM u`
            # and stop at the first ASQL step.
            self._retreat(rhs_index)
            expression = self._parse_query(nested=True, parse_set_operation=False)
        if not expression:
            operator = next(
                token.text
                for token in self._tokens[start:rhs_index]
                if token.token_type in self.SET_OPERATIONS
            )
            self.raise_coded(
                dx.MISSING_EXPRESSION,
                what="a query",
                after=operator.lower(),
            )
        return t.cast(exp.Expr, expression)

    # SQLGlot's BigQuery-style pipe syntax, with HAVING and QUALIFY. (GROUP BY
    # is the standard library's: a table entry of asql/stdlib/pipeline.py.)
    # Handler signature: (parser, pipeline query) -> transformed query, or None to
    # fall through. The query is a Select at runtime but typed exp.Query throughout
    # this module, so the second parameter stays untyped to bridge the two.
    PIPE_SYNTAX_TRANSFORM_PARSERS: t.ClassVar[
        dict[str, t.Callable[[ASQLParser, t.Any], exp.Query | None]]
    ] = {
        **Parser.PIPE_SYNTAX_TRANSFORM_PARSERS,
        "HAVING": lambda self, query: query.having(
            self._parse_assignment(), copy=False
        ),
        "QUALIFY": lambda self, query: query.qualify(
            self._parse_assignment(), copy=False
        ),
    }

    # ------------------------------------------------------------------
    # Tables read from the registry (filled in by `bind`, below the class)
    # ------------------------------------------------------------------

    # Pipeline steps: the SQL clauses from asql/stdlib/pipeline.py, the sugar
    # from asql/stdlib/steps.py. A step is found by its token type when it
    # has one (WHERE, `&`), else by its word.
    STEPS: t.ClassVar[dict[str, StepDef]]
    TOKEN_STEPS: t.ClassVar[dict[TokenType, StepDef]]
    WORD_STEPS: t.ClassVar[frozenset[str]]
    # Step words are never read as a table alias (`from orders sample 10`).
    RESERVED_STEP_WORDS: t.ClassVar[frozenset[str]]
    # Steps that may follow a SELECT-first SQL query.
    TRAILING_STEPS: t.ClassVar[frozenset[str]]

    # Word operators (asql/stdlib/operators.py), longest spelling first.
    INFIX_OPERATORS: t.ClassVar[list[OperatorDef]]
    PREFIX_OPERATORS: t.ClassVar[list[OperatorDef]]

    # Functions (asql/stdlib/functions.py): the call form and the two
    # paren-free spellings.
    NATURAL_FUNCTIONS: t.ClassVar[dict[str, t.Callable[..., exp.Expr]]]
    SPOKEN_FUNCTIONS: t.ClassVar[dict[tuple[str, ...], t.Callable[..., exp.Expr]]]
    # The names of the functions registered `aggregate=True`: what opens an
    # aggregate block without an alias.
    AGGREGATE_FUNCTIONS: t.ClassVar[frozenset[str]]

    @classmethod
    def for_registry(cls, registry: Registry) -> type[ASQLParser]:
        """A parser class whose tables are read from `registry`."""
        if registry is cls.REGISTRY:
            return cls
        extended = type(cls.__name__, (cls,), {})
        bind(extended, registry, beyond=cls.REGISTRY)
        return extended

    # True while the items of `group by k ( ... )` / `spine by k ( ... )` are
    # parsed (see `aggregate_block`).
    in_aggregate_block = False

    def _match_transform(self) -> str | None:
        """Consume a step keyword and return the step's name, else None."""
        if self._curr and self._curr.token_type in self.TOKEN_STEPS:
            step = self.TOKEN_STEPS[self._curr.token_type]
            # A token that also has another meaning (`*`, `?`) starts the step
            # only where the step says so.
            if step.guard is not None and not self._asked_at(
                self._index, step.guard, step
            ):
                return None
            self._advance()
            return step.keyword

        if self._match_texts(self.WORD_STEPS):
            assert self._prev is not None  # _match_texts advanced past the match
            return self._prev.text.upper()

        return None

    def _parse_statement(self) -> exp.Expr | None:
        self._chunk_has_definition = False
        while self._at_definition():
            with macros.expansion_scope(self.dialect):
                self._parse_definition()
            self._chunk_has_definition = True
        if self._chunk_has_definition and not self._curr:
            return Definition()  # nothing but `def` lines up to the `;`
        start = self._curr
        first = self._index
        with macros.expansion_scope(self.dialect):
            statement = self._parse_statement_unvalidated()
        if isinstance(statement, exp.Set):
            # Applied as soon as it is read, so it governs the parsing of the
            # statements after it and not only the passes run on them.
            self._apply_set_to_dialect(statement)
            if self._prev is not None:
                written = self.sql[start.start : self._prev.end + 1]
                self._settings_written.append((len(self._definitions), written))
            self._reload_shared_definitions()
        elif statement is not None:
            if isinstance(statement, (exp.Alias, exp.Column)):
                # `form users`: a column named `form`, called `users`.
                misspelt = (
                    step_words.misspelt_from(self, first) if self.offers_steps else None
                )
                if misspelt is not None:
                    raise misspelt
            if not self._curr or self._curr.token_type in (
                TokenType.SEMICOLON,
                TokenType.R_PAREN,
            ):
                # The statement ended where one ends: the text, a `;`, or the
                # `)` of the body it is. Any other token that stops it is the
                # error (sqlglot reports it next), not what was read before
                # it with that token unplaced.
                self._reject_aggregates_in_group_by(statement, first)
            staging.repoint_stage_references(statement, self.setting("schema"))
            if self._definitions:
                statement.meta[DEFINITIONS_META] = list(self._definitions)
            if self._settings_written:
                statement.meta[SETTINGS_META] = list(self._settings_written)
            statement.meta[WRITTEN_META] = Written()
        return statement

    def _reject_stash_of_another_statement(
        self, statement: exp.Expr, stashed_before: set[str]
    ) -> None:
        """`... stash as x; from x`: a CTE is its statement's, and the next
        statement would read a table `x` that is not there. `stashed_before`
        holds the names the statements before this one stashed, and gets
        this one's."""
        own = {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE)}
        for table in statement.find_all(exp.Table):
            name = table.name.lower()
            if name in stashed_before and name not in own and not table.db:
                raise ASQLCompilationError.at_node(
                    dx.NOT_IMPLEMENTED,
                    table,
                    self.sql,
                    what=f"Reading `{table.name}`, stashed by an earlier statement,",
                    instead=f"Remove the `;` before this statement: a `from "
                    f"{table.name}` that follows `stash as {table.name}` in "
                    "the same statement reads the stash. What the first "
                    f"statement does after `stash as {table.name}` then "
                    "has to come before the stash, or go.",
                )
        stashed_before |= {
            cte.alias_or_name.lower()
            for cte in statement.find_all(exp.CTE)
            if cte.meta.get(staging.STAGE)
        }

    # ------------------------------------------------------------------
    # def name(a, b) = expression
    # ------------------------------------------------------------------

    def reset(self) -> None:
        super().reset()
        # Functions and steps defined by `def` live for one parse() call, as
        # instance tables shadowing the class's.
        for table in _DEFINITION_TABLES:
            self.__dict__.pop(table, None)
        # What the plugins' own `def` blocks define is there from the start.
        self.__dict__.update(self._shared_definitions)
        self._definitions: list[str] = []
        # The record of the pipeline being read (`Pipeline`).
        self._pipeline: Pipeline | None = None
        # The SET statements read so far: (definitions before it, its text).
        self._settings_written: list[tuple[int, str]] = []
        # Each token's comments as the tokenizer left them (`_parse_step`),
        # by the token's id, with the token so that the id stays its own.
        self._comments_read: dict[int, tuple[t.Any, tuple[str, ...]]] = {}
        self._chunk_has_definition = False
        self._expansions: list[list[t.Any]] = []

    # The function and step tables as the plugins' `def` blocks (Plugin.define)
    # leave them under this parser's dialect; set before each parse.
    _shared_definitions: dict[str, t.Any] = {}  # noqa: RUF012 (replaced, never mutated)

    def _load_shared_definitions(self) -> dict[str, t.Any]:
        """The function and step tables the registry's `def` blocks produce.

        A body is parsed when its `def` is read, and what it parses to
        depends on the dialect's settings (`7 days ago` on
        `relative_date_type`). So the tables are kept on the dialect
        instance, with the settings they were read under, and read again
        when those differ: for another dialect, or after a `SET`.
        """
        definitions = self.REGISTRY.definitions()
        if not definitions:
            return {}
        dialect = t.cast(t.Any, self.dialect)
        settings = dict(dialect.settings)
        kept = getattr(dialect, "_definition_tables", None)
        if kept is not None and kept[0] == settings:
            return t.cast("dict[str, t.Any]", kept[1])
        # Read before, by another dialect instance with these settings (a
        # compile makes a new instance each time): what a `def` builds is
        # handed the calling dialect and keeps none of its own.
        cache = type(self)._definition_cache()
        for cached_settings, cached in cache:
            if cached_settings == settings:
                dialect._definition_tables = (settings, cached)
                return cached
        tables: dict[str, t.Any] = {}
        loader = type(self)(dialect=dialect)
        try:
            for plugin_name, source in definitions:
                # What the blocks so far defined is there for the next one,
                # and for a `plugin.macro` body parsed while reading it.
                dialect._definition_tables = (settings, tables)
                loader._shared_definitions = tables
                statements = Parser.parse(loader, dialect.tokenize(source), source)
                if not all(isinstance(s, Definition) for s in statements):
                    raise ValueError(
                        f"plugin {plugin_name!r}: a definitions block may hold "
                        "only `def` statements"
                    )
                tables = {
                    table: loader.__dict__[table]
                    for table in _DEFINITION_TABLES
                    if table in loader.__dict__
                }
        except Exception:
            dialect._definition_tables = None
            raise
        dialect._definition_tables = (settings, tables)
        cache.append((settings, tables))
        del cache[:-_DEFINITION_CACHE_SIZE]
        return tables

    @classmethod
    def _definition_cache(cls) -> list[tuple[dict[str, t.Any], dict[str, t.Any]]]:
        """(settings, tables) pairs read so far by parsers of this class,
        the most recent last. A class has one registry, so one set of blocks."""
        if "_definitions_read" not in cls.__dict__:
            cls._definitions_read = []
        return cls._definitions_read

    _definitions_read: t.ClassVar[list[tuple[dict[str, t.Any], dict[str, t.Any]]]]

    def parse_into(
        self,
        expression_types: exp.IntoType,
        raw_tokens: list[Token],
        sql: str | None = None,
    ) -> list[exp.Expr | None]:
        """A `plugin.macro` body is parsed through here; it may call what
        the plugins' `def` blocks define."""
        self._shared_definitions = self._load_shared_definitions()
        return super().parse_into(expression_types, raw_tokens, sql)

    def _reload_shared_definitions(self) -> None:
        """After a `SET`: the plugins' definitions as the new settings parse
        them. What the query itself defined so far stays as it was read."""
        before = self._shared_definitions
        if not before:
            return
        self._shared_definitions = self._load_shared_definitions()
        for table, shared in self._shared_definitions.items():
            if not isinstance(shared, dict):
                continue  # the step words: names, the same under any setting
            own = {
                name: value
                for name, value in getattr(self, table).items()
                if before[table].get(name) is not value
            }
            setattr(self, table, {**shared, **own})

    def _at_definition(self) -> bool:
        """At `def name(`: a function definition, not a column called `def`."""
        after_name = self._index + 2
        return bool(
            self._curr
            and self._curr.token_type == TokenType.VAR
            and self._curr.text.upper() == "DEF"
            and self._next
            and self._next.token_type != TokenType.STRING
            and self._next.text.isidentifier()
            and after_name < self._tokens_size
            and self._tokens[after_name].token_type == TokenType.L_PAREN
        )

    def _parse_definition(self) -> None:
        """Register `def name(params) = body` as a function for this parse.

        The body is an ASQL expression over the parameters. A call expands to
        the body with each parameter replaced by its argument, on the AST, so
        an argument stays one operand whatever it is written next to.
        """
        start = self._curr
        name = self._next.text
        self._advance(3)  # def, the name, the opening parenthesis

        params: list[str] = []
        while not self._match(TokenType.R_PAREN):
            if not self._curr or not self._curr.text.isidentifier():
                self.raise_coded(
                    dx.MISSING_NAME, what="a parameter name", after=f"def {name}("
                )
            parameter = self._curr
            if parameter.token_type != TokenType.VAR:
                # `limit`, `left`, `date`: the body would read it as the
                # keyword, not as the parameter.
                self.raise_coded(
                    dx.DEF_KEYWORD_PARAMETER, name=name, parameter=parameter.text
                )
            params.append(parameter.text)
            self._advance()
            if not self._match(TokenType.COMMA) and not (
                self._curr and self._curr.token_type == TokenType.R_PAREN
            ):
                self.unexpected(f"`,` or `)` in the parameter list of def {name}")
        if not self._match(TokenType.EQ):
            self.raise_coded(
                dx.MISSING_KEYWORD,
                keyword="=",
                after=f"the parameter list of def {name}",
            )

        upper = name.upper()
        if (
            upper in Parser.FUNCTION_PARSERS
            or upper in Parser.NO_PAREN_FUNCTION_PARSERS
        ):
            # `trim(...)`, `cast(...)`: SQL reads these calls with a grammar of
            # their own, before any function by that name is looked up.
            self.raise_coded(
                dx.DEF_RESERVED_NAME, start, ASQLCompilationError, name=name
            )
        # A def may stand in for a plain SQL function (`safe_divide` exists on
        # BigQuery only), but not for one of ASQL's own or an earlier def.
        if (
            upper in self.REGISTRY.functions
            or "FUNCTIONS" in self.__dict__
            and (self.FUNCTIONS.get(upper) is not type(self).FUNCTIONS.get(upper))
        ):
            self.raise_coded(
                dx.DEF_NAME_TAKEN,
                start,
                ASQLCompilationError,
                name=name,
                taken=self._holder_of(upper),
            )
        try:
            macros.check_params(name, params)
        except ValueError as error:
            raise self.coded_error(
                dx.DEF_PARAMETERS, start, ASQLCompilationError, problem=str(error)
            ) from error

        if self._starts_step_body():
            self._define_step(name, params, start)
            self._definitions.append(self.sql[start.start : self._prev.end + 1])
            return

        with macros.definition_levels(self.dialect, name) as levels:
            body = self._parse_assignment()
        if body is None:
            self.raise_coded(
                dx.MISSING_EXPRESSION,
                what="an expression",
                after=f"def {name}({', '.join(params)}) =",
            )
        for node in body.walk():
            # The name is not defined yet, so a self-call parsed as unknown.
            if isinstance(node, exp.Anonymous) and node.name.upper() == upper:
                self.raise_coded(
                    DEFINITION_RECURSION,
                    start,
                    ASQLCompilationError,
                    name=name,
                )

        def build(args: list[t.Any], dialect: t.Any = None) -> exp.Expr:
            # The dialect of the query that calls it, whose expansion budget
            # it is charged to: a plugin's definition outlives the dialect
            # instance it was read under.
            if dialect is None:
                raise TypeError(f"{name}() needs the dialect")
            macros.note_levels(dialect, levels[0])
            expanded = macros.expand(name, params, body, args, dialect)
            return remember_call(name, args, arguments_checked(expanded))

        self.FUNCTIONS = {**self.FUNCTIONS, upper: build}  # type: ignore[misc]
        assert self._prev is not None
        self._definitions.append(self.sql[start.start : self._prev.end + 1])

    def _holder_of(self, upper: str) -> str:
        """Who has the name a `def` asks for, for ERR-DEF-NAME-TAKEN: ASQL
        itself, a plugin (by registration or by a `def` of its own), or an
        earlier `def` of this query."""
        for kind, what in (("function", "function"), ("step", "pipeline step")):
            owner = self.REGISTRY.owner(kind, upper)
            if owner is None:
                continue
            if owner.startswith("asql."):
                return f"one of ASQL's own {what}s"
            return f"a {what} of the plugin {owner!r}"
        shared = self._shared_definitions
        if upper in shared.get("STEPS", {}) or (
            shared.get("FUNCTIONS", {}).get(upper)
            is not type(self).FUNCTIONS.get(upper)
        ):
            defines = re.compile(rf"\bdef\s+{re.escape(upper)}\s*\(", re.IGNORECASE)
            for plugin_name, source in self.REGISTRY.definitions():
                if defines.search(source):
                    return f"defined by the plugin {plugin_name!r}"
            return "defined by a plugin"
        return "defined earlier in this query"

    def _is_step_definition(self, word: str) -> bool:
        """`word` names a step a `def` made (in the query or in a plugin)."""
        return word in self.STEPS and word not in self.REGISTRY.steps

    def _starts_step_body(self) -> bool:
        """After `def name(...) =`: the body is pipeline steps, not an
        expression.

        A step is known by its word, whatever token the tokenizer makes of it
        (`rename`, `replace` and `number` are SQL keywords). A step keyword
        followed by `(` is a function call (`left(s, 2)`, `rank()`), unless
        the step is itself a definition, which is always called that way.
        """
        current, following = self._curr, self._next
        if not current or current.token_type in (
            TokenType.IDENTIFIER,
            TokenType.STRING,
        ):
            return False
        word = current.text.upper()
        if self._is_step_definition(word):
            return True
        if following and following.token_type == TokenType.L_PAREN:
            return False
        step = self.TOKEN_STEPS.get(current.token_type)
        if step is not None:
            return step.guard is None
        return word in self.WORD_STEPS and self._word_may_start_step(self._index)

    def _with_starts_query(self, index: int) -> bool:
        """The `with` at `index` opens a query's CTEs (`with name as (`); the
        other `with` is the one in `replace col with expr`."""
        tokens, size = self._tokens, self._tokens_size
        after = index + 1
        if after < size and tokens[after].token_type == TokenType.RECURSIVE:
            return True
        after += 1  # the CTE's name
        if after < size and tokens[after].token_type == TokenType.L_PAREN:
            # its column list: `with totals (region, total) as (`
            while after < size and tokens[after].token_type != TokenType.R_PAREN:
                after += 1
            after += 1
        return after < size and tokens[after].token_type == TokenType.ALIAS

    def _step_body_end(self) -> int:
        """Index just past a step-shaped definition's body: it runs to the next
        top-level `from` or `with` (the query), or the next `def`."""
        depth = 0
        for index in range(self._index, self._tokens_size):
            token = self._tokens[index]
            if token.token_type in macros._OPEN:
                depth += 1
            elif token.token_type in macros._CLOSE:
                depth -= 1
            elif depth == 0 and (
                token.token_type == TokenType.FROM
                or (
                    token.token_type == TokenType.WITH
                    and self._with_starts_query(index)
                )
                or (
                    token.token_type == TokenType.VAR
                    and token.text.upper() == "DEF"
                    and index + 2 < self._tokens_size
                    and self._tokens[index + 2].token_type == TokenType.L_PAREN
                )
            ):
                return index
        return self._tokens_size

    def _define_step(self, name: str, params: list[str], start: Token) -> None:
        """Register `def name(params) = <steps>` as a pipeline step for this
        parse. A use, `name(args)`, is replaced in the token stream by the
        body with the arguments in place (see `asql.core.macros`), and the
        steps are then parsed as if written there."""
        upper = name.upper()
        if upper in self.STEPS:
            self.raise_coded(
                dx.DEF_NAME_TAKEN,
                start,
                ASQLCompilationError,
                name=name,
                taken=self._holder_of(upper),
            )
        end = self._step_body_end()
        body = list(self._tokens[self._index : end])
        if any(
            token.token_type != TokenType.STRING and token.text.upper() == upper
            for token in body
        ):
            self.raise_coded(
                DEFINITION_RECURSION, start, ASQLCompilationError, name=name
            )
        self._advance(end - self._index)

        def expand(parser: ASQLParser) -> None:
            if not parser._match(TokenType.L_PAREN):
                parser.raise_coded(dx.MISSING_OPEN_PAREN, after=name)
            first = parser._index
            depth, last = 1, first
            while last < parser._tokens_size and depth:
                kind = parser._tokens[last].token_type
                depth += (kind in macros._OPEN) - (kind in macros._CLOSE)
                last += 1
            if depth:
                parser.raise_coded(dx.UNCLOSED, closer=")", opened=f"`{name}(`")
            args = macros.split_arguments(parser._tokens[first : last - 1])
            expanded = macros.substitute_tokens(name, params, body, args)
            macros.charge(parser.dialect, name, len(expanded), "tokens")
            # Replace `name ( args )` with the body and resume at its start.
            call = first - 2
            parser._enter_expansion(name, call, last, len(expanded))
            parser._tokens[call:last] = expanded
            parser._tokens_size = len(parser._tokens)
            parser._index = call - 1
            parser._advance()

        # The call is no step of the pipeline: the steps it expands to are.
        step = StepDef(upper, lambda _, query, __: query, (), parse=expand)
        self.STEPS = {**self.STEPS, upper: step}  # type: ignore[misc]
        self.WORD_STEPS = self.WORD_STEPS | {upper}  # type: ignore[misc]
        self.RESERVED_STEP_WORDS = self.RESERVED_STEP_WORDS | {upper}  # type: ignore[misc]

    def _enter_expansion(self, name: str, call: int, last: int, size: int) -> None:
        """Note that tokens `call:last` are about to become the `size` tokens
        of step definition `name`'s body.

        A body may use another step definition anywhere, also one defined
        after it, so two can use each other; that would be spliced in
        forever. `_expansions` holds the spliced bodies so far, as
        [name, start index, end index, the call (`Call`): the outermost
        one, for a body spliced inside another].
        """
        inside = [e for e in self._expansions if e[1] <= call < e[2]]
        if any(entry[0] == name for entry in inside):
            chain = " -> ".join([*(entry[0] for entry in inside), name])
            self.raise_coded(dx.DEF_STEP_CYCLE, error=ASQLCompilationError, chain=chain)
        for entry in inside:
            entry[2] += size - (last - call)
        outermost = inside[0][3] if inside else Call(name, self.written(call, last))
        self._expansions = [*inside, [name, call, call + size, outermost]]

    def _statement_is_from_first(self, first: int) -> bool:
        """The statement whose first token is at index `first` starts with
        `from`, after its `with name as (...)` list if it has one. Asked
        only when a message has to say which."""
        depth = 0
        for token in self._tokens[first:]:
            kind = token.token_type
            depth += (kind == TokenType.L_PAREN) - (kind == TokenType.R_PAREN)
            if depth == 0 and kind in (TokenType.FROM, TokenType.SELECT):
                return bool(kind == TokenType.FROM)
            if kind == TokenType.SEMICOLON:
                break
        return False

    def _reject_aggregates_in_group_by(
        self, statement: exp.Expr, first: int = 0
    ) -> None:
        """Reject aggregate functions inside GROUP BY expressions.

        No SQL dialect allows aggregates in GROUP BY. After a SELECT-first
        query this is the misparse of an ASQL aggregate block: `select * from
        orders group by region ( sum(amount) as rev )` parses as the function
        call REGION(SUM(amount) AS rev) and would silently emit wrong SQL. In
        a FROM-first query (it starts at token `first`) the aggregate was a key,
        or the parenthesis after the last key was read as a call
        (`group by left ( sum(x) )`); the message says which.
        """
        for group in statement.find_all(exp.Group):
            for group_expr in group.expressions:
                # Prune at subquery roots: a scalar subquery in GROUP BY may
                # legitimately contain an aggregate — only the group key's own
                # expression is checked.
                key_expr: exp.Expr = group_expr
                for node in key_expr.walk(prune=lambda n: isinstance(n, exp.Select)):
                    if is_aggregate(node):
                        aggregate = node.sql(dialect="duckdb")
                        raise ASQLSyntaxError.at_node(
                            dx.AGGREGATE_IN_GROUP_BY,
                            node,
                            self.sql,
                            aggregate=aggregate,
                            **self._aggregate_key_reading(
                                unwrap_spine(key_expr),
                                node,
                                aggregate,
                                self._statement_is_from_first(first),
                            ),
                        )

    @staticmethod
    def _aggregate_key_reading(
        key: exp.Expr, node: exp.Expr, aggregate: str, from_first: bool
    ) -> dict[str, str]:
        """The `reading` and `remedy` of ERR-AGGREGATE-IN-GROUP-BY."""
        if not from_first:
            return {
                "reading": "this looks like an ASQL aggregate block after a "
                "SELECT query",
                "remedy": "Start the query with `from` to use an aggregate block "
                "(`from orders group by region ( sum(amount) as rev )`), or "
                f"write standard SQL with {aggregate} in the SELECT list and "
                "plain keys in GROUP BY.",
            }
        call: exp.Expr = key.this if isinstance(key, exp.Alias) else key
        # The name as the user wrote it: `year (...)` is a DATE_TRUNC by now.
        origin = origin_of(call, "call")
        written = origin.name if origin else call.meta.get(ALIAS_FUNC_META)
        if not written and isinstance(call, exp.Func):
            written = call.name if isinstance(call, exp.Anonymous) else call.sql_name()
        if call is not node and written:
            name = str(written).lower()
            return {
                "reading": f"`{name} (...)` was read as a call to the function "
                f"`{name}`, not as a key named `{name}` and an aggregate block",
                "remedy": "Name the aggregate, which only an aggregate block "
                f"allows: `group by {name} ( {aggregate} as total )`; or quote "
                f"the key (``group by `{name}` ( {aggregate} )``).",
            }
        return {
            "reading": "a grouping key cannot be an aggregate",
            "remedy": "Put the aggregate in the block after the keys: "
            f"`group by region ( {aggregate} as total )`.",
        }

    def _parse_statement_unvalidated(self) -> exp.Expr | None:
        """Parse a single statement.

        A statement starting with `from` is an ASQL pipeline. Anything else is
        tried as SQL first, then as a pipeline: sqlglot's statement parser
        starts from SELECT, and its own FROM-first fallback does not know
        ASQL's step chaining.
        """
        index = self._index

        # A SELECT-first query followed by ASQL steps (`select ... group by ...
        # stash as x`) is not valid SQL, so the SQL part is parsed on its own
        # and the steps applied to it.
        if self._curr and self._curr.token_type == TokenType.SELECT:
            step_index = self._find_trailing_stash_index()
            if step_index is not None:
                return self._parse_sql_then_steps(step_index)

        # FROM-first ASQL pipelines should be parsed by our pipeline parser first.
        # If we let the base parser handle `FROM ... ORDER BY ...` it can "successfully" parse a
        # partial statement and then choke on the next transform keyword (like SELECT).
        if self._curr and self._curr.token_type == TokenType.FROM:
            query = self._parse_query()
            if query:
                return query
            self._retreat(index)

        # Try parsing a normal SQL statement first, but don't consume on failure.
        # NOTE: `_parse_expression` does not parse full SELECT statements, so using it here
        # breaks internal helper parses like `sqlglot.parse_one("SELECT ...")` within ASQL's
        # pipeline helpers.
        statement = self._try_parse(lambda: Parser._parse_statement(self))
        if statement:
            return statement

        # Ensure we're fully back at the starting position before trying ASQL FROM-first.
        self._retreat(index)

        query = self._parse_query()
        if query:
            return query

        # Fall back to standard SQL statement parsing (SELECT/INSERT/...) from the original position.
        self._retreat(index)
        return super()._parse_statement()

    def parse_within(self, end: int, parse: t.Callable[[], _T]) -> _T:
        """Run `parse` as if the token list ended at index `end`.

        Whatever follows `end` is invisible to it, so sqlglot's own methods
        can parse one part of a pipeline without reading into the next.
        """
        size = self._tokens_size
        self._tokens_size = min(end, size)
        self._advance(0)
        try:
            return parse()
        finally:
            self._tokens_size = size
            self._advance(0)

    def _parse_sql_then_steps(self, step_index: int) -> exp.Expr | None:
        """Parse the SQL query ending before `step_index`, then the steps after it.

        The SQL part is parsed by this parser with the token list cut short at
        the first step, so definitions, settings and plugins apply to it as
        they do to the rest of the statement.
        """
        end = step_index
        if end > self._index and self._tokens[end - 1].token_type == TokenType.COMMA:
            end -= 1  # a trailing comma before the step
        parsed = self.parse_within(end, self._parse_statement_unvalidated)
        if self._index < end:
            self.unexpected("the end of the SQL query or a pipeline step")
        if not isinstance(parsed, exp.Query):
            self.raise_error("Pipeline steps can only follow a query")
            return parsed
        self._consume_tokens_until_index(step_index)
        query = self._parse_steps(parsed, from_first=False)
        return self._parse_pipeline_after_stash(query) or query

    def _find_trailing_stash_index(self) -> int | None:
        """Find a top-level trailing-transform token index for SELECT-first queries.

        The steps registered as `trailing` may follow a SELECT-first query.
        """
        depth = 0
        i = self._index
        # Keywords that can appear as trailing transforms after SELECT-first queries
        trailing_keywords = self.TRAILING_STEPS
        seen_group_by = False
        seen_set_op = False

        while i < self._tokens_size:
            tok = self._tokens[i]

            if tok.token_type in (
                TokenType.L_PAREN,
                TokenType.L_BRACKET,
                TokenType.L_BRACE,
            ):
                depth += 1
            elif tok.token_type in (
                TokenType.R_PAREN,
                TokenType.R_BRACKET,
                TokenType.R_BRACE,
            ):
                if depth == 0:
                    # Closes the parentheses this query is written in (a CTE
                    # body): what follows is not a step of it.
                    return None
                depth -= 1

            if depth == 0:
                if tok.token_type == TokenType.PIPE_GT:
                    # `select ... from t | extend ...`: the steps after the
                    # pipe continue this query as an ASQL pipeline.
                    return i
                if tok.token_type == TokenType.GROUP_BY:
                    seen_group_by = True
                elif tok.token_type in (
                    TokenType.UNION,
                    TokenType.INTERSECT,
                ):
                    # Once a set operation appears, GROUP BY / WHERE belong to a
                    # branch Select, not the outer node — the trailing-WHERE
                    # CTE-wrap (which reads `group` off the outer query) can't
                    # apply. Disable it for the rest of the scan.
                    seen_group_by = False
                    seen_set_op = True
                elif tok.token_type == TokenType.SELECT:
                    # A new SELECT starts a fresh branch whose WHERE is ordinary
                    # SQL again.
                    seen_group_by = False
                elif (
                    tok.token_type == TokenType.WHERE
                    and seen_group_by
                    and not seen_set_op
                ):
                    # WHERE after GROUP BY is invalid standard SQL, so the only
                    # sensible reading is the pipeline post-aggregation filter.
                    return i

            if (
                depth == 0
                and tok.token_type != TokenType.IDENTIFIER
                and tok.text.upper() in trailing_keywords
            ):
                # Avoid treating set-operation EXCEPT as a trailing transform:
                #   SELECT ... EXCEPT SELECT ...
                if tok.token_type == TokenType.EXCEPT:
                    next_tok = (
                        self._tokens[i + 1] if i + 1 < self._tokens_size else None
                    )
                    if next_tok and next_tok.token_type == TokenType.SELECT:
                        i += 1
                        continue
                return i

            i += 1

        return None

    def _parse_steps(
        self,
        query: exp.Query,
        from_first: bool = True,
        with_: exp.With | None = None,
        before: Pipeline | None = None,
    ) -> exp.Query:
        """The steps that follow `query`, read into a pipeline, and the
        pipeline lowered to the query it means."""
        pipeline = Pipeline(query, from_first=from_first, with_=with_, before=before)
        outer, self._pipeline = self._pipeline, pipeline
        try:
            while True:
                self._match(TokenType.PIPE_GT)
                keyword = self._match_transform()
                if not keyword:
                    break
                step = self._parse_step(keyword)
                if step is not None:
                    pipeline.steps.append(step)
        finally:
            self._pipeline = outer
        return Lowering(self, pipeline).lower()

    def _parse_step(self, keyword: str) -> Step | None:
        """The step whose keyword was just read: its operands, and where it
        was written. None for the call of a step `def`, which is replaced
        in the tokens by its body: the steps of the body follow."""
        definition = self.STEPS[keyword]
        at = self._index - 1
        # Record the step position for misspelt step word detection.
        if self.steps_read is not None and self._prev:
            self.steps_read.append(self._prev.end)
        # The comments as the tokenizer left them: sqlglot's parser moves
        # and repeats them as it reads.
        seen = self._comments_read
        for token in self._tokens[at:]:
            if id(token) not in seen:
                seen[id(token)] = (token, tuple(token.comments or ()))
        # The call of a step `def` whose body this step is in, if any.
        called = next((e for e in self._expansions if e[1] <= at < e[2]), None)
        spliced = self._expansions
        try:
            operands = definition.read(self)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            self.REGISTRY.hook(definition).fail(error)
        if self._expansions is not spliced:
            return None  # a step `def`, just spliced in where its call was
        if wanted := definition.wrong(operands):
            raise (
                self.REGISTRY.hook(definition)
                .of("`parse` hook")
                .wrong(operands, wanted)
            )
        return Step(
            definition,
            operands,
            word=self._tokens[at].text.lower(),
            text=self.written(at, self._index),
            at=self._tokens[at],
            after=self._curr,
            call=called[3] if called is not None else None,
            # Every comment among its tokens: on a line before it (the
            # tokenizer gives those to its first word), after a `(`.
            comments=tuple(
                comment
                for token in self._tokens[at : self._index]
                for comment in seen.get(id(token), (token, ()))[1]
            ),
        )

    def sources(self) -> set[str]:
        """The names a column can be qualified with where the parser
        stands: those of the pipeline being read (`Pipeline.sources`)."""
        return self._pipeline.sources() if self._pipeline is not None else set()

    def written(self, first: int, end: int) -> str:
        """The tokens `first` to `end` (not included) as they were written,
        a space apart where anything was between them."""
        parts: list[str] = []
        last: Token | None = None
        for token in self._tokens[first:end]:
            if last is not None and token.start != last.end + 1:
                parts.append(" ")
            parts.append(self.sql[token.start : token.end + 1])
            last = token
        return "".join(parts)

    # sqlglot reads these clauses of a SELECT in whatever order they come.
    _ROW_LIMITS = frozenset({TokenType.LIMIT, TokenType.OFFSET, TokenType.FETCH})
    _ROW_CLAUSES = frozenset(
        {
            TokenType.WHERE,
            TokenType.GROUP_BY,
            TokenType.HAVING,
            TokenType.QUALIFY,
            TokenType.ORDER_BY,
        }
    )

    def _clause_after_limit(self, start: int) -> int | None:
        """Index of a WHERE / GROUP BY / HAVING / QUALIFY / ORDER BY that
        follows a LIMIT or OFFSET among the clauses from `start`, else None.

        No SQL dialect has that order, so the clause is a pipeline step: it
        reads the rows the limit kept.
        """
        depth = 0
        limited = False
        for index in range(start, self._tokens_size):
            kind = self._tokens[index].token_type
            if kind in macros._OPEN:
                depth += 1
            elif kind in macros._CLOSE:
                if depth == 0:
                    return None
                depth -= 1
            elif depth:
                continue
            elif kind in self._ROW_LIMITS:
                limited = True
            elif kind in self._ROW_CLAUSES:
                if limited:
                    return index
            elif kind in (
                TokenType.SELECT,
                TokenType.UNION,
                TokenType.INTERSECT,
                TokenType.EXCEPT,
                TokenType.PIPE_GT,
                TokenType.SEMICOLON,
            ):
                return None  # another query, or the pipeline's own steps
        return None

    def _parse_query_modifiers(self, this: t.Any) -> t.Any:
        """The clauses after a SELECT-first query's FROM, up to a clause that
        follows the limit; that one and the rest are applied as pipeline
        steps (`select a from t limit 2 where a > 1` filters the two rows).
        """
        step_index = (
            self._clause_after_limit(self._index)
            if isinstance(this, exp.Select)
            else None
        )
        if step_index is None:
            return super()._parse_query_modifiers(this)
        parsed = self.parse_within(
            step_index, lambda: Parser._parse_query_modifiers(self, this)
        )
        if self._index != step_index:
            return parsed  # not at the clause: the caller reports what is there
        return self._parse_steps(parsed, from_first=False)

    def _parse_wrapped_select(self, table: bool = False) -> exp.Expr | None:
        with self._nested_query():
            if self._curr and self._curr.token_type == TokenType.FROM:
                return self._parse_query(nested=True)
            return super()._parse_wrapped_select(table=table)

    def _parse_select_query(
        self,
        nested: bool = False,
        table: bool = False,
        parse_subquery_alias: bool = True,
        parse_set_operation: bool = True,
    ) -> exp.Expr | None:
        # sqlglot reads a parenthesized `FROM` as DuckDB's `FROM x SELECT ...`,
        # which rejects ASQL steps (`where`, `order by`, ...) before `select`.
        if (
            self._prev
            and self._prev.token_type == TokenType.L_PAREN
            and self._curr
            and self._curr.token_type == TokenType.FROM
        ):
            with self._nested_query():
                return self._parse_query(
                    nested=True, parse_set_operation=parse_set_operation
                )
        if self._curr and self._curr.token_type == TokenType.WITH:
            return self._parse_with_then_statement()
        return super()._parse_select_query(
            nested=nested,
            table=table,
            parse_subquery_alias=parse_subquery_alias,
            parse_set_operation=parse_set_operation,
        )

    def _parse_with_then_statement(self) -> exp.Expr | None:
        """`with ... <statement>`, as sqlglot reads it; a pipeline that
        follows the WITH also records the clause as it was written, apart
        from the stages its own steps add to it."""
        with_ = self._parse_with()
        assert with_ is not None
        this = self._parse_statement()
        if not this:
            self.raise_error("Failed to parse any statement following CTE")
            return with_
        while isinstance(this, exp.Subquery) and this.is_wrapper:
            this = this.this
        if "with_" not in this.arg_types:
            self.raise_error(f"{this.key} does not support CTE")
            return with_
        record = this.meta.get(PIPELINE_META)
        if isinstance(this, exp.SetOperation):
            # Its branches are pipelines of their own: the clause is the
            # operation's.
            this.meta[PIPELINE_META] = Pipeline(this, with_=with_.copy())
        elif isinstance(record, Pipeline):
            while record.before is not None:
                record = record.before
            written = with_.copy()
            if record.with_ is not None:
                written.set(
                    "expressions", written.expressions + record.with_.expressions
                )
            record.with_ = written
        if inner := this.args.get("with_"):
            written_names = {cte.alias.lower() for cte in with_.expressions}
            for cte in inner.expressions:
                # A stage the pipeline named with `stash as`.
                if cte.alias.lower() in written_names:
                    raise ASQLCompilationError.from_code(
                        dx.STASH_NAME_TAKEN, node=cte.args["alias"], name=cte.alias
                    )
            with_.set("expressions", with_.expressions + inner.expressions)
            if inner.args.get("recursive"):
                with_.set("recursive", True)
        this.set("with_", with_)
        return this

    def _parse_query(
        self,
        nested: bool = False,
        parse_set_operation: bool = True,
        stashed: exp.With | None = None,
        before: Pipeline | None = None,
    ) -> exp.Query | None:
        """Parse ASQL query starting with FROM.

        1. Parse FROM clause
        2. Build SELECT * FROM table
        3. Apply transforms in sequence

        `stashed` holds the CTEs of the pipeline before this one (`... stash
        as x from x ...`): this one starts with them, so its steps can read
        them and name their own stages apart from them. `before` is that
        pipeline.
        """
        start_index = self._index

        # Check for WITH first (CTEs from stash as)
        with_ = self._parse_with()
        written_with = with_.copy() if with_ else None

        # Parse FROM clause
        self._one_pivot = True
        try:
            from_ = self._parse_from()
        finally:
            self._one_pivot = False
        if not from_:
            # Not a FROM-first ASQL query; let the base parser handle it via _parse_statement fallback.
            self._retreat(start_index)
            return None

        # Build initial SELECT * FROM table
        query: exp.Query = select_all(from_.this)

        # Transfer comments from FROM clause to SELECT (preserves leading comments)
        if from_.comments:
            query.comments = from_.comments

        if stashed is not None:
            with_ = staging.merged_with(stashed, with_) if with_ else stashed
        if with_:
            query.set("with_", with_)

        query = self._parse_steps(query, with_=written_with, before=before)

        following = self._parse_pipeline_after_stash(
            query, nested=nested, parse_set_operation=parse_set_operation
        )
        if following is not None:
            query = following
            parse_set_operation = False  # read by the pipeline that followed
        if following is not None:
            return query

        # Handle set operations (UNION, INTERSECT, EXCEPT)
        if parse_set_operation:
            query = t.cast(exp.Query, self._parse_set_operations(query))

        return query

    def _parse_ordered(
        self, parse_method: t.Callable[..., t.Any] | None = None
    ) -> exp.Ordered | None:
        """Override to handle -column for DESC.

        Examples:
            order by -created_at  → ORDER BY created_at DESC
            order by name         → ORDER BY name ASC (default)
        """
        desc = self._match(TokenType.DASH)

        # Call parent implementation
        ordered = super()._parse_ordered(parse_method=parse_method)

        if ordered and desc:
            ordered.set("desc", True)
            explicit = (
                self._index >= 2
                and self._tokens[self._index - 2].text.upper() == "NULLS"
                and self._tokens[self._index - 1].text.upper() in ("FIRST", "LAST")
            )
            if not explicit:
                ordered.set("nulls_first", False)

        return ordered

    def _is_transform_boundary_token(self, token_type: TokenType, text: str) -> bool:
        """Return True if a token can start a new pipeline transform."""
        if token_type == TokenType.IDENTIFIER:
            return False  # a backticked name is never a keyword (`limit`)
        if token_type == TokenType.PIPE_GT:
            return True
        if token_type == TokenType.SEMICOLON:
            return True
        # In SELECT fragments parsed via helper statements (e.g. `SELECT <fragment> FROM _t`),
        # `FROM` must end the projection list. Treat it as a hard boundary at top level.
        if token_type == TokenType.FROM:
            return True
        if token_type in (TokenType.GROUP_BY, TokenType.ORDER_BY):
            return True
        if token_type in (TokenType.UNION, TokenType.INTERSECT):
            return True
        return text.upper() in self.STEPS

    def starts_join_step(self, i: int) -> bool:
        """Return True if tokens at ``i`` open a join step (`& table ...`).

        `&` and `*` are also expression operators, so an operator only starts a
        join when a source follows (a table name or a parenthesized query) and
        that source is itself followed by something a join can be followed by (`on`, `as`, another join
        operator, a transform keyword, or the end of the query). `*` additionally
        has to start a line: `price * qty` is far more common in a filter than a
        cross join, and every documented pipeline puts the step on its own line.
        """
        tokens = self._tokens
        tok = tokens[i]
        if tok.token_type == TokenType.STAR:
            if i == 0 or tok.line == tokens[i - 1].line:
                return False
        elif not (
            tok.token_type in (TokenType.AMP, TokenType.QMARK_AMP)
            or (tok.token_type == TokenType.PLACEHOLDER and tok.text == "?&?")
        ):
            return False

        size = self._tokens_size
        names = (TokenType.VAR, TokenType.IDENTIFIER)
        j = i + 1
        if j >= size:
            return False
        if tokens[j].token_type == TokenType.L_PAREN:
            # A parenthesized source: `& (from c select *) as s on ...`
            if tok.token_type == TokenType.STAR:
                return False
            depth = 0
            while j < size:
                kind = tokens[j].token_type
                depth += (kind == TokenType.L_PAREN) - (kind == TokenType.R_PAREN)
                j += 1
                if depth == 0:
                    break
            if depth:
                return False
        elif tokens[j].token_type in names:
            j += 1
            while (
                j + 1 < size
                and tokens[j].token_type == TokenType.DOT
                and tokens[j + 1].token_type in names
            ):
                j += 2
        else:
            return False
        if j >= size:
            return True
        after = tokens[j]
        return (
            after.token_type in (TokenType.ON, TokenType.ALIAS)
            or self.starts_join_step(j)
            or self._is_transform_boundary_token(after.token_type, after.text)
        )

    def step_end(self, stop_at_join: bool = False) -> int:
        """Find token index where a transform payload should stop.

        With ``stop_at_join``, a join operator that opens a join step also ends
        the payload (a `where` followed by `& table on ...`).
        """
        depth = 0
        i = self._index
        while i < self._tokens_size:
            tok = self._tokens[i]

            if tok.token_type in (
                TokenType.L_PAREN,
                TokenType.L_BRACKET,
                TokenType.L_BRACE,
            ):
                depth += 1
            elif tok.token_type in (
                TokenType.R_PAREN,
                TokenType.R_BRACKET,
                TokenType.R_BRACE,
            ):
                if depth == 0:
                    # Closes the parenthesized pipeline this payload sits in.
                    return i
                depth -= 1

            if (
                depth == 0
                and i != self._index
                and (
                    (
                        self._is_transform_boundary_token(tok.token_type, tok.text)
                        and self._word_may_start_step(i)
                        and not self._is_natural_function_column(i)
                    )
                    or (stop_at_join and self.starts_join_step(i))
                )
            ):
                return i

            i += 1

        return self._tokens_size

    def _asked_at(
        self, i: int, check: t.Callable[[t.Any], bool], step: StepDef
    ) -> bool:
        """`step`'s `guard` or `starts_with` check, asked with the parser
        standing on the token at `i`."""
        index = self._index
        self._retreat(i)
        part = "`guard` check" if check is step.guard else "`starts_with` check"
        try:
            return bool(self.REGISTRY.hook(step).of(part).call(check, self))
        finally:
            self._retreat(index)

    def _word_may_start_step(self, i: int) -> bool:
        """The word at `i` passes its step's `guard`: `rank by x` and `spine
        by x` start a step; `rank()`, `spine(x)` or `rank` as a column do
        not."""
        step = self.STEPS.get(self._tokens[i].text.upper())
        if step is None or step.token is not None or step.guard is None:
            return True
        return self._asked_at(i, step.guard, step)

    def _consume_tokens_until_index(self, end_index: int) -> None:
        """Advance tokens until self._index == end_index."""
        while self._curr and self._index < end_index:
            self._advance()

    def parse_step_expression(self) -> exp.Expr | None:
        """Parse an expression until the next step keyword.

        This enables indentation/newline pipelines without requiring explicit `|`.
        """
        if not self._curr:
            return None

        end_index = self.step_end(stop_at_join=True)
        if self._index >= end_index:
            return None

        boundary = self._tokens[end_index] if end_index < self._tokens_size else None
        if boundary is not None and not self._is_transform_boundary_token(
            boundary.token_type, boundary.text
        ):
            # A join operator (`&`, `*`) would be read as a binary operator of
            # the condition, so the token list is cut there. A step keyword
            # ends the expression by itself, and may also be a column name
            # (`t.sample`), which the expression parser knows and the
            # boundary scan does not.
            condition = self.parse_within(end_index, self._parse_assignment)
        else:
            condition = self._parse_assignment()
        self._reject_leftover_tokens(end_index)
        return condition

    def parse_step_projections(
        self,
    ) -> list[exp.Expr]:
        """Parse SELECT projections until the next transform keyword."""
        if not self._curr:
            return []

        end_index = self.step_end()
        expressions: list[exp.Expr] = []

        while self._curr and self._index < end_index:
            expression = self._parse_expression()
            if not expression:
                break
            expressions.append(expression)
            if self._index > end_index:
                # The word the scan took for the next step was a column
                # (`max sample, a`): the list ends at the step after it.
                end_index = self._boundary_from_here()

            if not self._match(TokenType.COMMA):
                break
            if (
                self._index == end_index
                and self._curr
                and self._curr.token_type in self.FUNC_TOKENS
                and self._next
                and self._next.token_type == TokenType.L_PAREN
            ):
                # `select a, left(name, 2)`: after a comma, a step word
                # followed by `(` is a function call, not the next step.
                end_index = self.step_end()
            if not self._curr or self._index >= end_index:
                staging.trailing_comma(self)

        self._reject_leftover_tokens(end_index)
        return expressions

    def _boundary_from_here(self) -> int:
        """The index of the next step, which may be the current token."""
        if self._index >= self._tokens_size:
            return self._index
        current = self._tokens[self._index]
        if self._is_transform_boundary_token(
            current.token_type, current.text
        ) and self._word_may_start_step(self._index):
            return self._index
        return self.step_end()

    def _reject_leftover_tokens(self, end_index: int) -> None:
        """Raise if a payload parse stopped before the next pipeline step.

        Skipping the rest used to turn `where x = 1 foo bar` into `where x = 1`
        and `select a, , b` into `select a`: typos and unsupported syntax
        silently changed the query.
        """
        if self._curr and self._index < end_index:
            self.unexpected("a comma, an operator or the next pipeline step")

    def parse_operand(self, tokens: list[Token], text: str) -> exp.Expr | None:
        """`text` (as `tokens`) read as one operand of a step: an expression,
        a table with its alias, or SQL's own `PIVOT(...)`. When it is none
        of them, or anything follows it (another item, the next step,
        another statement), the error of reading it as an expression is
        raised; None for no tokens at all."""
        readings: tuple[t.Callable[[Parser], exp.Expr | None], ...] = (
            lambda p: p._parse_expression(),
            lambda p: p._parse_table(),
            lambda p: p._parse_pivot(),
        )
        refused: Exception | None = None
        for read in readings:
            try:
                trees = self._parse(read, tokens, text)
            except (SqlglotError, ASQLError) as error:
                refused = refused or error
                continue
            if len(trees) == 1 and trees[0] is not None:
                return trees[0]
        if refused is not None:
            raise refused
        return None

    def _parse_table(
        self,
        schema: bool = False,
        joins: bool = False,
        alias_tokens: t.Collection[TokenType] | None = None,
        parse_bracket: bool = False,
        is_db_reference: bool = False,
        parse_partition: bool = False,
        consume_pipe: bool = False,
    ) -> exp.Expr | None:
        """Override to support `FROM <table> explode <expr> as <alias>` in
        SELECT-first queries, where `explode` has to be understood at the
        table-expression level (like PIVOT/UNPIVOT).
        """
        table_expr = super()._parse_table(
            schema=schema,
            joins=joins,
            alias_tokens=alias_tokens,
            parse_bracket=parse_bracket,
            is_db_reference=is_db_reference,
            parse_partition=parse_partition,
            consume_pipe=consume_pipe,
        )
        if not table_expr:
            return table_expr

        # Handle: FROM posts explode tags as tag. Only a source that prints
        # its joins takes one: after `cross join unnest(a) as x` the word is
        # left for the `explode` step (an UNNEST would drop the join).
        if "joins" in table_expr.arg_types and self._match_text_seq("EXPLODE"):
            array_expr = self._parse_unary()
            if not array_expr:
                self.raise_coded(
                    dx.MISSING_EXPRESSION, what="an expression", after="explode"
                )

            if not self._match(TokenType.ALIAS):  # AS
                self.raise_coded(
                    dx.MISSING_KEYWORD, keyword="as", after="`explode <expression>`"
                )

            alias = self._parse_id_var()
            if alias is None:
                self.raise_coded(
                    dx.MISSING_NAME, what="an alias name", after="explode ... as"
                )

            unnest = exp.Unnest(
                expressions=[array_expr],
                alias=exp.TableAlias(
                    this=alias.copy(),
                    columns=[alias.copy()],
                ),
            )
            join = exp.Join(this=unnest, kind="CROSS")
            table_expr.append("joins", join)

        return table_expr

    def _parse_pipeline_after_stash(
        self,
        query: exp.Query,
        nested: bool = False,
        parse_set_operation: bool = True,
    ) -> exp.Query | None:
        """The pipeline a fresh `from` starts after `stash as x` (spec §11.2).

        It can read x: the stashed CTEs are carried over to it. None when the
        query does not end in a stash followed by `from`.
        """
        pipeline = query.meta.get(PIPELINE_META)
        if not (
            pipeline is not None
            and pipeline.stashed
            and self._curr
            and self._curr.token_type == TokenType.FROM
        ):
            return None
        # The pipeline that ends here is found at its `stash as`.
        stash = query.args["with_"].expressions[-1]
        stash.meta[PIPELINE_META] = query.meta.pop(PIPELINE_META, None)
        next_query = self._parse_query(
            nested=nested,
            parse_set_operation=parse_set_operation,
            stashed=query.args["with_"],
            before=pipeline,
        )
        if next_query is None:
            self.raise_coded(
                dx.MISSING_EXPRESSION, what="a pipeline", after="stash as <name>"
            )
        return next_query

    def _build_operator(
        self, operator: OperatorDef, operands: tuple[exp.Expr, ...]
    ) -> exp.Expr:
        built: t.Any
        try:
            if not operator.targets:
                built = operator.build(*operands)
            else:
                built = building(
                    operator.position,
                    operator.spelling,
                    operands,
                    lambda: operator.build(*operands),
                )
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            self.REGISTRY.hook(operator).fail(error)
        if not isinstance(built, exp.Expr):
            self.REGISTRY.hook(operator).expression(built)
        checked: exp.Expr = built
        return checked

    def _parse_comparison(self, this: exp.Expr | None = None) -> exp.Expr | None:
        """Comparison level, with the registered infix word operators
        (`name contains 'x'`, `name starts with 'J'`, ...)."""
        index = self._index
        left = this or self._parse_range()

        if left and self._curr and self._curr.token_type == TokenType.VAR:
            for operator in self.INFIX_OPERATORS:
                if not self._match_text_seq(*operator.words):
                    continue
                right = self._parse_range()
                if right is None:
                    self.raise_coded(
                        dx.MISSING_EXPRESSION,
                        what="an expression",
                        after=operator.spelling,
                    )
                built = self._build_operator(operator, (left, right))
                return remember(built, "infix", operator.spelling, (left, right))

        # The operand already read is handed on, not parsed again: read twice
        # here, an expression nested n calls deep would be parsed 2**n times.
        if left is None:
            self._retreat(index)
        return super()._parse_comparison(left)

    def _parse_unary(self) -> exp.Expr | None:
        """Unary level, with what the registry adds there: prefix word
        operators (`day of week col`), spoken functions (`days since col`)
        and natural functions (`sum amount`)."""
        start_index = self._index
        for attempt in (
            self._parse_prefix_operator,
            self._parse_spoken_function,
            self._parse_natural_function,
        ):
            parsed = attempt(start_index)
            if parsed is not None:
                return parsed
        return super()._parse_unary()

    def _parse_prefix_operator(self, start_index: int) -> exp.Expr | None:
        """The registered prefix word operators (`day of week col`)."""
        for operator in self.PREFIX_OPERATORS:
            if self._match_text_seq(*operator.words):
                argument = self._parse_column()
                if not argument:
                    self.raise_coded(
                        dx.MISSING_EXPRESSION,
                        what="an expression",
                        after=operator.spelling,
                    )
                built = self._build_operator(operator, (argument,))
                return remember(built, "prefix", operator.spelling, (argument,))

        self._retreat(start_index)
        return None

    def _parse_spoken_function(
        self,
        start_index: int,
    ) -> exp.Expr | None:
        """A spoken function: `days since col` for `days_since(col)`."""
        for words, build in self.SPOKEN_FUNCTIONS.items():
            if not self._match_text_seq(*words):
                continue
            column_expr = self._parse_column()
            if column_expr:
                return self._call_builder(build, [column_expr])
            self._retreat(start_index)
        return None

    # Words that may follow a natural function's name without being its argument.
    _NOT_AN_ARGUMENT = frozenset(
        {
            "and",
            "as",
            "by",
            "false",
            "from",
            "group",
            "in",
            "is",
            "join",
            "limit",
            "not",
            "null",
            "on",
            "or",
            "order",
            "true",
            "where",
        }
    )

    def _parse_natural_function(self, start_index: int) -> exp.Expr | None:
        """A natural function: `sum amount` / `sum of amount` for `sum(amount)`."""
        if not (self._curr and self._curr.token_type == TokenType.VAR):
            return None
        build = self.NATURAL_FUNCTIONS.get(self._curr.text.upper())
        if not build:
            return None
        function = self._curr
        self._advance()

        of = bool(self._curr and self._curr.text.lower() == "of")
        if of:
            self._advance()

        if self._is_natural_argument(function, of):
            column_expr = self._parse_column()
            if column_expr:
                return self._call_builder(build, [column_expr])
        self._retreat(start_index)
        return None

    def _is_natural_argument(self, function: Token, of: bool) -> bool:
        """The word after a paren-free function's name is its argument.

        A step word is one too (`max sample`, `month extend`: columns may be
        named so) unless a step starts there: `order by month` and then
        `extend revenue * 2 as doubled` is the column `month` and a step.
        `nulls first` / `nulls last` is how the column before it is sorted:
        `order by month nulls last` is the column `month`.
        """
        token = self._curr
        if not token or token.token_type in (TokenType.IDENTIFIER, TokenType.STRING):
            return False
        word = token.text.upper()
        if (
            word == "NULLS"
            and not of
            and self._next
            and self._next.token_type != TokenType.IDENTIFIER
            and self._next.text.upper() in ("FIRST", "LAST")
        ):
            return False
        if word not in self.WORD_STEPS:
            return (
                token.token_type == TokenType.VAR
                and token.text.lower() not in self._NOT_AN_ARGUMENT
            )
        if not self.word_starts_step(self._index):
            return True
        # `stash as v` after a function word reads as its column and alias.
        starts = self.STEPS[word].starts_with
        aliases = isinstance(starts, tuple) and starts[:1] == ("AS",)
        if (
            aliases
            and not of
            and not self.in_aggregate_block
            and not self._paren_depth_at(self._index)
        ):
            # `max stash as v`: `max(stash)` with an alias, or the column
            # `max` and then `stash as v`. Both are queries.
            raise self.coded_error(
                dx.STEP_WORD_OR_COLUMN,
                token=token,
                function=function.text,
                word=token.text,
            )
        # `sum of` has to have an argument, and no step starts inside a block.
        return of or aliases

    def _paren_depth_at(self, index: int) -> int:
        """How many parentheses are open before the token at `index`."""
        depth = 0
        for token in self._tokens[:index]:
            if token.token_type == TokenType.L_PAREN:
                depth += 1
            elif token.token_type == TokenType.R_PAREN:
                depth -= 1
        return depth

    # What a step starts with when its registration does not say
    # (`StepDef.starts_with`): the start of an operand
    # (`extend total * 2 as double`, `per customer_id ...`).
    _OPERAND_START = frozenset(
        {
            TokenType.VAR,
            TokenType.IDENTIFIER,
            TokenType.NUMBER,
            TokenType.STRING,
            TokenType.L_PAREN,
        }
    )

    def word_starts_step(self, i: int) -> bool:
        """The step word at `i` is followed by what its step starts with, so
        it is the step and not a column of that name."""
        tokens = self._tokens
        step = self.STEPS.get(tokens[i].text.upper())
        starts = step.starts_with if step is not None else None
        if step is not None and step.token is None and step.guard is not None:
            if not self._asked_at(i, step.guard, step):
                return False
            if starts is None:
                return True
        if isinstance(starts, tuple):
            following = tokens[i + 1 : i + 1 + len(starts)]
            return tuple(token.text.upper() for token in following) == starts
        if step is not None and starts is not None:
            return self._asked_at(i, starts, step)
        if i + 1 >= len(tokens):
            return False
        after = tokens[i + 1]
        if after.token_type not in self._OPERAND_START:
            return False
        if after.token_type == TokenType.L_PAREN:
            # `group by month extend (sum(x) as s)`: a parenthesis that ends
            # the step is its aggregate block; `extend (a + b) as c` goes on.
            return not self.parenthesis_ends_step(i + 1)
        if after.token_type != TokenType.VAR:
            return True
        text = after.text.upper()
        if text.lower() in self._NOT_AN_ARGUMENT or any(
            text == operator.words[0] for operator in self.INFIX_OPERATORS
        ):
            return False
        # `max extend rename a as b`: the word after is itself a step.
        return not (text in self.WORD_STEPS and self.word_starts_step(i + 1))

    def parenthesis_ends_step(self, opening: int) -> bool:
        """After the `)` that closes the `(` at `opening` comes the next step,
        a closing parenthesis or the end of the query."""
        tokens, depth = self._tokens, 0
        for i in range(opening, len(tokens)):
            kind = tokens[i].token_type
            depth += (kind == TokenType.L_PAREN) - (kind == TokenType.R_PAREN)
            if depth == 0:
                if i + 1 >= len(tokens):
                    return True
                following = tokens[i + 1]
                return (
                    following.token_type == TokenType.R_PAREN
                    or self._is_transform_boundary_token(
                        following.token_type, following.text
                    )
                )
        return False

    def _is_natural_function_column(self, i: int) -> bool:
        """The step word at `i` follows a paren-free function's name and no
        step starts there, so it is that function's column (`max sample`)."""
        tokens = self._tokens
        name = i - 1
        if name > self._index and tokens[name].text.lower() == "of":
            name -= 1
        return (
            name >= self._index
            and tokens[name].token_type == TokenType.VAR
            and tokens[name].text.upper() in self.NATURAL_FUNCTIONS
            and tokens[i].text.upper() in self.WORD_STEPS
            and not self.word_starts_step(i)
        )

    def _call_builder(
        self, build: t.Callable[..., exp.Expr], args: list[exp.Expr]
    ) -> exp.Expr:
        """Call a function builder the way sqlglot does for `name(args)`."""
        built = (
            build(args, dialect=self.dialect) if takes_dialect(build) else build(args)
        )
        built.meta.pop(ARGUMENTS_CHECKED_META, None)
        return built


# On a parser method: it returns an expression or nothing, so a layer
# around it does too.
_PARSES_EXPRESSION = "_asql_parses_expression"


def _parses_expression(method: t.Callable[..., t.Any]) -> bool:
    """Whether a parser method is annotated as returning an expression or
    None (`exp.Expr | None`, `exp.Pivot | None`), and nothing else (a list,
    a bool, a token)."""
    marked = getattr(method, _PARSES_EXPRESSION, None)
    if marked is not None:
        return bool(marked)
    returns = getattr(method, "__annotations__", {}).get("return")
    if not isinstance(returns, str):
        return False
    options = [option.strip() for option in returns.split("|")]
    return all(
        option == "None" or re.fullmatch(r"exp\.\w+", option) for option in options
    )


def _layer(
    fn: t.Callable[..., t.Any], inner: t.Callable[..., t.Any], hook: Hook
) -> t.Any:
    """`fn` as a method wrapping `inner` (see `asql.core.hooks.SyntaxDef`),
    called as a hook is (`asql.core.checked`).

    A layer is on the stack for everything `parse_next()` reads, so an
    exception that came up through the method it is around is not its own:
    that one is left as it is, for the hook that raised it to have named.
    """
    checks_result = _parses_expression(inner)
    below = getattr(inner, "__code__", None)

    def method(self: ASQLParser, *args: t.Any, **kwargs: t.Any) -> t.Any:
        try:
            result = fn(self, functools.partial(inner, self), *args, **kwargs)
        except PASSES_THROUGH:
            raise
        except Exception as error:
            traceback = error.__traceback__
            # The first frame is this one, which has the code of every layer.
            traceback = traceback.tb_next if traceback is not None else None
            while traceback is not None:
                if traceback.tb_frame.f_code is below:
                    raise
                traceback = traceback.tb_next
            hook.fail(error)
        if checks_result and result is not None and not isinstance(result, exp.Expr):
            raise hook.wrong(result, "a sqlglot expression or None")
        return result

    method.__name__ = getattr(inner, "__name__", fn.__name__)
    method.__doc__ = fn.__doc__
    setattr(method, _PARSES_EXPRESSION, checks_result)
    return method


def bind(
    cls: type[ASQLParser], registry: Registry, beyond: Registry | None = None
) -> None:
    """Fill `cls`'s tables from `registry`.

    Name-keyed tables (functions, steps, operators) are rebuilt whole. Syntax
    layers and raw table entries are applied on top of what `cls` inherits,
    so for a subclass only those of the plugins `beyond` lacks are added;
    a raw entry on a table rebuilt here is applied whoever registered it,
    since the rebuilding dropped it.
    """
    cls.REGISTRY = registry
    rebuilt: dict[str, t.Any] = {
        "FUNCTIONS": {**Parser.FUNCTIONS, **registry.function_builders()},
        "FUNCTION_PARSERS": {**Parser.FUNCTION_PARSERS, **registry.function_parsers()},
        "NATURAL_FUNCTIONS": registry.natural_functions(),
        "SPOKEN_FUNCTIONS": registry.spoken_functions(),
        "AGGREGATE_FUNCTIONS": registry.aggregate_functions(),
        "STEPS": registry.steps,
        "TOKEN_STEPS": registry.token_steps(),
        "WORD_STEPS": registry.word_steps(),
        "RESERVED_STEP_WORDS": registry.reserved_step_words(),
        "TRAILING_STEPS": registry.trailing_steps(),
        "INFIX_OPERATORS": registry.operators_at("infix"),
        "PREFIX_OPERATORS": registry.operators_at("prefix"),
    }
    for name, value in rebuilt.items():
        setattr(cls, name, value)

    added = {id(entry) for entry in registry.table_entries(beyond)}
    tables: dict[str, dict[t.Any, t.Any]] = {}
    for entry in registry.table_entries():
        if id(entry) not in added and entry.table not in rebuilt:
            continue  # inherited with the table
        if not isinstance(getattr(cls, entry.table, None), dict):
            raise ValueError(f"the parser has no table {entry.table!r}")
        table = tables.setdefault(entry.table, dict(getattr(cls, entry.table)))
        if entry.value is REMOVE:
            table.pop(entry.key, None)
        else:
            table[entry.key] = entry.value
    for name, table in tables.items():
        setattr(cls, name, table)

    for layer in registry.syntax_layers(beyond):
        inner = getattr(cls, layer.method, None)
        if not callable(inner):
            raise ValueError(f"the parser has no method {layer.method!r}")
        setattr(cls, layer.method, _layer(layer.fn, inner, registry.hook(layer)))
