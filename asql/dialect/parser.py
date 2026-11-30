"""The ASQL parser: the FROM-first pipeline, on top of sqlglot's SQL parser.

What this class keeps for itself is the pipeline skeleton:

- starting a query at `from` and telling where one step ends and the next
  begins;
- staging: closing the query so far into a CTE when the next step has to
  read its output (`_apply_pipeline_transform`, `_build_pipe_cte`);
- the clauses whose parsing depends on that lookahead: `group by` with its
  aggregate block, joins and their operators, `stash`, set operations;
- `def` and `SET` statements;
- the dispatchers that consult the registry at each precedence level.

Everything with a name comes from the registry (`asql/stdlib/`): functions,
steps, word operators. Token-shaped expression syntax is layered onto this
class from `asql/stdlib/syntax.py`. `_bind`, at the bottom, is where the
registry is read.
"""

# mypy: disable-error-code="no-untyped-call"
# This file subclasses sqlglot.Parser and calls its private _match* methods
# throughout.  sqlglot ships py.typed but those internal methods carry no return
# annotations, so every inherited call would fire no-untyped-call.

from __future__ import annotations

import functools
import typing as t

from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokens import Token, TokenType

from asql.core import REMOVE, Context, Registry, macros
from asql.core.hooks import OperatorDef, StepDef, takes_dialect
from asql.core.passes import run_passes
from asql.core.provenance import DEFINITIONS_META, remember, remember_call
from asql.dialect.staging import (
    AUTO_CTE_RE,
    GROUP_STAGE,
    STASHED,
    is_plain_star_projection,
    select_all,
    unwrap_spine,
)
from asql.errors import ASQLCompilationError
from asql.expressions import Definition
from asql.stdlib import REGISTRY

# The tables a `def` adds to, shadowed per parser instance.
_DEFINITION_TABLES = ("FUNCTIONS", "STEPS", "WORD_STEPS", "RESERVED_STEP_WORDS")


class ASQLParser(Parser):
    """ASQL Parser that reads settings from dialect.settings.

    Settings are passed via the ASQL dialect constructor:
        asql = ASQL(extend_dialect="postgres", auto_spine=False)
        sqlglot.transpile(query, read=asql, write="postgres")

    Or via inline SET statements in the query:
        SET extend_dialect = 'postgres';
        SET auto_spine = false;
        from orders group by month(date)
    """

    # The plugin set this parser reads its tables from. A parser built for a
    # user's plugins is a subclass with another registry.
    REGISTRY: t.ClassVar[Registry]

    def _get_setting(self, name: str, default: t.Any = None) -> t.Any:
        """Get a setting from dialect.settings with fallback to default."""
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

    def parse(self, raw_tokens: list[Token], sql: str) -> list[exp.Expr | None]:
        """Parse tokens and apply ASQL transforms.

        This overrides the base parse() to:
        1. Run the parse-stage passes on each statement
        2. Drop SET and `def` statements from the result (ASQL config, not SQL)
        """
        self._ensure_shared_definitions()
        statements = super().parse(raw_tokens, sql)

        # Process statements: extract SETs, apply transforms
        result: list[exp.Expr | None] = []
        for stmt in statements:
            if stmt is None:
                result.append(stmt)
            elif isinstance(stmt, (exp.Set, Definition)):
                # ASQL configuration, already applied while parsing
                # (_parse_statement); neither is SQL to emit.
                pass
            else:
                # Apply ASQL transforms
                transformed = self._apply_asql_transforms(stmt)
                result.append(transformed)

        return result

    def _apply_set_to_dialect(self, set_stmt: exp.Set) -> None:
        """Mutate self.dialect.settings based on SET statement.

        Handles:
            SET extend_dialect = 'postgres'
            SET auto_spine = false
            SET count_alias_prefix = 'num'  → alias_prefixes['count'] = 'num'
            SET count_alias_template = '...' → alias_templates['count'] = '...'

        Validates setting values where applicable.
        """
        for item in set_stmt.expressions:
            if not hasattr(item, "this") or not isinstance(item.this, exp.EQ):
                continue

            eq = item.this
            key = eq.this.sql().lower().strip("\"'`")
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
            else:
                value = value_expr.sql().strip("\"'")

            # Handle special key patterns
            if key == "dialect":
                # "dialect" is an alias for "extend_dialect"
                key = "extend_dialect"

            value = self.normalize_setting(key, value)

            if key.endswith("_alias_prefix"):
                # e.g., count_alias_prefix = 'num' → alias_prefixes['count'] = 'num'
                func_name = key[:-13]  # Remove "_alias_prefix"
                # DEFENSIVE: .copy() prevents mutating SETTING_DEFAULTS shared dict
                prefixes = self._get_setting("alias_prefixes", {}).copy()
                prefixes[func_name] = str(value)
                self._set_setting("alias_prefixes", prefixes)
            elif key.endswith("_alias_template"):
                # e.g., count_alias_template = '...' → alias_templates['count'] = '...'
                func_name = key[:-15]  # Remove "_alias_template"
                # DEFENSIVE: .copy() prevents mutating SETTING_DEFAULTS shared dict
                templates = self._get_setting("alias_templates", {}).copy()
                templates[func_name] = str(value)
                self._set_setting("alias_templates", templates)
            else:
                # Standard setting
                self._set_setting(key, value)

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
        return super()._parse_table_alias(alias_tokens)

    def _match(
        self,
        token_type: TokenType,
        advance: bool = True,
        expression: exp.Expr | None = None,
    ) -> bool:
        """`<table> * <table>` is ASQL's CROSS JOIN operator.

        SQLGlot's ``_parse_table`` consumes a ``*`` right after a table name as
        Postgres's no-op wildcard suffix. Refusing a star that a bare name
        follows leaves it for the join parser; no other sqlglot ``_match(STAR)``
        site (``SELECT *`` and ``a * b`` go through ``_match_set``) can see
        that token pair. ASQL's own ``#*`` shorthand steps past its star with
        ``_advance_past_count_star`` so an implicit alias after it is not
        mistaken for a joined table.
        """
        if (
            token_type == TokenType.STAR
            and self._curr.token_type == TokenType.STAR
            and self._next.token_type == TokenType.VAR
        ):
            return False
        return super()._match(token_type, advance, expression)

    def _advance_past_count_star(self) -> bool:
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
        aliased = super()._parse_alias(this, explicit=explicit)
        if explicit_as and aliased is this:
            self.raise_error("Expected a name after `as`")
        return aliased

    @staticmethod
    def _apply_star_column_override(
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

        except_names: list[str] = []
        for select_expression in select_expressions:
            alias = select_expression.alias
            if not alias:
                continue
            if source_columns is not None:
                overrides = alias in source_columns
            else:
                # Columns unknown: `upper(name) as name` reads the column it
                # replaces; `1 as flag` adds one (excluding a column that does
                # not exist is an error on every engine).
                overrides = any(
                    column.name == alias and not column.table
                    for column in select_expression.find_all(exp.Column)
                )
            if overrides:
                except_names.append(alias)

        if not except_names:
            return

        star_expr.set(
            "except_",
            [exp.Column(this=exp.to_identifier(name)) for name in except_names],
        )

    def parse_set_operation(
        self, this: exp.Expr | None, consume_pipe: bool = False
    ) -> exp.Expr | None:
        """Override to support ASQL FROM-first queries on the RHS of set operations.

        SQLGlot's default implementation parses the RHS via `_parse_select`, which requires
        SELECT-first SQL. ASQL also allows:

            from a select x
            union all
            from b select x

        so we fall back to parsing the RHS via our FROM-first `_parse_query`.
        """
        start = self._index
        _, side_token, kind_token = self._parse_join_parts()

        side = side_token.text if side_token else None
        kind = kind_token.text if kind_token else None

        if not self._match_set(self.SET_OPERATIONS):
            self._retreat(start)
            return None

        assert self._prev is not None  # _match_set advanced past the matched token
        token_type = self._prev.token_type

        if token_type == TokenType.UNION:
            operation: type[exp.SetOperation] = exp.Union
        elif token_type == TokenType.EXCEPT:
            operation = exp.Except
        else:
            operation = exp.Intersect

        comments = self._prev.comments

        if self._match(TokenType.DISTINCT):
            distinct: bool | None = True
        elif self._match(TokenType.ALL):
            distinct = False
        else:
            distinct = self.dialect.SET_OP_DISTINCT_BY_DEFAULT[operation]
            if distinct is None:
                self.raise_error(f"Expected DISTINCT or ALL for {operation.__name__}")

        by_name = self._match_text_seq("BY", "NAME") or self._match_text_seq(
            "STRICT", "CORRESPONDING"
        )
        if self._match_text_seq("CORRESPONDING"):
            by_name = True
            if not side and not kind:
                kind = "INNER"

        on_column_list = None
        if by_name and self._match_texts(("ON", "BY")):
            on_column_list = self._parse_wrapped_csv(self._parse_column)

        rhs_index = self._index
        expression = self._try_parse(
            lambda: Parser._parse_select(
                self, nested=True, parse_set_operation=False, consume_pipe=consume_pipe
            )
        )
        if not expression:
            self._retreat(rhs_index)
            expression = self._parse_query(nested=True, parse_set_operation=False)
        if not expression:
            self.raise_error(f"Expected a query after {operation.__name__.upper()}")

        return self.expression(
            operation(
                this=this,
                distinct=distinct,
                by_name=by_name,
                expression=expression,
                side=side,
                kind=kind,
                on=on_column_list,
            ),
            comments=comments,
        )

    # Override PIPE_SYNTAX_TRANSFORM_PARSERS to add GROUP BY support
    # This extends SQLGlot's BigQuery-style pipe syntax
    # Handler signature: (parser, pipeline query) -> transformed query, or None to
    # fall through. The query is a Select at runtime but typed exp.Query throughout
    # this module, so the second parameter stays untyped to bridge the two.
    PIPE_SYNTAX_TRANSFORM_PARSERS: t.ClassVar[
        dict[str, t.Callable[[ASQLParser, t.Any], exp.Query | None]]
    ] = {
        **Parser.PIPE_SYNTAX_TRANSFORM_PARSERS,
        "GROUP BY": lambda self, query: self._parse_asql_pipe_group_by(query),
        "HAVING": lambda self, query: query.having(
            self._parse_assignment(), copy=False
        ),
        "QUALIFY": lambda self, query: query.qualify(
            self._parse_assignment(), copy=False
        ),
    }

    # ------------------------------------------------------------------
    # Tables read from the registry (filled in by `_bind`, below the class)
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

    @classmethod
    def for_registry(cls, registry: Registry) -> type[ASQLParser]:
        """A parser class whose tables are read from `registry`."""
        if registry is cls.REGISTRY:
            return cls
        extended = type(cls.__name__, (cls,), {})
        _bind(extended, registry, beyond=cls.REGISTRY)
        return extended

    # True while the items of `group by k ( ... )` / `spine by k ( ... )` are
    # parsed: there `first(x order by k)` is an aggregate, not a window.
    _in_aggregate_block = False

    def _parse_aggregate_block_items(self) -> list[exp.Expr]:
        self._in_aggregate_block = True
        try:
            return self._parse_csv(self._parse_expression)
        finally:
            self._in_aggregate_block = False

    def _ordered_pick(
        self,
        value: exp.Expr | None,
        order_expressions: t.Sequence[exp.Expr],
        last: bool,
    ) -> exp.Expr | None:
        """ARG_MIN/ARG_MAX for a single-key ordering inside an aggregate block."""
        if value is None or not self._in_aggregate_block or len(order_expressions) != 1:
            return None
        ordered = order_expressions[0]
        if not isinstance(ordered, exp.Ordered):
            return None
        descending = bool(ordered.args.get("desc")) != last
        picker = exp.ArgMax if descending else exp.ArgMin
        return picker(this=value, expression=ordered.this)

    def _match_transform(self) -> str | None:
        """Consume a step keyword and return the step's name, else None."""
        if self._curr and self._curr.token_type in self.TOKEN_STEPS:
            step = self.TOKEN_STEPS[self._curr.token_type]
            # A token that also has another meaning (`*`, `?`) starts the step
            # only where the step says so.
            if step.guard is not None and not step.guard(self):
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
            self._parse_definition()
            self._chunk_has_definition = True
        if self._chunk_has_definition and not self._curr:
            return Definition()  # nothing but `def` lines up to the `;`
        statement = self._parse_statement_unvalidated()
        if isinstance(statement, exp.Set):
            # Applied as soon as it is read, so it governs the parsing of the
            # statements after it and not only the passes run on them.
            self._apply_set_to_dialect(statement)
        elif statement is not None:
            self._reject_aggregates_in_group_by(statement)
            if self._definitions:
                statement.meta[DEFINITIONS_META] = list(self._definitions)
        return statement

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
        self.__dict__.update(type(self)._shared_definitions or {})
        self._definitions: list[str] = []
        self._chunk_has_definition = False

    # Tables as left by the plugins' `def` blocks (Plugin.define), parsed once
    # per parser class; None until then.
    _shared_definitions: t.ClassVar[dict[str, t.Any] | None] = None

    def _ensure_shared_definitions(self) -> None:
        """Parse the registry's `def` blocks, once, and keep the function and
        step tables they produce for every later parse."""
        cls = type(self)
        if cls._shared_definitions is not None:
            return
        cls._shared_definitions = {}
        loader = cls(dialect=self.dialect)
        for plugin_name, source in self.REGISTRY.definitions():
            try:
                statements = Parser.parse(loader, self.dialect.tokenize(source), source)
            except Exception:
                cls._shared_definitions = None
                raise
            if not all(isinstance(s, Definition) for s in statements):
                cls._shared_definitions = None
                raise ValueError(
                    f"plugin {plugin_name!r}: a definitions block may hold only "
                    "`def` statements"
                )
            # Carry what was defined into the next block.
            cls._shared_definitions = {
                table: loader.__dict__[table]
                for table in _DEFINITION_TABLES
                if table in loader.__dict__
            }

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
                self.raise_error(f"def {name}: expected a parameter name")
            assert self._curr is not None
            params.append(self._curr.text)
            self._advance()
            if not self._match(TokenType.COMMA) and not (
                self._curr and self._curr.token_type == TokenType.R_PAREN
            ):
                self.raise_error(f"def {name}: expected , or ) in the parameter list")
        if not self._match(TokenType.EQ):
            self.raise_error(f"def {name}: expected = after the parameter list")

        upper = name.upper()
        # A def may stand in for a plain SQL function (`safe_divide` exists on
        # BigQuery only), but not for one of ASQL's own or an earlier def.
        if (
            upper in self.REGISTRY.functions
            or "FUNCTIONS" in self.__dict__
            and (self.FUNCTIONS.get(upper) is not type(self).FUNCTIONS.get(upper))
        ):
            raise ASQLCompilationError(
                f"def {name}: `{name}` is already defined; choose another name"
            )
        try:
            macros.check_params(name, params)
        except ValueError as error:
            raise ASQLCompilationError(f"def {error}") from error

        if self._starts_step_body():
            self._define_step(name, params)
            self._definitions.append(self.sql[start.start : self._prev.end + 1])
            return

        body = self._parse_assignment()
        if body is None:
            self.raise_error(f"def {name}: expected an expression after =")
        assert body is not None
        for node in body.walk():
            # The name is not defined yet, so a self-call parsed as unknown.
            if isinstance(node, exp.Anonymous) and node.name.upper() == upper:
                raise ASQLCompilationError(
                    f"def {name}: a definition cannot call itself"
                )

        def build(args: list[t.Any]) -> exp.Expr:
            return remember_call(name, args, macros.expand(name, params, body, args))

        self.FUNCTIONS = {**self.FUNCTIONS, upper: build}  # type: ignore[misc]
        assert self._prev is not None
        self._definitions.append(self.sql[start.start : self._prev.end + 1])

    def _starts_step_body(self) -> bool:
        """After `def name(...) =`: the body is pipeline steps, not an
        expression. A step keyword followed by `(` is a function call
        (`left(s, 2)`, `rank()`)."""
        current, following = self._curr, self._next
        if not current or (following and following.token_type == TokenType.L_PAREN):
            return False
        step = self.TOKEN_STEPS.get(current.token_type)
        if step is not None:
            return step.guard is None
        return (
            current.token_type == TokenType.VAR
            and current.text.upper() in self.WORD_STEPS
        )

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
                token.token_type in (TokenType.FROM, TokenType.WITH)
                or (
                    token.token_type == TokenType.VAR
                    and token.text.upper() == "DEF"
                    and index + 2 < self._tokens_size
                    and self._tokens[index + 2].token_type == TokenType.L_PAREN
                )
            ):
                return index
        return self._tokens_size

    def _define_step(self, name: str, params: list[str]) -> None:
        """Register `def name(params) = <steps>` as a pipeline step for this
        parse. A use, `name(args)`, is replaced in the token stream by the
        body with the arguments in place (see `asql.core.macros`), and the
        steps are then parsed as if written there."""
        upper = name.upper()
        if upper in self.STEPS:
            raise ASQLCompilationError(
                f"def {name}: `{name}` is already a pipeline step; choose another name"
            )
        end = self._step_body_end()
        body = list(self._tokens[self._index : end])
        if any(
            token.token_type != TokenType.STRING and token.text.upper() == upper
            for token in body
        ):
            raise ASQLCompilationError(f"def {name}: a definition cannot call itself")
        self._advance(end - self._index)

        def expand(parser: ASQLParser, query: exp.Query) -> exp.Query:
            if not parser._match(TokenType.L_PAREN):
                parser.raise_error(f"Expected ( after the step `{name}`")
            first = parser._index
            depth, last = 1, first
            while last < parser._tokens_size and depth:
                kind = parser._tokens[last].token_type
                depth += (kind in macros._OPEN) - (kind in macros._CLOSE)
                last += 1
            if depth:
                parser.raise_error(f"Expected ) to close {name}(...)")
            args = macros.split_arguments(parser._tokens[first : last - 1])
            expanded = macros.substitute_tokens(name, params, body, args)
            # Replace `name ( args )` with the body and resume at its start.
            call = first - 2
            parser._tokens[call:last] = expanded
            parser._tokens_size = len(parser._tokens)
            parser._index = call - 1
            parser._advance()
            return query

        # The call itself changes nothing; the steps it expands to stage
        # themselves against the query.
        step = StepDef(
            keyword=upper, parse=expand, reads_output=False, after_limit=True
        )
        self.STEPS = {**self.STEPS, upper: step}  # type: ignore[misc]
        self.WORD_STEPS = self.WORD_STEPS | {upper}  # type: ignore[misc]
        self.RESERVED_STEP_WORDS = self.RESERVED_STEP_WORDS | {upper}  # type: ignore[misc]

    def _reject_aggregates_in_group_by(self, statement: exp.Expr) -> None:
        """Reject aggregate functions inside GROUP BY expressions.

        No SQL dialect allows aggregates in GROUP BY, so this only fires on the
        SELECT-first misparse of an ASQL aggregate block: `select * from orders
        group by region ( sum(amount) as rev )` parses as the function call
        REGION(SUM(amount) AS rev) and would silently emit wrong SQL.
        """
        for group in statement.find_all(exp.Group):
            for group_expr in group.expressions:
                # Prune at subquery roots: a scalar subquery in GROUP BY may
                # legitimately contain an aggregate — only the group key's own
                # expression is checked.
                key_expr: exp.Expr = group_expr
                for node in key_expr.walk(prune=lambda n: isinstance(n, exp.Select)):
                    if isinstance(node, exp.AggFunc):
                        self.raise_error(
                            "aggregates are not allowed inside GROUP BY — this "
                            "looks like an ASQL aggregate block after a SELECT "
                            "query. Either start the query with `from` to use "
                            "pipe syntax (from orders group by region ( "
                            "sum(amount) as rev )), or write standard SQL with "
                            "aggregates in the SELECT list and plain keys in "
                            "GROUP BY"
                        )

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

    def _parse_sql_then_steps(self, step_index: int) -> exp.Expr | None:
        """Parse the SQL query ending before `step_index`, then the steps after it.

        The SQL part is parsed by this parser with the token list cut short at
        the first step, so definitions, settings and plugins apply to it as
        they do to the rest of the statement.
        """
        size = self._tokens_size
        end = step_index
        if end > self._index and self._tokens[end - 1].token_type == TokenType.COMMA:
            end -= 1  # a trailing comma before the step
        self._tokens_size = end
        self._advance(0)
        try:
            parsed = self._parse_statement_unvalidated()
            if self._curr:
                self.raise_error("Invalid expression / Unexpected token")
        finally:
            self._tokens_size = size
            self._advance(0)
        if not isinstance(parsed, exp.Query):
            self.raise_error("Pipeline steps can only follow a query")
            return parsed
        self._consume_tokens_until_index(step_index)
        query = self._parse_asql_trailing_transforms(parsed)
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
                depth = max(depth - 1, 0)

            if depth == 0:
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

    def _parse_asql_trailing_transforms(self, query: exp.Query) -> exp.Query:
        """Parse ASQL pipeline transforms that appear after an already-parsed query."""
        while True:
            self._match(TokenType.PIPE_GT)

            transform_name = self._match_transform()
            if not transform_name:
                break

            result = self._apply_pipeline_transform(query, transform_name)
            if result is None:
                break
            query = result

        return query

    def _apply_pipeline_transform(
        self, query: exp.Query, transform_name: str
    ) -> exp.Query | None:
        """Run one pipeline step; None means fall-through (e.g. rank() without BY).

        An aggregate block fixes the grouped SELECT's projection, so steps that read
        its output as a table (WHERE, SELECT, EXTEND, joins, windows, ...) first close
        it into a CTE. Steps that act on the grouped SELECT itself (ORDER BY, LIMIT,
        HAVING, ...) stay flat. After a bare `group by k` the next `select` is that
        grouped SELECT's projection; any other reading step has nothing to read yet
        and raises.
        """
        step = self.STEPS[transform_name]
        if query.args.get("group") and step.reads_output:
            stage = query.meta.get(GROUP_STAGE)
            if stage == "bare" and transform_name == "SELECT":
                query.meta[GROUP_STAGE] = "selected"
            elif stage == "bare":
                raise ASQLCompilationError(
                    f"`{transform_name.lower()}` after a bare `group by` has nothing "
                    "to read: add an aggregate block or a select before it"
                )
            else:
                query = self._build_pipe_cte(query, [exp.Star()])
        elif (
            query.args.get("limit") or query.args.get("offset")
        ) and not step.after_limit:
            # `limit 10 where x = 1` filters the ten rows, not the table.
            query = self._build_pipe_cte(query, [exp.Star()])
        elif not is_plain_star_projection(query) and step.reads_output:
            # An earlier select (or except/rename/replace) fixed the
            # projection; this step reads it.
            query = self._build_pipe_cte(query, [exp.Star()])
        return t.cast("exp.Query | None", step.parse(self, query))

    def _parse_wrapped_select(self, table: bool = False) -> exp.Expr | None:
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
            return self._parse_query(
                nested=True, parse_set_operation=parse_set_operation
            )
        return super()._parse_select_query(
            nested=nested,
            table=table,
            parse_subquery_alias=parse_subquery_alias,
            parse_set_operation=parse_set_operation,
        )

    def _parse_query(
        self,
        nested: bool = False,
        parse_set_operation: bool = True,
    ) -> exp.Query | None:
        """Parse ASQL query starting with FROM.

        1. Parse FROM clause
        2. Build SELECT * FROM table
        3. Apply transforms in sequence
        """
        start_index = self._index

        # Check for WITH first (CTEs from stash as)
        with_ = self._parse_with()

        # Parse FROM clause
        from_ = self._parse_from()
        if not from_:
            # Not a FROM-first ASQL query; let the base parser handle it via _parse_statement fallback.
            self._retreat(start_index)
            return None

        # Build initial SELECT * FROM table
        query: exp.Query = select_all(from_.this)

        # Transfer comments from FROM clause to SELECT (preserves leading comments)
        if from_.comments:
            query.comments = from_.comments

        if with_:
            query.set("with_", with_)

        # Apply transforms in sequence
        while True:
            # Skip pipe operators
            self._match(TokenType.PIPE_GT)

            # Check for transform keywords
            transform_name = self._match_transform()
            if not transform_name:
                break

            result = self._apply_pipeline_transform(query, transform_name)
            if result is None:
                return None
            query = result

        following = self._parse_pipeline_after_stash(
            query, nested=nested, parse_set_operation=parse_set_operation
        )
        if following is not None:
            return following

        # Handle set operations (UNION, INTERSECT, EXCEPT)
        if parse_set_operation:
            query = t.cast(exp.Query, self._parse_set_operations(query))

        return query

    def _parse_asql_where(self, query: exp.Query) -> exp.Query:
        """Parse WHERE clause."""
        condition = self._parse_asql_expression_until_transform_boundary()
        if not condition:
            self.raise_error("Missing WHERE condition")
        return query.where(condition, copy=False)

    def _parse_asql_order_by(self, query: exp.Query) -> exp.Query:
        """Parse ORDER BY with ASQL's -column DESC shorthand.

        Note: ORDER BY is tokenized as a single token, so BY is already consumed.
        """
        expressions = self._parse_csv(self._parse_asql_ordered)
        order = self.expression(exp.Order(expressions=expressions))
        return query.order_by(order, copy=False)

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
            ordered.set("nulls_first", False)

        return ordered

    def _parse_asql_ordered(self) -> exp.Ordered | None:
        """Parse ordered expression with -column for DESC (for FROM-first syntax)."""
        return self._parse_ordered()

    def _parse_asql_select(self, query: exp.Query) -> exp.Query:
        """Parse SELECT clause."""
        # Support `select distinct ...` inside ASQL SELECT stage
        if self._match(TokenType.DISTINCT):
            query = self._parse_asql_distinct(query)
        expressions = self._parse_asql_select_expressions_until_transform_boundary()
        if not expressions:
            self.raise_error("Expected at least one expression after `select`")

        self._apply_star_column_override(
            expressions, self._pipe_cte_output_columns(query)
        )

        return query.select(*expressions, append=False, copy=False)

    @staticmethod
    def _pipe_cte_output_columns(query: exp.Query) -> set[str] | None:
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

    def _starts_join_step(self, i: int) -> bool:
        """Return True if tokens at ``i`` open a join step (`& table ...`).

        `&` and `*` are also expression operators, so an operator only starts a
        join when a table reference follows and that reference is itself followed
        by something a join can be followed by (`on`, `as`, another join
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

        j = i + 1
        if j >= len(tokens) or tokens[j].token_type != TokenType.VAR:
            return False
        j += 1
        while (
            j + 1 < len(tokens)
            and tokens[j].token_type == TokenType.DOT
            and tokens[j + 1].token_type == TokenType.VAR
        ):
            j += 2
        if j >= len(tokens):
            return True
        after = tokens[j]
        return (
            after.token_type in (TokenType.ON, TokenType.ALIAS)
            or self._starts_join_step(j)
            or self._is_transform_boundary_token(after.token_type, after.text)
        )

    def _find_transform_boundary_index(self, stop_at_join: bool = False) -> int:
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
                        and self._ranking_keyword_starts_step(i)
                    )
                    or (stop_at_join and self._starts_join_step(i))
                )
            ):
                return i

            i += 1

        return self._tokens_size

    def _ranking_keyword_starts_step(self, i: int) -> bool:
        """`rank by x` / `number by x` / `dense rank by x` start a step; `rank()`
        or `number` as a column inside a projection do not."""
        tokens = self._tokens
        word = tokens[i].text.upper()
        if word not in ("RANK", "NUMBER", "DENSE"):
            return True
        after = i + 2 if word == "DENSE" else i + 1
        if word == "DENSE" and not (
            i + 1 < len(tokens) and tokens[i + 1].text.upper() == "RANK"
        ):
            return False
        return after < len(tokens) and tokens[after].text.upper() == "BY"

    def _consume_tokens_until_index(self, end_index: int) -> None:
        """Advance tokens until self._index == end_index."""
        while self._curr and self._index < end_index:
            self._advance()

    def _parse_asql_expression_until_transform_boundary(self) -> exp.Expr | None:
        """Parse an expression until the next step keyword.

        This enables indentation/newline pipelines without requiring explicit `|`.
        """
        if not self._curr:
            return None

        end_index = self._find_transform_boundary_index(stop_at_join=True)
        if self._index >= end_index:
            return None

        # `&`/`*` would be swallowed as binary operators, so hide the join
        # operator behind a statement terminator while the condition is parsed.
        join_token = self._tokens[end_index] if end_index < self._tokens_size else None
        if join_token is not None and not self._is_transform_boundary_token(
            join_token.token_type, join_token.text
        ):
            original_type = join_token.token_type
            join_token.token_type = TokenType.SEMICOLON
            try:
                condition = self._parse_assignment()
            finally:
                join_token.token_type = original_type
        else:
            condition = self._parse_assignment()
        self._reject_leftover_tokens(end_index)
        return condition

    def _parse_asql_select_expressions_until_transform_boundary(
        self,
    ) -> list[exp.Expr]:
        """Parse SELECT projections until the next transform keyword."""
        if not self._curr:
            return []

        end_index = self._find_transform_boundary_index()
        expressions: list[exp.Expr] = []

        while self._curr and self._index < end_index:
            expression = self._parse_expression()
            if not expression:
                break
            expressions.append(expression)

            if not self._match(TokenType.COMMA):
                break
            if not self._curr or self._index >= end_index:
                self.raise_error("Trailing comma: expected another expression")

        self._reject_leftover_tokens(end_index)
        return expressions

    def _reject_leftover_tokens(self, end_index: int) -> None:
        """Raise if a payload parse stopped before the next pipeline step.

        Skipping the rest used to turn `where x = 1 foo bar` into `where x = 1`
        and `select a, , b` into `select a`: typos and unsupported syntax
        silently changed the query.
        """
        if self._curr and self._index < end_index:
            self.raise_error(
                f"Unexpected {self._curr.text!r}: expected a comma, an operator "
                "or the next pipeline step"
            )

    def _parse_asql_group_by(self, query: exp.Select) -> exp.Select:
        """Parse GROUP BY with optional aggregate block: group by X (agg1, agg2).

        Note: GROUP BY is tokenized as a single token, so BY is already consumed.

        Syntax options:
        1. group by col1, col2              - standard GROUP BY
        2. group by col1 (agg1, agg2)       - GROUP BY with aggregate block
        3. group by col1, col2 (agg1, agg2) - multiple cols with aggregates

        The tricky part: `group by region (sum(amount))` - the ( starts an aggregate
        block, not a function call. We use _parse_group_by_term() which handles this.
        """
        expressions: list[exp.Expr] = []

        while True:
            # Check if this is start of aggregate block
            if self._curr and self._curr.token_type == TokenType.L_PAREN:
                break

            # Parse group-by term: can be column or function like month(date)
            expr = self._parse_group_by_term()
            if not expr:
                break

            # Check if expression looks like it consumed the aggregate block
            if isinstance(expr, exp.Anonymous) and expr.expressions:
                has_alias = any(isinstance(arg, exp.Alias) for arg in expr.expressions)
                if has_alias:
                    group_col = exp.Column(this=exp.to_identifier(expr.name))
                    expressions.append(group_col)
                    query.group_by(*expressions, copy=False)
                    query.meta[GROUP_STAGE] = "block"
                    select_exprs = list(expressions) + list(expr.expressions)
                    query.select(*select_exprs, append=False, copy=False)
                    return query

            expressions.append(expr)

            # After parsing expression, check for aggregate block
            if self._curr and self._curr.token_type == TokenType.L_PAREN:
                break

            if not self._match(TokenType.COMMA):
                break

        if not expressions:
            self.raise_error("Expected a column or expression after `group by`")

        query.group_by(*expressions, copy=False)
        query.meta[GROUP_STAGE] = "bare"

        # Check for aggregate block: group by X (agg1, agg2)
        if self._match(TokenType.L_PAREN):
            query.meta[GROUP_STAGE] = "block"
            aggregates = self._parse_aggregate_block_items()
            if not self._match(TokenType.R_PAREN):
                self.raise_error("Expected ) to close aggregate block")

            # Replace SELECT * with grouping cols + aggregates. spine(x) marks the
            # GROUP BY key only; the projection selects x itself.
            # Copies: a key shared by GROUP BY and the projection would only be
            # resolved (week start, ...) in one of them by node.replace().
            select_exprs = [unwrap_spine(e).copy() for e in expressions] + list(
                aggregates
            )
            query.select(*select_exprs, append=False, copy=False)

        return query

    def _parse_group_by_term(self) -> exp.Expr | None:
        """Parse a single GROUP BY term, handling the aggregate block ambiguity.

        This handles:
        - Simple columns: region, category
        - Qualified columns: customers.id, orders.total
        - Function calls: month(date), year(created_at), slugify(name)
        - Aliased expressions: month(date) as cohort, region as reg
        - But stops at standalone ( that starts an aggregate block

        The key insight: aggregate blocks always contain aliased expressions.
        So we parse a "simple term" (column or function) and stop before any
        standalone ( that looks like an aggregate block.
        """
        if not self._curr:
            return None

        expr: exp.Expr | None = None

        if self._curr.token_type in (TokenType.VAR, TokenType.IDENTIFIER):
            name = self._curr.text
            name_ident = self._identifier_from_token(self._curr)
            is_quoted = self._curr.token_type == TokenType.IDENTIFIER
            next_tok = self._next

            # Check for qualified column: table.column
            if next_tok and next_tok.token_type == TokenType.DOT:
                # This is table.column - parse the full qualified name
                self._advance()  # consume table name
                self._advance()  # consume .

                if self._curr and self._curr.token_type in (
                    TokenType.VAR,
                    TokenType.IDENTIFIER,
                ):
                    col_ident = self._identifier_from_token(self._curr)
                    self._advance()  # consume column name
                    expr = exp.Column(this=col_ident, table=name_ident)
                else:
                    # Malformed, just return the table as column
                    expr = exp.Column(this=name_ident)

            elif next_tok and next_tok.token_type == TokenType.L_PAREN and is_quoted:
                # A backticked name is never a function call, so the ( after
                # `my col` can only open the aggregate block.
                self._advance()  # consume identifier
                expr = exp.Column(this=name_ident)

            elif next_tok and next_tok.token_type == TokenType.L_PAREN:
                # Check if this looks like an aggregate block. Unaliased block
                # contents only count when the identifier is not a known
                # function — `coalesce(sum_amount)` stays a function call,
                # `region (sum_amount)` is a key + block.
                upper_name = name.upper()
                known_function = (
                    upper_name in self.FUNCTION_PARSERS or upper_name in self.FUNCTIONS
                )
                if self._looks_like_aggregate_block_at(
                    self._index + 1, allow_unaliased=not known_function
                ):
                    # This is: identifier (aggregate_block)
                    self._advance()  # consume identifier
                    expr = exp.Column(this=exp.to_identifier(name))
                else:
                    # Otherwise, this is a function call like month(date) or slugify(name)
                    # Check if it's a custom function with special parsing (like SLUGIFY)
                    if upper_name in self.FUNCTION_PARSERS:
                        # Use the custom function parser
                        self._advance()  # consume function name
                        expr = self.FUNCTION_PARSERS[upper_name](self)
                    else:
                        # Otherwise, parse as a standard function
                        self._advance()  # consume identifier
                        self._advance()  # consume (

                        # Parse function arguments
                        args = self._parse_csv(self._parse_expression)

                        if not self._match(TokenType.R_PAREN):
                            self.raise_error("Expected ) after function arguments")

                        # Build function expression using FUNCTIONS registry if available
                        func_class = self.FUNCTIONS.get(upper_name)
                        if func_class:
                            expr = func_class(args)
                        else:
                            expr = exp.Anonymous(this=name, expressions=args)
            else:
                # Simple column
                self._advance()
                expr = exp.Column(this=name_ident)
        else:
            # For other cases (literals, etc.), use standard parsing
            expr = self._parse_primary()

        # Check for optional alias: "AS alias" or just "alias"
        # But don't consume ( which starts aggregate block
        if expr and self._curr:
            if self._match(TokenType.ALIAS):
                # Explicit AS keyword
                if self._curr and self._curr.token_type in (
                    TokenType.VAR,
                    TokenType.IDENTIFIER,
                ):
                    alias_ident = self._identifier_from_token(self._curr)
                    self._advance()
                    expr = exp.Alias(this=expr, alias=alias_ident)

        return expr

    @staticmethod
    def _identifier_from_token(token: Token) -> exp.Identifier:
        """Identifier for a name token; backticked (IDENTIFIER) tokens stay quoted."""
        if token.token_type == TokenType.IDENTIFIER:
            return exp.Identifier(this=token.text, quoted=True)
        return exp.to_identifier(token.text)

    # True aggregate names for unaliased aggregate-block detection. Subset of
    # NATURAL_AGG_FUNCS: date parts like MONTH are group keys, not aggregates.
    _AGG_BLOCK_FUNCS = frozenset(
        {
            "SUM",
            "TOTAL",
            "AVG",
            "AVERAGE",
            "COUNT",
            "UNIQ",
            "MIN",
            "MINIMUM",
            "MAX",
            "MAXIMUM",
        }
    )

    def _metric_names(self) -> t.Collection[str]:
        from asql.schema import Schema

        schema = self._get_setting("schema")
        if isinstance(schema, Schema) and schema.graph is not None:
            return schema.graph.metrics.keys()
        return ()

    def _looks_like_aggregate_block_at(
        self, paren_idx: int, allow_unaliased: bool = False
    ) -> bool:
        """Check if ( at given index starts an aggregate block vs a function call.

        Aggregate blocks contain aggregate functions with aliases:
        - (sum(amount) as revenue)   - explicit alias
        - (count(*) num)             - implicit alias (func followed by VAR)

        With allow_unaliased (the identifier before the paren is not a known
        function, so a function-call reading would be garbage), unaliased
        aggregate contents also count:
        - (sum(amount))              - parens form, auto-aliased later
        - (sum_amount, avg_price)    - underscore shorthand
        - (sum amount)               - space shorthand
        - (#)                        - count shorthand
        - (volume)                   - a metric declared in the schema's graph

        Regular function calls don't have this structure:
        - month(event_date)
        """
        peek_idx = paren_idx + 1  # Start after the (

        if peek_idx >= self._tokens_size:
            return False

        # Look for pattern: func(...) VAR  or  func(...) AS VAR
        depth = 1
        found_inner_func = False

        while peek_idx < self._tokens_size and depth > 0:
            tok = self._tokens[peek_idx]

            if tok.token_type == TokenType.L_PAREN:
                depth += 1
            elif tok.token_type == TokenType.R_PAREN:
                depth -= 1
                if depth == 1 and found_inner_func:
                    # Just closed an inner function, check what follows
                    next_idx = peek_idx + 1
                    if next_idx < self._tokens_size:
                        next_tok = self._tokens[next_idx]
                        # Check for explicit alias: ) AS
                        if next_tok.token_type == TokenType.ALIAS:
                            return True
                        # Check for implicit alias: ) VAR (not followed by ()
                        if next_tok.token_type == TokenType.VAR:
                            # Make sure it's not another function call
                            after_var_idx = next_idx + 1
                            if after_var_idx >= self._tokens_size:
                                return True  # VAR at end
                            after_var = self._tokens[after_var_idx]
                            if after_var.token_type != TokenType.L_PAREN:
                                return True  # VAR not followed by (
            elif depth == 1:
                # At top level of the block
                if tok.token_type == TokenType.ALIAS:
                    return True  # Found AS at top level
                if allow_unaliased and tok.token_type == TokenType.HASH:
                    return True  # Count shorthand: (#)
                if tok.token_type == TokenType.VAR:
                    upper = tok.text.upper()
                    # Check if this is a function call
                    next_idx = peek_idx + 1
                    following = (
                        self._tokens[next_idx] if next_idx < self._tokens_size else None
                    )
                    if following and following.token_type == TokenType.L_PAREN:
                        found_inner_func = True
                        if allow_unaliased and upper in self._AGG_BLOCK_FUNCS:
                            return True  # Parens form: (sum(amount))
                    elif allow_unaliased:
                        if tok.text.lower() in self._metric_names():
                            return True  # Semantic-graph metric: (volume)
                        if (
                            upper in self._AGG_BLOCK_FUNCS
                            and following
                            and following.token_type == TokenType.VAR
                        ):
                            return True  # Space shorthand: (sum amount)
                        if any(
                            upper.startswith(f"{agg}_") for agg in self._AGG_BLOCK_FUNCS
                        ):
                            return True  # Underscore shorthand: (sum_amount)

            peek_idx += 1

        return False

    def _parse_asql_pipe_group_by(self, query: exp.Query) -> exp.Query:
        """Parse GROUP BY in pipe syntax: |> GROUP BY col.

        This is called by PIPE_SYNTAX_TRANSFORM_PARSERS and handles proper
        CTE wrapping for pipeline semantics.

        After a GROUP BY, subsequent WHERE clauses should filter on aggregated
        results, which requires CTE wrapping.
        """
        # Parse the group by clause
        group_by = self._parse_group()
        if group_by:
            query.set("group", group_by)

        # Wrap in CTE so subsequent WHERE operates on grouped results
        return self._build_pipe_cte(query=query, expressions=[exp.Star()])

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

        # Handle: FROM posts explode tags as tag
        if self._match_text_seq("EXPLODE"):
            array_expr = self._parse_unary()
            if not array_expr:
                self.raise_error("Expected expression after 'explode'")
                return table_expr

            if not self._match(TokenType.ALIAS):  # AS
                self.raise_error("Expected 'as' after explode expression")

            alias = self._parse_id_var()
            if alias is None:
                self.raise_error("Expected alias name after 'explode ... as'")
                return table_expr

            unnest = exp.Unnest(
                expressions=[array_expr],
                alias=exp.TableAlias(this=exp.to_identifier(alias.name)),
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
        if not (
            query.meta.get(STASHED)
            and self._curr
            and self._curr.token_type == TokenType.FROM
            and self._passthrough_cte_name(query) is not None
        ):
            return None
        ctes = list(query.args["with_"].expressions)
        next_query = self._parse_query(
            nested=nested, parse_set_operation=parse_set_operation
        )
        if next_query is None:
            self.raise_error("Expected a pipeline after `stash as`")
            return None
        next_with = next_query.args.get("with_")
        if next_with:
            ctes.extend(next_with.expressions)
        next_query.set("with_", exp.With(expressions=ctes))
        return next_query

    def _parse_asql_stash(self, query: exp.Query) -> exp.Query:
        """Parse STASH AS clause for CTEs."""
        if not self._match(TokenType.ALIAS):  # AS
            self.raise_error("Expected 'as' after 'stash'")

        alias = self._parse_id_var()
        if alias is None:
            self.raise_error("Expected CTE name after 'stash as'")
            return query

        # Create CTE and continue with SELECT * FROM cte
        # Pass the alias name as a string, not TableAlias, so that _build_pipe_cte
        # creates a proper Table node in FROM (not TableAlias). This is needed for
        # eliminate_ctes to correctly handle the CTE reference.
        alias_name = alias.name
        passthrough = self._passthrough_cte_name(query)
        if passthrough is not None and AUTO_CTE_RE.fullmatch(passthrough):
            # `extend x as y stash as foo`: the extend already closed its stage
            # into __tmpN, so name that CTE instead of chaining `foo AS (SELECT *
            # FROM __tmpN)` behind it.
            with_ = query.args["with_"]
            with_.expressions[-1].set(
                "alias", exp.TableAlias(this=exp.to_identifier(alias_name))
            )
            query.args["from_"].this.set("this", exp.to_identifier(alias_name))
            stashed: exp.Query = query
        else:
            stashed = self._build_pipe_cte(query, [exp.Star()], alias_name)  # type: ignore[arg-type]
        stashed.meta[STASHED] = True
        return stashed

    @staticmethod
    def _passthrough_cte_name(query: exp.Query) -> str | None:
        """Name of the CTE that `query` merely re-selects (`SELECT * FROM cte`), else None."""
        if not isinstance(query, exp.Select):
            return None
        if [type(e) for e in query.expressions] != [exp.Star]:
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

    def _parse_asql_join(self, query: exp.Select, kind: str = "INNER") -> exp.Select:
        """Parse JOIN clause with ASQL join operators.

        We need to custom parse because SQLGlot's _parse_join uses _parse_assignment
        for ON conditions, which doesn't stop at ASQL join operators (&, &?, ?&, ?&?).
        """
        # Parse table name and optional alias
        this = self._parse_table()
        if not this:
            return query

        # Check for ON condition
        on_condition = None
        if self._match(TokenType.ON):
            # Parse ON condition, stopping at ASQL join operators
            on_condition = self._parse_on_condition_until_join_op()

        if kind in ("RIGHT", "FULL OUTER") and query.args.get("where"):
            if query.args.get("joins"):
                raise ASQLCompilationError(
                    f"A {kind.lower()} join after a `where` that follows earlier "
                    "joins is ambiguous: the filter would apply after the earlier "
                    "joins, but a right/full join needs the filtered result first. "
                    "Name the filtered result in its own stage with `stash as`, "
                    "then join to it."
                )
            # A preceding `where` filters the left side before this join; leaving
            # it in the outer WHERE would also drop the null-extended rows.
            source = query.args["from_"].this
            filtered = exp.select("*").from_(source).where(query.args["where"].this)
            query.set("where", None)
            query.set(
                "from_",
                exp.From(
                    this=exp.Subquery(
                        this=filtered,
                        alias=exp.TableAlias(
                            this=exp.to_identifier(source.alias_or_name)
                        ),
                    )
                ),
            )

        elif query.args.get("where") and not query.args.get("joins"):
            # Before the first join a bare column can only mean the FROM
            # source; pin it there so a joined table with the same column
            # name does not make the filter ambiguous.
            self._qualify_with_source(query.args["where"], query.args["from_"].this)

        # Build the join
        join = exp.Join(this=this, on=on_condition, kind=kind)
        query.join(join, copy=False)
        return query

    @staticmethod
    def _qualify_with_source(where: exp.Where, source: exp.Expr) -> None:
        """Qualify the unqualified columns of ``where`` with ``source``'s name."""
        if not isinstance(source, (exp.Table, exp.Subquery)):
            return
        name = source.alias_or_name
        if not name:
            return
        for column in where.find_all(exp.Column):
            if column.table or isinstance(column.this, exp.Star):
                continue
            if column.find_ancestor(exp.Select, exp.Where) is not where:
                continue  # belongs to a nested subquery
            column.set("table", exp.to_identifier(name))

    def _parse_on_condition_until_join_op(self) -> exp.Expr | None:
        """Parse ON condition, stopping at ASQL join operators.

        This is needed because the standard _parse_assignment will consume
        ASQL join operators (&, &?, ?&, ?&?) as part of the expression.

        We handle three cases:
        1. FK shorthand: ON user_id → just a column name (next token is join op)
        2. Simple/complex expression without join ops: use standard parser
        3. Complex with chained joins: stop at join operators
        """
        # Check if the next token after the current one is a join operator
        # If so, this is FK shorthand - just return the column
        if self._is_at_join_op_or_end(offset=1):
            return self._parse_column()

        # Scan ahead to see if there are any join operators in the condition
        has_join_op = self._scan_for_join_op_in_condition()

        if not has_join_op:
            # No join operators - use standard parser
            return self._parse_assignment()

        # Otherwise, parse the full expression but stop at join operators
        return self._parse_on_expr_with_join_stop()

    def _scan_for_join_op_in_condition(self) -> bool:
        """Scan ahead to check if there's a join operator before the next clause."""
        idx = self._index
        paren_depth = 0

        while idx < self._tokens_size:
            tok = self._tokens[idx]

            # Track parentheses
            if tok.token_type == TokenType.L_PAREN:
                paren_depth += 1
            elif tok.token_type == TokenType.R_PAREN:
                paren_depth -= 1

            # Only check for join ops outside parentheses
            if paren_depth == 0:
                # Stop at clause keywords
                if tok.token_type in (
                    TokenType.WHERE,
                    TokenType.GROUP_BY,
                    TokenType.ORDER_BY,
                    TokenType.LIMIT,
                    TokenType.HAVING,
                    TokenType.QUALIFY,
                ):
                    return False

                # Check for join operators
                if tok.token_type in (TokenType.AMP, TokenType.QMARK_AMP):
                    return True
                if tok.token_type == TokenType.PLACEHOLDER and tok.text == "?&?":
                    return True
                if tok.token_type == TokenType.STAR:
                    if (
                        idx + 1 < self._tokens_size
                        and self._tokens[idx + 1].token_type == TokenType.VAR
                    ):
                        return True

            idx += 1

        return False

    def _is_at_join_op_or_end(self, offset: int = 0) -> bool:
        """Check if token at current + offset is a join operator or end."""
        idx = self._index + offset
        if idx >= self._tokens_size:
            return True

        tok = self._tokens[idx]
        if tok.token_type in (TokenType.AMP, TokenType.QMARK_AMP):
            return True
        if tok.token_type == TokenType.PLACEHOLDER and tok.text == "?&?":
            return True
        if tok.token_type == TokenType.STAR:
            # Check if followed by table name
            if (
                idx + 1 < self._tokens_size
                and self._tokens[idx + 1].token_type == TokenType.VAR
            ):
                return True
        return False

    def _parse_on_expr_with_join_stop(self) -> exp.Expr | None:
        """Parse ON expression, stopping at join operators.

        We scan ahead to find the extent of the expression, then parse it.
        """
        # Find extent of ON condition (stop at join operators, other clauses, or end)
        start_idx = self._index

        while self._curr and not self._is_at_join_op_or_end():
            # Also stop at clause keywords
            if self._curr.token_type in (
                TokenType.WHERE,
                TokenType.GROUP_BY,
                TokenType.ORDER_BY,
                TokenType.LIMIT,
                TokenType.HAVING,
                TokenType.QUALIFY,
            ):
                break
            self._advance()

        # Parse what we've accumulated
        end_idx = self._index

        if end_idx == start_idx:
            return None

        # Reset to start and parse as expression
        self._retreat(start_idx)

        # Use a simpler parsing strategy - parse terms and operators manually
        left = self._parse_term_for_join()
        if not left:
            return None

        # Handle comparison operators
        while self._curr and self._index < end_idx:
            if self._match(TokenType.EQ):
                right = self._parse_term_for_join()
                left = exp.EQ(this=left, expression=right)
            elif self._match(TokenType.AND) or self._match(TokenType.DAMP):
                right = self._parse_term_for_join()
                if self._curr and self._index < end_idx and self._match(TokenType.EQ):
                    right2 = self._parse_term_for_join()
                    right = exp.EQ(this=right, expression=right2)
                left = exp.And(this=left, expression=right)
            elif self._match(TokenType.OR):
                right = self._parse_term_for_join()
                if self._curr and self._index < end_idx and self._match(TokenType.EQ):
                    right2 = self._parse_term_for_join()
                    right = exp.EQ(this=right, expression=right2)
                left = exp.Or(this=left, expression=right)
            else:
                break

        return left

    def _parse_term_for_join(self) -> exp.Expr | None:
        """Parse a term for join condition (column, literal, or qualified name)."""
        if not self._curr:
            return None

        # Handle qualified names: table.column
        if self._curr.token_type == TokenType.VAR:
            name = self._curr.text
            self._advance()

            if self._match(TokenType.DOT):
                if self._curr and self._curr.token_type == TokenType.VAR:
                    col_name = self._curr.text
                    self._advance()
                    return exp.Column(
                        this=exp.to_identifier(col_name), table=exp.to_identifier(name)
                    )

            return exp.Column(this=exp.to_identifier(name))

        # Handle literals
        if self._curr.token_type in (TokenType.STRING, TokenType.NUMBER):
            val = self._curr.text
            self._advance()
            assert self._prev is not None  # _advance guarantees _prev is set
            return (
                exp.Literal.string(val)
                if self._prev.token_type == TokenType.STRING
                else exp.Literal.number(val)
            )

        # Handle TRUE/FALSE
        if self._curr.token_type in (TokenType.TRUE, TokenType.FALSE):
            flag = self._curr.token_type == TokenType.TRUE
            self._advance()
            return exp.Boolean(this=flag)

        return None

    def _parse_join_kind(
        self, query: exp.Query, kind: str, skip_keywords: tuple[str, ...] = ()
    ) -> exp.Query:
        """Parse join with specified kind after consuming optional keywords."""
        for kw in skip_keywords:
            self._match_text_seq(*kw.split())
        return self._parse_asql_join(t.cast(exp.Select, query), kind=kind)

    def _parse_asql_qmark_join(self, query: exp.Query) -> exp.Query:
        """Parse &? (LEFT) or ?& (RIGHT) join based on previous token."""
        prev = self._tokens[self._index - 1].text if self._index > 0 else ""
        return self._parse_asql_join(
            t.cast(exp.Select, query), kind="LEFT" if prev == "&?" else "RIGHT"
        )

    def _parse_asql_distinct(self, query: exp.Query) -> exp.Query:
        """Parse DISTINCT / DISTINCT ON (...) for ASQL pipelines."""
        if self._match(TokenType.ON):
            on_columns = self._parse_wrapped_csv(self._parse_column)
            if not on_columns:
                self.raise_error("Expected column list after DISTINCT ON")
            query.set("distinct", exp.Distinct(on=exp.Tuple(expressions=on_columns)))
            return query

        query.set("distinct", exp.Distinct())
        return query

    def _build_pipe_cte(
        self,
        query: exp.Query,
        expressions: list[exp.Expr],
        alias_cte: exp.TableAlias | None = None,
    ) -> exp.Select:
        """Never reuse an auto CTE name a `stash as __tmpN` already took."""
        if alias_cte is None:
            with_ = query.args.get("with_")
            taken = {cte.alias for cte in with_.expressions} if with_ else set()
            while f"__tmp{self._pipe_cte_counter + 1}" in taken:
                self._pipe_cte_counter += 1
        return super()._build_pipe_cte(query, expressions, alias_cte)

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
                    self.raise_error(
                        f"Expected an expression after `{operator.spelling}`"
                    )
                built = operator.build(left, right)
                return remember(built, "infix", operator.spelling, (left, right))

        self._retreat(index)
        return super()._parse_comparison(this)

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
                    self.raise_error(f"Expected expression after '{operator.spelling}'")
                built = operator.build(argument)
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
        self._advance()

        if self._curr and self._curr.text.lower() == "of":
            self._advance()

        if self._is_natural_argument():
            column_expr = self._parse_column()
            if column_expr:
                return self._call_builder(build, [column_expr])
        self._retreat(start_index)
        return None

    def _is_natural_argument(self) -> bool:
        token = self._curr
        if not token or token.token_type != TokenType.VAR:
            return False
        return token.text.lower() not in self._NOT_AN_ARGUMENT

    def _call_builder(
        self, build: t.Callable[..., exp.Expr], args: list[exp.Expr]
    ) -> exp.Expr:
        """Call a function builder the way sqlglot does for `name(args)`."""
        if takes_dialect(build):
            return build(args, dialect=self.dialect)
        return build(args)


def _layer(fn: t.Callable[..., t.Any], inner: t.Callable[..., t.Any]) -> t.Any:
    """`fn` as a method wrapping `inner` (see `asql.core.hooks.SyntaxDef`)."""

    def method(self: ASQLParser, *args: t.Any, **kwargs: t.Any) -> t.Any:
        return fn(self, functools.partial(inner, self), *args, **kwargs)

    method.__name__ = getattr(inner, "__name__", fn.__name__)
    method.__doc__ = fn.__doc__
    return method


def _bind(
    cls: type[ASQLParser], registry: Registry, beyond: Registry | None = None
) -> None:
    """Fill `cls`'s tables from `registry`.

    Name-keyed tables (functions, steps, operators) are rebuilt whole. Syntax
    layers and raw table entries are applied on top of what `cls` inherits,
    so for a subclass only those of the plugins `beyond` lacks are added.
    """
    cls.REGISTRY = registry
    cls._shared_definitions = None  # parsed on first use, per class
    cls.FUNCTIONS = {**Parser.FUNCTIONS, **registry.function_builders()}
    cls.FUNCTION_PARSERS = {**Parser.FUNCTION_PARSERS, **registry.function_parsers()}
    cls.NATURAL_FUNCTIONS = registry.natural_functions()
    cls.SPOKEN_FUNCTIONS = registry.spoken_functions()
    cls.STEPS = registry.steps
    cls.TOKEN_STEPS = registry.token_steps()
    cls.WORD_STEPS = registry.word_steps()
    cls.RESERVED_STEP_WORDS = registry.reserved_step_words()
    cls.TRAILING_STEPS = registry.trailing_steps()
    cls.INFIX_OPERATORS = registry.operators_at("infix")
    cls.PREFIX_OPERATORS = registry.operators_at("prefix")

    tables: dict[str, dict[t.Any, t.Any]] = {}
    for entry in registry.table_entries(beyond):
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
        setattr(cls, layer.method, _layer(layer.fn, inner))


_bind(ASQLParser, REGISTRY)
