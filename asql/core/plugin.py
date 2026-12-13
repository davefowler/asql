"""Plugins and the registry that merges them.

A `Plugin` is a named bundle of hook registrations. A `Registry` is an ordered
set of plugins, checked for conflicts, from which the parser's tables and the
pass order are read. The language's own features are plugins (`asql.stdlib`);
a user's plugins are added on top with `asql.transpile(..., plugins=[...])`.
"""

from __future__ import annotations

import inspect
import typing as t
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.parser import Parser
from sqlglot.tokens import Tokenizer, TokenType

from asql.core import macros
from asql.core.checked import PASSES_THROUGH, UNREGISTERED, Hook
from asql.core.context import Context
from asql.core.diagnostics import ARGUMENT_COUNT, ARGUMENTS_REFUSED, DiagnosticDef
from asql.core.hooks import (
    Builder,
    FunctionDef,
    OperatorDef,
    PassDef,
    SpellingDef,
    Stage,
    StepDef,
    SyntaxDef,
    TableDef,
    arguments_checked,
    declare_aggregate,
    summary,
    takes_dialect,
)
from asql.core.passes import order_passes
from asql.core.provenance import remember_call
from asql.core.settings import Group, Setting, SettingError
from asql.core.shapes import Shape
from asql.core.steps import RAW_TRANSFORM
from asql.core.targets import (
    TargetBuilder,
    building,
    named_targets,
    normalize_targets,
    target_name,
)
from asql.errors import ASQLCompilationError

F = t.TypeVar("F", bound=t.Callable[..., t.Any])
_T = t.TypeVar("_T")


class Plugin:
    """A named bundle of functions, steps, operators, passes and settings."""

    def __init__(self, name: str, docs_url: str = "") -> None:
        """`docs_url` is where this plugin's errors and warnings are
        explained, as a template over `{level}` ("error" or "warning") and
        `{code}` (lower case): "https://acme.example/asql/{level}s#{code}".
        """
        self.name = name
        self.docs_url = docs_url
        self.functions: list[FunctionDef] = []
        self.steps: list[StepDef] = []
        self.operators: list[OperatorDef] = []
        self.passes: list[PassDef] = []
        self.settings: list[Setting] = []
        self.syntax_layers: list[SyntaxDef] = []
        self.spellings: list[SpellingDef] = []
        self.definitions: list[str] = []
        self.table_entries: list[TableDef] = []
        self.diagnostics: list[DiagnosticDef] = []

    def __repr__(self) -> str:
        return f"Plugin({self.name!r})"

    @property
    def revision(self) -> int:
        """Grows with every registration, so a dialect built from this plugin
        earlier is not reused after the plugin gains something."""
        return sum(
            len(registered)
            for registered in (
                self.functions,
                self.steps,
                self.operators,
                self.passes,
                self.settings,
                self.syntax_layers,
                self.spellings,
                self.definitions,
                self.table_entries,
                self.diagnostics,
            )
        )

    # -- definitions written in ASQL --------------------------------------

    def define(self, source: str) -> None:
        """Add `def` statements written in ASQL, as they would be at the top
        of a query file. Every shape works: expressions, sources and steps.

            plugin.define('''
                def safe_divide(a, b) = a / nullif(b, 0)
                def paid() = where status = "paid"
            ''')
        """
        self.definitions.append(source)

    @classmethod
    def from_file(cls, path: str | Path, name: str | None = None) -> Plugin:
        """A plugin from a file of `def` statements (a shared `macros.asql`)."""
        path = Path(path)
        plugin = cls(name or path.stem)
        plugin.define(path.read_text())
        return plugin

    # -- settings ---------------------------------------------------------

    def setting(
        self,
        name: str,
        default: t.Any = None,
        *,
        choices: t.Sequence[str] = (),
        boolean: bool = False,
        group: Group = "compile",
        inline: bool = True,
        description: str = "",
        doc: str | None = None,
        example: str = "",
        validate: t.Callable[[t.Any], t.Any] | None = None,
        annotation: str = "",
        entry_suffix: str = "",
    ) -> Setting:
        """Declare an option, readable as `ctx.get(name)` and settable with
        `SET name = value`, as a dialect keyword argument, or under
        `compile:` in `asql.config.yaml`.

        `doc` says in one line what it changes and `example` how it is set
        (`SET fiscal_year_start = 7`), as for the other hooks; `description`
        is the older name of `doc`.

        `validate(value)` refuses a value by raising `ValueError` with the
        reason; it may return the value to keep in its place:

            def month_number(value):
                if not 1 <= value <= 12:
                    raise ValueError("must be a month number, 1 to 12")

            plugin.setting("fiscal_year_start", 1, validate=month_number)

        `annotation` is the Python type of the value as source text, when
        the choices and the default do not say it (`"str | None"`).

        `entry_suffix` on a setting whose value is a mapping lets one entry
        be set by a name of its own: `entry_suffix="_alias_prefix"` on
        `alias_prefixes` reads `SET count_alias_prefix = 'num'` as its entry
        `count`.
        """
        declared = Setting(
            name=name,
            default=default,
            choices=tuple(choices),
            boolean=boolean or isinstance(default, bool),
            group=group,
            inline=inline,
            description=doc if doc is not None else description,
            example=example,
            validate=validate,
            annotation=annotation,
            entry_suffix=entry_suffix,
        )
        self.settings.append(declared)
        return declared

    # -- errors and warnings ----------------------------------------------

    def diagnostic(
        self,
        code: str,
        *,
        title: str,
        message: str,
        fix: str = "",
        doc: str = "",
        docs_url: str | None = None,
    ) -> DiagnosticDef:
        """Declare an error (`ERR-...`) or a warning (`WARN-...`).

            no_limit = plugin.diagnostic(
                "WARN-ACME-NO-LIMIT",
                title="Query has no limit",
                message="The query reads all of {table}",
                fix="Add `limit 1000` as the last step.",
                doc="Unbounded queries are slow on the Acme warehouse.",
            )

        The link shown with it comes from the plugin's `docs_url` template
        (`Plugin(name, docs_url=...)`), or `docs_url=` here for one code.

        Report a warning from a hook with `ctx.warn(no_limit, node=...,
        table=...)`; raise an error with
        `ASQLCompilationError.from_code(definition, node=..., ...)`.
        """
        declared = DiagnosticDef(
            code=code, title=title, message=message, fix=fix, doc=doc
        )
        if docs_url is None:
            docs_url = self.docs_url.format(
                level=declared.level, code=declared.code.lower()
            )
        declared = replace(declared, docs_url=docs_url)
        self.diagnostics.append(declared)
        return declared

    # -- functions --------------------------------------------------------

    @t.overload
    def function(self, fn: F, /) -> F: ...
    @t.overload
    def function(
        self,
        fn: str | None = None,
        /,
        *,
        name: str | None = None,
        aliases: t.Sequence[str] = (),
        natural: bool = False,
        aggregate: bool = False,
        targets: t.Mapping[t.Any, t.Callable[..., t.Any]] | None = None,
        doc: str | None = None,
        example: str = "",
        category: str = "",
        label: str = "",
        args: t.Sequence[str] | None = None,
        returns: str = "",
    ) -> t.Callable[[F], F]: ...
    def function(
        self,
        fn: F | str | None = None,
        /,
        *,
        name: str | None = None,
        aliases: t.Sequence[str] = (),
        natural: bool = False,
        aggregate: bool = False,
        targets: t.Mapping[t.Any, t.Callable[..., t.Any]] | None = None,
        doc: str | None = None,
        example: str = "",
        category: str = "",
        label: str = "",
        args: t.Sequence[str] | None = None,
        returns: str = "",
    ) -> F | t.Callable[[F], F]:
        """Register a Python function as an ASQL function.

        The function receives its arguments as sqlglot expressions and returns
        one (anything else, None included, is `ERR-PLUGIN-HOOK-RESULT`; to
        refuse a call, raise `ASQLCompilationError`). A parameter named `ctx`
        receives the `Context` instead of an argument; parameters with
        defaults are optional in the call.

            @plugin.function
            def pct(num, den):
                return 100 * num / exp.Nullif(this=den, expression=exp.Literal.number(0))

        `aggregate=True` declares a function that folds rows into one value
        (see `FunctionDef.aggregate`).

        `targets` gives the function another expansion on some targets. The
        function itself runs in the parser, which does not know the target
        (`ctx.target` is None there); a target's builder takes the same
        arguments and runs once the target is known:

            @plugin.function(targets={
                "bigquery": lambda d: FORMAT_DATE('%A', d),
                ("postgres", "redshift"): lambda d: TO_CHAR(d, 'Day'),
            })
            def weekday_name(d):
                return DAYNAME(d)

        `category`, `label`, `args` and `returns` are for an editor that
        lists functions (see `FunctionDef`); `args` defaults to the
        function's parameter names.
        """

        written_name = fn if isinstance(fn, str) else name
        # Checked now, not when the decorator is applied.
        targets = named_targets(targets)

        def register(func: F) -> F:
            written = written_name or func.__name__
            self.functions.append(
                FunctionDef(
                    name=written,
                    build=_positional_builder(written, func),
                    aliases=tuple(aliases),
                    natural=natural,
                    aggregate=aggregate,
                    targets=normalize_targets(
                        targets, lambda fn: _positional_call(written, fn)[0]
                    ),
                    remember=True,
                    checks_arguments=True,
                    doc=summary(func, doc),
                    example=example,
                    category=category,
                    label=label,
                    args=tuple(_parameter_names(func) if args is None else args),
                    returns=returns,
                )
            )
            return func

        if fn is None or isinstance(fn, str):
            return register
        return register(fn)

    def builder(
        self,
        name: str,
        build: Builder,
        *,
        aliases: t.Sequence[str] = (),
        natural: bool = False,
        spoken: bool = False,
        call: bool = True,
        aggregate: bool = False,
        targets: t.Mapping[t.Any, t.Callable[[list[t.Any]], t.Any]] | None = None,
        remember: bool = False,
        alias_of: str | None = None,
        doc: str = "",
        example: str = "",
        category: str = "",
        label: str = "",
        args: t.Sequence[str] = (),
        returns: str = "",
    ) -> None:
        """Register a builder that takes the raw argument list (sqlglot's
        `Parser.FUNCTIONS` protocol). `function` is the friendlier form.
        The builders in `targets` take the argument list too. A builder
        returns None for arguments it has no reading for, which is reported
        about the call (`ERR-ARGUMENTS-REFUSED`)."""
        self.functions.append(
            FunctionDef(
                name=name,
                build=build,
                aliases=tuple(aliases),
                natural=natural,
                spoken=spoken,
                call=call,
                aggregate=aggregate,
                targets=normalize_targets(
                    targets, lambda fn: lambda args, ctx: fn(args)
                ),
                # A call with targets is printed back as written: its
                # expansion alone would not be rebuilt for another target.
                remember=remember or bool(targets),
                alias_of=alias_of,
                doc=doc,
                example=example,
                category=category,
                label=label,
                args=tuple(args),
                returns=returns,
            )
        )

    def function_parser(
        self,
        name: str,
        parse: t.Callable[[t.Any], exp.Expr | None],
        *,
        aggregate: bool = False,
        doc: str | None = None,
        example: str = "",
        category: str = "",
        label: str = "",
        args: t.Sequence[str] = (),
        returns: str = "",
    ) -> None:
        """Register a function that parses its own arguments (sqlglot's
        `Parser.FUNCTION_PARSERS` protocol)."""
        self.functions.append(
            FunctionDef(
                name=name,
                parse=parse,
                aggregate=aggregate,
                doc=summary(parse, doc),
                example=example,
                category=category,
                label=label,
                args=tuple(args),
                returns=returns,
            )
        )

    def macro(
        self,
        signature: str,
        body: str,
        *,
        aggregate: bool = False,
        doc: str | None = None,
        example: str = "",
        category: str = "",
        label: str = "",
        returns: str = "",
    ) -> None:
        """Register a template function whose body is ASQL.

            plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")

        The same thing as `def safe_divide(a, b) = a / nullif(b, 0)` in a
        query file.
        """
        name, params = macros.parse_signature(signature)
        self.functions.append(
            FunctionDef(
                name=name,
                build=macros.template_builder(name, params, body),
                aggregate=aggregate,
                remember=True,
                checks_arguments=True,
                doc=doc if doc is not None else f"{signature} = {body}",
                example=example,
                category=category,
                label=label,
                args=tuple(params),
                returns=returns,
            )
        )

    # -- steps ------------------------------------------------------------

    def step(
        self,
        keyword: str,
        *,
        writes: t.Sequence[str] | None = None,
        reads_output: bool = True,
        after_limit: bool = False,
        trailing: bool = False,
        token: t.Any = None,
        guard: t.Callable[[t.Any], bool] | None = None,
        starts_with: t.Sequence[str] | t.Callable[[t.Any], bool] | None = None,
        listed: bool = True,
        doc: str | None = None,
        example: str = "",
        slot: str | t.Sequence[str] | None = None,
        recognise: t.Callable[[t.Any, t.Any], bool] | None = None,
        print: t.Callable[[t.Any, t.Any, t.Any], t.Any] | None = None,  # noqa: A002
        json: str | None = None,
        to_json: t.Callable[[t.Any, t.Any, t.Any], t.Any] | None = None,
        from_json: t.Callable[[dict[str, t.Any], t.Any], t.Any] | None = None,
        shape: str | None = None,
    ) -> t.Callable[[F], F]:
        """Register a pipeline step (see `StepDef` for the staging flags, for
        `guard` and `starts_with`, which say where the keyword is the step
        and where a column of that name, and for the hooks that write the
        step back: `print`, `to_json` / `from_json`, `slot`, `recognise`).

        @plugin.step("top", reads_output=False)
        def top(p, query):          # top 5 by revenue
            n = p.expect(p._parse_number(), "a number", after="top")
            p.expect_word("by", after=f"top {n.name}")
            key = p.expect(p._parse_column(), "a column", after="by")
            key = exp.Ordered(this=key, desc=True)
            return query.order_by(key, copy=False).limit(n, copy=False)

        `p` is the parser: sqlglot's methods (underscored), and ASQL's own
        without an underscore (`expect`, `close_stage`, `step_end`,
        `parse_step_expression`, ...; see `ASQLParser`).

        A step that is words and operands in a fixed order says so in
        `shape` (`asql.core.shapes`), and is parsed, printed back and kept
        in the visual JSON from that:

        @plugin.step("top", shape="<n:number> by <key:ordered>", reads_output=False)
        def top(p, query, n, key):
            return query.order_by(key, copy=False).limit(n, copy=False)
        """

        _needs_argument("step", keyword, "the step's keyword", '"top"')
        if token is None and len(keyword.split()) != 1:
            raise ValueError(
                f"a step keyword is one word, not {keyword!r}: the rest of the "
                "phrase is for the step's parser to match"
            )
        described = Shape(shape) if shape is not None else None
        if described is not None and print is None and to_json is None:
            # Kept in the JSON as a transform named after the step, its
            # operands as text.
            name = keyword.lower()
            json = json or name
            from_json = from_json or (
                lambda transform, reader: described.spell(name, transform)
            )
        if (json is None) != (from_json is None):
            raise ValueError(
                f"step {keyword.lower()!r}: `json` names the transform type "
                "`from_json` reads back; give both or neither"
            )
        if json == RAW_TRANSFORM:
            raise ValueError(
                f"step {keyword.lower()!r}: `raw` is the transform that holds "
                "ASQL text as it is, and no step's to read; give `json` "
                "another type"
            )

        if isinstance(starts_with, str):
            starts_with = starts_with.split()
        starts: tuple[str, ...] | t.Callable[[t.Any], bool] | None = (
            starts_with
            if starts_with is None or callable(starts_with)
            else tuple(word.upper() for word in starts_with)
        )

        def register(func: F) -> F:
            self.steps.append(
                StepDef(
                    keyword=keyword.upper(),
                    parse=func,
                    # A str is passed on as it is, for StepDef to refuse.
                    writes=t.cast(
                        "tuple[str, ...] | None",
                        writes
                        if writes is None or isinstance(writes, str)
                        else tuple(writes),
                    ),
                    reads_output=reads_output,
                    after_limit=after_limit,
                    trailing=trailing,
                    token=token,
                    doc=summary(func, doc),
                    example=example,
                    listed=listed,
                    guard=guard,
                    starts_with=starts,
                    slot=slot if slot is None or isinstance(slot, str) else tuple(slot),
                    recognise=recognise,
                    print=print,
                    json=json,
                    to_json=to_json,
                    from_json=from_json,
                    shape=described,
                )
            )
            return func

        return register

    # -- operators --------------------------------------------------------

    def operator(
        self,
        words: str,
        *,
        position: t.Literal["infix", "prefix"] = "infix",
        targets: t.Mapping[t.Any, t.Callable[..., t.Any]] | None = None,
        doc: str | None = None,
        example: str = "",
        category: str = "",
    ) -> t.Callable[[F], F]:
        """Register word syntax that is not a function call. `targets` is as
        for `function`: builders with the operator's operands as parameters.

        @plugin.operator("contains")
        def contains(left, right): ...          # `name contains 'x'`

        @plugin.operator("day of week", position="prefix")
        def day_of_week(operand): ...           # `day of week created_at`
        """

        _needs_argument("operator", words, "the operator's words", '"contains"')
        if position not in ("infix", "prefix"):
            raise ValueError(f"position must be 'infix' or 'prefix', not {position!r}")
        if not words.split():
            raise ValueError("an operator needs at least one word")
        _check_operator_spelling(words)
        # Here and not when a query is first compiled with the plugin.
        _check_operator_words(tuple(words.upper().split()), self.name)
        targets = named_targets(targets)

        def register(func: F) -> F:
            self.operators.append(
                OperatorDef(
                    words=tuple(words.upper().split()),
                    build=func,
                    position=position,
                    level="comparison" if position == "infix" else "unary",
                    targets=normalize_targets(
                        targets, lambda fn: lambda args, ctx: fn(*args)
                    ),
                    doc=summary(func, doc),
                    example=example,
                    category=category,
                )
            )
            return func

        return register

    # -- printing ASQL back -----------------------------------------------

    def spelling(
        self, node: type[exp.Expr], *, doc: str | None = None, example: str = ""
    ) -> t.Callable[[F], F]:
        """Say how a node type is printed as ASQL.

            @plugin.spelling(exp.Abs)
            def absolute(node, gen):
                return f"absolute {gen.sql(node, 'this')}"

        Return None to leave that node to the spelling registered for its
        type before this one (the standard library's, another plugin's), or,
        when there is none, to the default way of printing it. `doc`
        (default: the first line of the docstring) and `example` are shown
        by `asql skill --plugin`.
        """
        given: object = node
        if not isinstance(given, type):
            _needs_argument("spelling", given, "the node type", "exp.Abs")

        def register(func: F) -> F:
            self.spellings.append(
                SpellingDef(node=node, fn=func, doc=summary(func, doc), example=example)
            )
            return func

        return register

    # -- escape hatches ---------------------------------------------------

    def syntax(
        self, method: str, *, doc: str | None = None, example: str = ""
    ) -> t.Callable[[F], F]:
        """Layer a function around one of the parser's methods.

            @plugin.syntax("_parse_assignment", example="from t select a ? b : c")
            def ternary(p, parse_next):
                # doc: its docstring, "`a ? b : c`: b where a is true, else c."
                this = parse_next()
                ...

        For grammar no other hook fits. It names sqlglot's own parser methods,
        which are not stable across sqlglot releases. `doc` (default: the
        first line of the docstring) and `example` say what a query can now
        write; `asql skill --plugin` shows them, and a layer without them is
        invisible to whoever writes the queries.
        """
        _needs_argument("syntax", method, "the parser method", '"_parse_assignment"')

        def register(func: F) -> F:
            self.syntax_layers.append(
                SyntaxDef(
                    method=method, fn=func, doc=summary(func, doc), example=example
                )
            )
            return func

        return register

    def table(self, table: str, key: t.Any, value: t.Any) -> None:
        """Set (or, with `asql.core.REMOVE`, delete) one entry of a parser
        lookup table such as `PRIMARY_PARSERS`. Unstable, like `syntax`."""
        self.table_entries.append(TableDef(table=table, key=key, value=value))

    # -- passes -----------------------------------------------------------

    @t.overload
    def rewrite(self, name: F, /) -> F: ...
    @t.overload
    def rewrite(
        self,
        name: str | None = None,
        *,
        stage: Stage = "compile",
        after: t.Sequence[str] = (),
        before: t.Sequence[str] = (),
        targets: t.Sequence[str] = (),
        skip_targets: t.Sequence[str] = (),
    ) -> t.Callable[[F], F]: ...
    def rewrite(
        self,
        name: F | str | None = None,
        *,
        stage: Stage = "compile",
        after: t.Sequence[str] = (),
        before: t.Sequence[str] = (),
        targets: t.Sequence[str] = (),
        skip_targets: t.Sequence[str] = (),
    ) -> F | t.Callable[[F], F]:
        """Register an AST pass `fn(ast, ctx) -> ast | None`, named `name`
        (default: the function's name). `@plugin.rewrite` with nothing after
        it is `@plugin.rewrite()`.

        `targets` / `skip_targets` name dialects as `write=` does
        (`"bigquery"`, `"postgresql"`); a name that is no dialect is refused.
        `after` / `before` name passes of the same stage (checked when the
        plugins are loaded, where every pass is known)."""
        if stage not in ("parse", "compile"):
            raise ValueError(f"stage must be 'parse' or 'compile', not {stage!r}")
        if stage == "parse" and (targets or skip_targets):
            raise ValueError(
                "a parse-stage pass runs before the target is known; "
                "use stage='compile' with targets"
            )
        after, before = _names(after), _names(before)
        # Checked and resolved as a function's `targets` are: a name that is
        # no dialect would be a pass that never runs.
        targets = tuple(target_name(name) for name in _names(targets))
        skip_targets = tuple(target_name(name) for name in _names(skip_targets))

        written = name if isinstance(name, str) else None

        def register(func: F) -> F:
            self.passes.append(
                PassDef(
                    name=written or func.__name__,
                    fn=func,
                    stage=stage,
                    after=tuple(after),
                    before=tuple(before),
                    targets=tuple(targets),
                    skip_targets=tuple(skip_targets),
                )
            )
            return func

        if name is not None and not isinstance(name, str):
            return register(name)
        return register

    # A pass that only raises reads better under this name.
    check = rewrite


def _needs_argument(decorator: str, given: object, what: str, example: str) -> None:
    """`@plugin.step` with nothing after it hands the decorated function in
    where `what` belongs; nothing would be registered under a usable name."""
    if callable(given):
        raise TypeError(
            f"@plugin.{decorator} needs {what}: write "
            f"@plugin.{decorator}({example}) above the function, not "
            f"@plugin.{decorator} alone"
        )


def _names(value: str | t.Sequence[str]) -> tuple[str, ...]:
    """One name or several: `after="spine"` means the pass named spine."""
    return (value,) if isinstance(value, str) else tuple(value)


def _positional_call(
    name: str, func: t.Callable[..., t.Any]
) -> tuple[t.Callable[[list[t.Any], Context | None], t.Any], bool]:
    """`func(a, b, ctx)` as `call(args, ctx)`, and whether it takes the context."""
    # Arguments are passed by position: keyword-only parameters are the
    # function's own options, not something a query can supply.
    positional = (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )
    params = [p for p in inspect.signature(func).parameters.values() if p.name != "ctx"]
    wants_ctx = "ctx" in inspect.signature(func).parameters
    variadic = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    named = [p for p in params if p.kind in positional]
    required = sum(1 for p in named if p.default is inspect.Parameter.empty)

    def call(args: list[t.Any], ctx: Context | None) -> t.Any:
        if len(args) < required or (not variadic and len(args) > len(named)):
            wanted = (
                str(required)
                if required == len(named) and not variadic
                else f"{required} or more"
                if variadic
                else f"{required} to {len(named)}"
            )
            raise ASQLCompilationError.from_code(
                ARGUMENT_COUNT,
                name=name,
                wanted=f"{wanted} argument(s)",
                parameters=", ".join(p.name for p in named),
                count=len(args),
            )
        # Each argument is one operand wherever the function places it, and so
        # is the result: `f(a + 1)` and `2 * f(a)` cannot regroup.
        args = [macros.as_operand(a) if isinstance(a, exp.Expr) else a for a in args]
        built = func(*args, ctx=ctx) if wants_ctx else func(*args)
        return macros.as_operand(built) if isinstance(built, exp.Expr) else built

    return call, wants_ctx


def _parameter_names(func: t.Callable[..., t.Any]) -> list[str]:
    """What a call of `func` takes, for an editor: `["num", "den", "scale?"]`
    (`?` marks a parameter with a default, `...` any number more)."""
    names: list[str] = []
    for param in inspect.signature(func).parameters.values():
        if param.name == "ctx" or param.kind is inspect.Parameter.KEYWORD_ONLY:
            continue
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            names.append("...")
        elif param.kind is not inspect.Parameter.VAR_KEYWORD:
            optional = param.default is not inspect.Parameter.empty
            names.append(f"{param.name}?" if optional else param.name)
    return names


def _positional_builder(name: str, func: t.Callable[..., t.Any]) -> Builder:
    """Adapt `func(a, b, ctx)` to sqlglot's `build(args[, dialect])` protocol."""
    call, wants_ctx = _positional_call(name, func)

    if wants_ctx:
        # sqlglot passes the dialect to builders that name a `dialect` parameter.
        def build_with_dialect(args: list[t.Any], dialect: t.Any) -> t.Any:
            return call(args, Context.from_dialect(dialect))

        return build_with_dialect

    def build(args: list[t.Any]) -> t.Any:
        return call(args, None)

    return build


class Registry:
    """An ordered, conflict-checked set of plugins.

    Built once per plugin set. Everything the parser and `transpile()` need is
    read from here: the function tables, the steps, the operators, the passes
    in run order, and the settings.
    """

    def __init__(self, plugins: t.Sequence[Plugin]) -> None:
        # A plugin given twice counts once; two plugins may not share a name,
        # which is how a registration is attributed in errors.
        self.plugins = tuple({id(plugin): plugin for plugin in plugins}.values())
        names = [plugin.name for plugin in self.plugins]
        for name in names:
            if names.count(name) > 1:
                raise ValueError(
                    f"two plugins are named {name!r}; give each its own name"
                )
        self.settings: dict[str, Setting] = {}
        self.functions: dict[str, FunctionDef] = {}  # by upper-case name or alias
        self.steps: dict[str, StepDef] = {}
        self.operators: list[OperatorDef] = []
        self.diagnostics: dict[str, DiagnosticDef] = {}
        # (kind, key) → the name of the plugin that registered it.
        owners: dict[tuple[str, str], str] = {}
        self._owners = owners

        def claim(kind: str, key: str, plugin: Plugin) -> None:
            holder = owners.get((kind, key))
            if holder == plugin.name:
                raise ValueError(
                    f"{kind} {key.lower()!r} is registered twice by {holder!r}"
                )
            if holder is not None:
                raise ValueError(
                    f"{kind} {key.lower()!r} is registered by both "
                    f"{holder!r} and {plugin.name!r}"
                )
            owners[(kind, key)] = plugin.name

        # id(registration) → how an error names it (`hook`).
        self._hooks: dict[int, Hook] = {}

        def named(record: t.Any, plugin: Plugin, kind: str, name: str) -> None:
            self._hooks[id(record)] = Hook(plugin.name, kind, name)

        all_passes: list[PassDef] = []
        suffixed: list[tuple[Setting, str]] = []
        for plugin in self.plugins:
            for layer in plugin.syntax_layers:
                self._hooks[id(layer)] = Hook(
                    plugin.name,
                    "syntax layer",
                    getattr(layer.fn, "__name__", "") or layer.method,
                    f"around `{layer.method}`",
                )
            for spelling in plugin.spellings:
                named(spelling, plugin, "spelling", spelling.node.__name__)
            for setting in plugin.settings:
                claim("setting", setting.name, plugin)
                _check_entry_suffixes(setting, plugin.name, suffixed)
                named(setting, plugin, "setting", setting.name)
                self.settings[setting.name] = setting
            for diagnostic in plugin.diagnostics:
                claim("diagnostic", diagnostic.code, plugin)
                self.diagnostics[diagnostic.code] = diagnostic
            for function in plugin.functions:
                named(function, plugin, "function", function.name.lower())
                for written in function.names:
                    claim("function", written.upper(), plugin)
                    _check_function_name(written, function, plugin.name)
                    self.functions[written.upper()] = function
            for step in plugin.steps:
                claim("step", step.keyword, plugin)
                named(step, plugin, "step", step.keyword.lower())
                self.steps[step.keyword] = step
            for operator in plugin.operators:
                claim(f"{operator.position} operator", operator.spelling, plugin)
                _check_operator_words(operator.words, plugin.name)
                named(operator, plugin, "operator", operator.spelling)
                self.operators.append(operator)
            for declared in plugin.passes:
                claim("pass", declared.name, plugin)
                named(declared, plugin, "pass", declared.name)
                all_passes.append(declared)
        self.passes: list[PassDef] = order_passes(all_passes)
        # Tables derived from the registrations above, built on first use.
        # A registry is a snapshot of its plugins: one that gains a
        # registration later is given a new registry (`ASQL.with_plugins`).
        self._tables: dict[str, t.Any] = {}
        # Longest word sequence first, so `starts with` wins over `starts`.
        self.operators.sort(key=lambda op: -len(op.words))
        # Two steps that would write the same part of a query, or read the
        # same JSON transform, are refused here, not when a query is printed.
        self.steps_at("")
        self.json_steps()

    def _table(self, name: str, build: t.Callable[[], _T]) -> _T:
        """`build()`, once per registry. The caller must not mutate it."""
        if name not in self._tables:
            self._tables[name] = build()
        return t.cast(_T, self._tables[name])

    def owner(self, kind: str, key: str) -> str | None:
        """The name of the plugin that registered `key` ("function", "step",
        "setting", "pass", "diagnostic"; a function or step by its upper-case
        name), or None."""
        return self._owners.get((kind, key))

    def hook(self, record: t.Any) -> Hook:
        """How an error names one registration (a `FunctionDef`, `StepDef`,
        `OperatorDef`, `PassDef`, `SyntaxDef`, `SpellingDef` or `Setting` of
        this registry's plugins), and what its functions are called through:
        see `asql.core.checked`."""
        found = self._hooks.get(id(record))
        if found is not None:
            return found
        name = (
            getattr(record, "name", None)
            or getattr(record, "keyword", None)
            or getattr(record, "spelling", None)
            or getattr(record, "method", None)
            or type(record).__name__
        )
        kind = type(record).__name__.removesuffix("Def").lower()
        return Hook(UNREGISTERED, kind, str(name).lower())

    def extended(self, plugins: t.Sequence[Plugin]) -> Registry:
        """This registry plus `plugins` (those already present are skipped)."""
        extra = [p for p in plugins if p not in self.plugins]
        return Registry([*self.plugins, *extra]) if extra else self

    # -- tables the parser reads ------------------------------------------

    def function_builders(self) -> t.Mapping[str, Builder]:
        """`Parser.FUNCTIONS` entries: NAME → builder. Read-only, like the
        other function tables: one is built per registry and shared."""
        return self._table(
            "function_builders",
            lambda: MappingProxyType(
                {
                    written: _remembering(written, function, self.hook(function))
                    for written, function in self.functions.items()
                    if function.build is not None and function.call
                }
            ),
        )

    def function_parsers(self) -> dict[str, t.Callable[[t.Any], exp.Expr | None]]:
        """`Parser.FUNCTION_PARSERS` entries: NAME → argument parser. None
        from one is sqlglot's protocol: the call parses to nothing."""
        return {
            written: _checked_parser(function.parse, self.hook(function))
            for written, function in self.functions.items()
            if function.parse is not None
        }

    def natural_functions(self) -> t.Mapping[str, Builder]:
        """NAME → builder for the prefix-word form (`sum amount`)."""
        return self._table(
            "natural_functions",
            lambda: MappingProxyType(
                {
                    written: _remembering(written, function, self.hook(function))
                    for written, function in self.functions.items()
                    if function.natural and function.build is not None
                }
            ),
        )

    def aggregate_functions(self) -> frozenset[str]:
        """The NAMEs (second names included) of the functions declared
        `aggregate=True`."""
        return self._table(
            "aggregate_functions",
            lambda: frozenset(
                written
                for written, function in self.functions.items()
                if function.aggregate
            ),
        )

    def target_builders(self, target: str) -> dict[tuple[str, str], TargetBuilder]:
        """What has an expansion of its own on `target`: ("call", NAME) for a
        function, ("infix" | "prefix", spelling) for an operator → builder."""

        def table() -> dict[str, dict[tuple[str, str], TargetBuilder]]:
            found: dict[str, dict[tuple[str, str], TargetBuilder]] = {}
            for function in self.functions.values():
                for name, build in function.targets.items():
                    found.setdefault(name, {})[("call", function.name.upper())] = (
                        _checked_target(build, self.hook(function), name)
                    )
            for operator in self.operators:
                for name, build in operator.targets.items():
                    key = (operator.position, operator.spelling)
                    found.setdefault(name, {})[key] = _checked_target(
                        build, self.hook(operator), name
                    )
            return found

        return self._table("target_builders", table).get(target.lower(), {})

    def spoken_functions(self) -> t.Mapping[tuple[str, ...], Builder]:
        """(WORD, ...) → builder for the spaced form (`days since x`)."""
        return self._table(
            "spoken_functions",
            lambda: MappingProxyType(
                {
                    tuple(written.split("_")): _remembering(
                        written, function, self.hook(function)
                    )
                    for written, function in self.functions.items()
                    if function.spoken and function.build is not None
                }
            ),
        )

    def spellings(self) -> dict[type[exp.Expr], t.Callable[[t.Any, t.Any], str | None]]:
        """Node type → how to print it as ASQL. Where several spellings are
        registered for one type, the last registered is asked first, and one
        that returns None leaves the node to the one before it (and the
        first, to the default way of printing it)."""
        found: dict[type[exp.Expr], list[t.Callable[[t.Any, t.Any], str | None]]] = {}
        for plugin in self.plugins:
            for spelling in plugin.spellings:
                found.setdefault(spelling.node, []).insert(
                    0, _checked_spelling(spelling.fn, self.hook(spelling))
                )
        return {node: _first_spelling(fns) for node, fns in found.items()}

    def definitions(self) -> list[tuple[str, str]]:
        """(plugin name, ASQL source) for each block of `def` statements."""
        return [
            (plugin.name, source)
            for plugin in self.plugins
            for source in plugin.definitions
        ]

    def syntax_layers(self, beyond: Registry | None = None) -> list[SyntaxDef]:
        """Syntax layers in registration order; with `beyond`, only those of
        plugins that registry does not already have."""
        known = set(beyond.plugins) if beyond else set()
        return [
            layer
            for plugin in self.plugins
            if plugin not in known
            for layer in plugin.syntax_layers
        ]

    def table_entries(self, beyond: Registry | None = None) -> list[TableDef]:
        known = set(beyond.plugins) if beyond else set()
        return [
            entry
            for plugin in self.plugins
            if plugin not in known
            for entry in plugin.table_entries
        ]

    def token_steps(self) -> dict[t.Any, StepDef]:
        """Token type → the step that token starts."""
        table: dict[t.Any, StepDef] = {}
        for step in self.steps.values():
            if step.token is None:
                continue
            if step.token in table:
                raise ValueError(
                    f"steps {table[step.token].keyword!r} and {step.keyword!r} "
                    "start with the same token"
                )
            table[step.token] = step
        return table

    def steps_at(self, slot: str) -> tuple[StepDef, ...]:
        """The steps a node in `slot` of a stage may be when nothing says
        which wrote it: those that `recognise` their own, then the slot's
        own step. A plugin's are asked before the ones it was added to."""

        def build() -> dict[str, tuple[StepDef, ...]]:
            recognisers: dict[str, list[StepDef]] = {}
            owners: dict[str, StepDef] = {}
            for step in self.steps.values():
                for at in step.slots:
                    if step.recognise is not None:
                        recognisers.setdefault(at, []).insert(0, step)
                    elif at in owners:
                        raise ValueError(
                            f"steps {owners[at].keyword.lower()!r} and "
                            f"{step.keyword.lower()!r} both write the {at!r} "
                            "slot; give one a `recognise` hook"
                        )
                    else:
                        owners[at] = step
            return {
                at: (*recognisers.get(at, []), *([owners[at]] if at in owners else []))
                for at in {*recognisers, *owners}
            }

        return self._table("steps_at", build).get(slot, ())

    def json_steps(self) -> t.Mapping[str, StepDef]:
        """Visual JSON transform type → the step that reads it back."""

        def build() -> dict[str, StepDef]:
            table: dict[str, StepDef] = {}
            for step in self.steps.values():
                if step.json is None:
                    continue
                holder = table.get(step.json)
                if holder is not None and holder.from_json is not step.from_json:
                    raise ValueError(
                        f"steps {holder.keyword.lower()!r} and "
                        f"{step.keyword.lower()!r} both read the JSON "
                        f"transform {step.json!r}"
                    )
                table.setdefault(step.json, step)
            return table

        return self._table("json_steps", build)

    def word_steps(self) -> frozenset[str]:
        """Keywords of the steps matched as words."""
        return frozenset(s.keyword for s in self.steps.values() if s.token is None)

    def reserved_step_words(self) -> frozenset[str]:
        return self.word_steps()

    def trailing_steps(self) -> frozenset[str]:
        return frozenset(s.keyword for s in self.steps.values() if s.trailing)

    def operators_at(self, position: str) -> list[OperatorDef]:
        return [op for op in self.operators if op.position == position]

    def describe(self) -> dict[str, t.Any]:
        """What this plugin set adds, by name: for editors, completions and
        documentation that should follow the registry and not a second list."""
        distinct = list({id(f): f for f in self.functions.values()}.values())
        functions = [
            {
                "name": function.name.lower(),
                "aliases": sorted(
                    [alias.lower() for alias in function.aliases]
                    + [
                        other.name.lower()
                        for other in distinct
                        if (other.alias_of or "").upper() == function.name.upper()
                    ]
                ),
                "natural": function.natural,
                "spoken": function.spoken,
                "call": function.call,
                "aggregate": function.aggregate,
                "doc": function.doc,
                "example": function.example,
                "category": function.category,
                "label": function.label,
                "args": list(function.args),
                "returns": function.returns,
            }
            for function in distinct
            if function.alias_of is None
        ]
        return {
            "plugins": [plugin.name for plugin in self.plugins],
            "functions": sorted(functions, key=lambda f: f["name"]),
            # Less the other spellings (`&`) of a step that is listed.
            "steps": sorted(
                (
                    {
                        "keyword": step.keyword.lower(),
                        "doc": step.doc,
                        "example": step.example,
                    }
                    for step in self.steps.values()
                    if step.listed
                ),
                key=lambda step: step["keyword"],
            ),
            "operators": {
                position: sorted(
                    (
                        {
                            "spelling": op.spelling,
                            "doc": op.doc,
                            "example": op.example,
                            "category": op.category,
                        }
                        for op in self.operators_at(position)
                    ),
                    key=lambda op: op["spelling"],
                )
                for position in ("infix", "prefix")
            },
            "passes": {
                stage: [p.name for p in self.passes if p.stage == stage]
                for stage in ("parse", "compile")
            },
            "syntax": [
                {"method": layer.method, "doc": layer.doc, "example": layer.example}
                for layer in self.syntax_layers()
            ],
            "spellings": [
                {
                    "node": spelling.node.__name__,
                    "doc": spelling.doc,
                    "example": spelling.example,
                }
                for plugin in self.plugins
                for spelling in plugin.spellings
            ],
            "settings": {
                name: {
                    "default": setting.default,
                    "choices": list(setting.choices),
                    "group": setting.group,
                    "doc": setting.description,
                    "example": setting.example,
                }
                for name, setting in self.settings.items()
                if name != "schema"
            },
            "diagnostics": {
                code: {
                    "level": declared.level,
                    "title": declared.title,
                    "message": declared.message,
                    "fix": declared.fix,
                    "doc": declared.doc,
                }
                for code, declared in sorted(self.diagnostics.items())
            },
        }

    def setting_defaults(self) -> dict[str, t.Any]:
        return {name: setting.default for name, setting in self.settings.items()}

    def normalize_setting(self, key: str, value: t.Any) -> t.Any:
        setting = self.settings.get(key)
        if setting is None:
            return value
        try:
            return setting.normalize(value)
        except ValueError:
            raise  # a value the setting does not take (`SettingError`)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            hook = self.hook(setting).of("`validate` hook")
            hook.fail(error)

    def filed(
        self,
        values: t.Mapping[str, t.Any],
        group: str | None = None,
        onto: t.Mapping[str, t.Any] | None = None,
    ) -> dict[str, t.Any]:
        """`values` with each entry key filed in its mapping:
        `{"count_alias_prefix": "num"}` is `{"alias_prefixes": {"count":
        "num"}}`, on top of the mapping `values` gives or the default.

        The one place settings given together are filed, by `entry_setting`
        of this registry: whoever gives settings to a dialect hands the keys
        on as written, and the dialect, which has the plugins, asks here.
        `group` leaves the entries of another group's settings alone. An
        entry that is not text is a `SettingError`.

        Where an entry is given both ways (`count_alias_prefix` and `count`
        in `alias_prefixes`), the key is its value, in whichever order they
        were given: the key is the more particular of the two, and the order
        of keyword arguments or of a file's keys says nothing.

        `onto` is settings already filed that `values` are given over (the
        base of a merge): a mapping of `values` goes over the mapping `onto`
        has entry by entry, and anything else replaces.
        """
        filed: dict[str, t.Any] = dict(onto or {})
        entries: list[tuple[str, str, str, t.Any]] = []
        for key, value in values.items():
            form = None if key in self.settings else self.entry_setting(key)
            if form is None or (
                group is not None and self.settings[form[0]].group != group
            ):
                under = filed.get(key)
                if isinstance(under, dict) and isinstance(value, dict):
                    value = {**under, **value}
                filed[key] = value
            else:
                entries.append((key, *form, value))
        for key, name, entry, value in entries:
            if not isinstance(value, str):
                raise SettingError(
                    f"{key} (the entry `{entry}` of `{name}`): expected text, "
                    f"got {value!r}"
                )
            mapping = filed.get(name)
            if mapping is None:
                mapping = self.settings[name].default or {}
            if not isinstance(mapping, dict):
                filed[key] = value  # a bad value for the mapping: reported as that
                continue
            filed[name] = {**mapping, entry: value}
        return filed

    def entry_setting(self, key: str) -> tuple[str, str] | None:
        """`count_alias_prefix` → `("alias_prefixes", "count")`: the mapping
        setting `key` is the flat spelling of one entry of, and the entry
        (`Setting.entry_suffix`). Where the key ends with the suffix of
        several (`_prefix` and `_alias_prefix`), it is the entry of the
        longest. None for any other key."""
        found: tuple[str, str] | None = None
        longest = 0
        for name, setting in self.settings.items():
            suffix = setting.entry_suffix
            if suffix and key.endswith(suffix) and len(suffix) > longest:
                if len(key) > len(suffix):
                    found, longest = (name, key[: -len(suffix)]), len(suffix)
        return found


def _check_operator_spelling(words: str) -> None:
    """Each word of an operator is matched against one token of the query,
    so a word the tokenizer splits (`like-ish` is `like`, `-`, `ish`) is an
    operator that could never match."""
    for word in words.split():
        try:
            tokens = [token.text for token in Tokenizer().tokenize(word)]
        except TokenError:
            tokens = []
        if len(tokens) != 1 or tokens[0].upper() != word.upper():
            read = (
                "reads it as " + ", ".join(f"`{text}`" for text in tokens)
                if tokens
                else "cannot read it"
            )
            raise ValueError(
                f"operator {words!r}: {word!r} is not one word (the tokenizer "
                f"{read}), so the operator could never match. Write its words "
                "in letters, digits and underscores, with spaces between them."
            )


def _check_function_name(written: str, function: FunctionDef, plugin: str) -> None:
    """A function is called where a name can be: one named after a SQL
    keyword that starts no call (`show`, `set`, `values`) is read as the
    keyword, and the call fails as a syntax error about something else."""
    if not function.call and function.parse is None:
        return  # only the paren-free spellings: no call to make
    token = Tokenizer.KEYWORDS.get(written.upper())
    if token is None or token is TokenType.VAR or token in Parser.FUNC_TOKENS:
        return
    raise ValueError(
        f"function {written.lower()!r} (plugin {plugin!r}) could never be "
        f"called: `{written.lower()}` is a SQL keyword, and the tokenizer "
        "reads it as that keyword before any function is looked for. Give "
        "the function another name."
    )


def _check_entry_suffixes(
    setting: Setting, plugin: str, seen: list[tuple[Setting, str]]
) -> None:
    """One key cannot be the entry of two settings. Two that have the same
    suffix would both read every key; one whose suffix ends with another's
    is no clash, as a key is the entry of the longest suffix it ends with
    (`Registry.entry_setting`)."""
    suffix = setting.entry_suffix
    if not suffix:
        return
    for other, owner in seen:
        if suffix == other.entry_suffix:
            raise ValueError(
                f"setting {setting.name!r} (plugin {plugin!r}) and setting "
                f"{other.name!r} (plugin {owner!r}) both have "
                f"entry_suffix={suffix!r}: a key such as `x{suffix}` would be "
                f"an entry of both. Give {setting.name!r} a suffix of its own."
            )
    seen.append((setting, plugin))


def _check_operator_words(words: tuple[str, ...], plugin: str) -> None:
    """An operator is recognized where a plain word can appear, so its first
    word cannot be one the tokenizer already reads as a SQL keyword."""
    first = words[0]
    token = Tokenizer.KEYWORDS.get(first)
    if token is not None and token is not TokenType.VAR:
        raise ValueError(
            f"operator {' '.join(words).lower()!r} cannot start with "
            f"{first.lower()!r} (plugin {plugin!r}): it is a SQL keyword, and the tokenizer "
            "reads it as that keyword before any operator is looked for. An "
            "operator's first word must be a plain word; the words after it "
            "may be anything (`marked internal`, `not within`). For syntax "
            "that has to start at a keyword, layer the parser method that "
            "reads the keyword with plugin.syntax(...)."
        )


def _checked_parser(
    parse: t.Callable[[t.Any], exp.Expr | None], hook: Hook
) -> t.Callable[[t.Any], exp.Expr | None]:
    """A function's own argument parser, called as a hook is."""

    def parser(p: t.Any) -> exp.Expr | None:
        # Not through `hook.call`: see `_remembering`.
        try:
            parsed: t.Any = parse(p)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            hook.fail(error)
        if parsed is not None and not isinstance(parsed, exp.Expr):
            hook.expression(parsed, optional=True)
        checked: exp.Expr | None = parsed
        return checked

    return parser


def _checked_target(build: TargetBuilder, hook: Hook, target: str) -> TargetBuilder:
    """A function's or operator's builder for one target, called as a hook is."""
    hook = hook.of(f"builder for `{target}`")

    def builder(args: list[exp.Expr], ctx: Context) -> exp.Expr:
        built: exp.Expr = hook.expression(hook.call(build, args, ctx))
        return built

    return builder


def _checked_spelling(
    fn: t.Callable[[t.Any, t.Any], str | None], hook: Hook
) -> t.Callable[[t.Any, t.Any], str | None]:
    """A spelling, called as a hook is: text, or None to decline."""

    def spell(node: t.Any, generator: t.Any) -> str | None:
        written: str | None = hook.text(hook.call(fn, node, generator), optional=True)
        return written

    return spell


def _first_spelling(
    spellings: list[t.Callable[[t.Any, t.Any], str | None]],
) -> t.Callable[[t.Any, t.Any], str | None]:
    """The spellings of one node type as one: the first that answers."""
    if len(spellings) == 1:
        return spellings[0]

    def spell(node: t.Any, generator: t.Any) -> str | None:
        for spelling in spellings:
            written = spelling(node, generator)
            if written is not None:
                return written
        return None

    return spell


def _remembering(written: str, function: FunctionDef, hook: Hook) -> Builder:
    """The function's builder as sqlglot calls it.

    sqlglot calls build(args) and, on a TypeError, build(args, dialect=...).
    A function that wants the dialect asks for that retry before any of its
    own code runs, so a TypeError raised inside a function is never mistaken
    for the protocol: it is reported as the function's own
    (`ERR-PLUGIN-HOOK-RAISED`). The result is checked, and tagged with the
    written call when the function asks to be remembered.

    None from a builder that takes the raw argument list (`Plugin.builder`)
    says the function has no reading for these arguments
    (`ERR-ARGUMENTS-REFUSED`). A function whose arguments the framework
    counted itself (`Plugin.function`) has nothing left to say with None:
    it is a `return` left out, and reported as the plugin's mistake.
    """
    build = function.build
    assert build is not None
    wants_dialect = takes_dialect(build)
    if written.upper() != function.name.upper():
        hook = Hook(hook.plugin, hook.kind, written.lower())

    def run(args: list[t.Any], dialect: t.Any) -> t.Any:
        return build(args, dialect) if wants_dialect else build(args)

    def builder(args: list[t.Any], dialect: t.Any = None) -> t.Any:
        if wants_dialect and dialect is None:
            raise TypeError(f"{written.lower()}() needs the dialect")
        # The function is called from this frame, not through `hook.call`:
        # a call nested in a call nested in a `def` is as deep on the Python
        # stack as the query is, and every frame here is one fewer level a
        # query can have (ERR-NESTED-TOO-DEEPLY).
        try:
            if function.targets:
                # Where the arguments are in what is built, for the target's
                # builder to find them (asql/core/targets.py).
                built = building(
                    "call", function.name.upper(), args, lambda: run(args, dialect)
                )
            elif wants_dialect:
                built = build(args, dialect)
            else:
                built = build(args)
        except PASSES_THROUGH:
            raise
        except Exception as error:  # noqa: BLE001 (`fail` raises)
            hook.fail(error)
        if built is None and not function.checks_arguments:
            raise ASQLCompilationError.from_code(
                ARGUMENTS_REFUSED, name=written.lower()
            )
        if not isinstance(built, exp.Expr):
            hook.expression(built)
        if function.checks_arguments:
            arguments_checked(built)
        if function.aggregate:
            declare_aggregate(built, args)
        return remember_call(written, args, built) if function.remember else built

    return builder
