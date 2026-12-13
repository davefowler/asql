"""
VisualASQLGenerator - Generates JSON representation from SQLGlot AST.

This generator outputs a structured JSON format suitable for visual query builders,
with column tracking at each pipeline stage.

Output format is always an array of pipelines:
    [
        {"name": "cte_name", "from": {...}, "transforms": [...], "set_operation": {...}},
        {"name": null, "from": {...}, "transforms": [...]}
    ]

Losslessness contract
---------------------
``asql.json_schema.json_to_asql`` turns this JSON back into ASQL, and users
toggle between the two freely, so the round trip must preserve meaning
exactly. Everything the visual form can model is emitted as structured
transforms and expression nodes; anything it cannot is emitted as an explicit
``raw`` node holding ASQL text that ``json_to_asql`` reproduces verbatim:

- ``{"type": "raw", "asql": "..."}``: an expression or an order-by key.
- ``{"from": {"table": "", "raw": "..."}}``: a FROM source that is not a table.
- ``{"raw": "...", ...}`` on a pipeline: the whole pipeline body.

Names (tables, columns, aliases) are emitted raw, without quotes;
``json_to_asql`` backtick-quotes whatever is not a plain identifier.
Expression text (``expression`` fields and ``raw`` nodes) is ASQL and is
pasted verbatim.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import typing as t
from typing import TypeGuard

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.generator import Generator
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import MappingSchema

from asql.core import Registry
from asql.core.checked import Signal
from asql.core.macros import nested_too_deeply
from asql.core.pipeline import PIPELINE_META, Pipeline
from asql.core.provenance import (
    ABSORBED_META,
    DEFINITIONS_META,
    SETTINGS_META,
    StepOrigin,
    Written,
    origin_of,
    written,
)
from asql.core.steps import NAME_SLOT, SOURCE_SLOTS, Stage
from asql.dialect import ASQL, reads_back
from asql.dialect.generator import (
    ASQLGenerator,
    printed_lines,
    reads_a_subquery_in_order,
    trunc_sql,
)
from asql.dialect.reads_back import of_the_language
from asql.dialect.staging import (
    AUTO_CTE_RE,
    CARRIED_HELPERS,
    CARRIED_KEY,
    HIDES_HELPERS_OF,
    ORDER_BEFORE_PROJECTION,
    PipelineStage,
    stage_order,
)
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.functions import (
    ALIAS_FUNC_META,
    OVER_META,
    unit_function_arg,
)
from asql.json_schema import name_sql, quote_identifier
from asql.stdlib import REGISTRY, operators as stdlib_operators
from asql.stdlib.diagnostics.visual import STAR_MODIFIER
from asql.stdlib.rewrites.carried_order import written_out

# Spellings for the ASQL text carried in the JSON. Function style keeps every
# spelling a call the ASQL parser reads back to the same node (`COALESCE(a, b)`
# rather than `a ?? b`, `COUNT(*)` rather than `#`).
_TEXT_DIALECT = ASQL(
    coalesce="function", count="function", cast="function", equality="single"
)

# `contains 'x'` is parsed to LIKE '%x%'; the meta tag names the written
# operator and this table says how the value was wrapped into the pattern.
_STRING_OP_WRAPS: dict[str, tuple[str, str, str]] = {
    "contains": ("contains", "%", "%"),
    "icontains": ("icontains", "%", "%"),
    "starts with": ("starts_with", "", "%"),
    "istarts with": ("istarts_with", "", "%"),
    "ends with": ("ends_with", "%", ""),
    "iends with": ("iends_with", "%", ""),
}

# Word operators the JSON models with node types of its own; any other
# operator origin is carried as raw ASQL text.
_JSON_OPERATORS = frozenset(op.spelling for op in stdlib_operators.plugin.operators)

# Select args the pipeline model understands; a SELECT with anything else set
# (named windows, laterals, hints, ...) becomes a raw pipeline.
_SUPPORTED_SELECT_ARGS = frozenset(
    {
        "with_",
        "expressions",
        "from_",
        "joins",
        "where",
        "group",
        "having",
        "qualify",
        "order",
        "limit",
        "offset",
        "distinct",
    }
)


def _backticked(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _name_part(identifier: exp.Identifier) -> str | None:
    """An identifier for a name slot, or None when no name slot can hold it.

    json_to_asql quotes a name exactly when it is not a plain identifier, and
    splits name slots on dots. A name it would get wrong (a quoted name that
    looks plain, or holds a dot, a backtick or an operator character) is
    pre-quoted here, which json_to_asql pastes as written. An unquoted name it
    would quote (`$1`) has no spelling in a name slot: the caller carries the
    expression as text instead.
    """
    name = identifier.name
    plain = quote_identifier(name) == name
    if not identifier.args.get("quoted"):
        return name if plain else None
    if plain or name_sql(name) != quote_identifier(name):
        return _backticked(name)
    return name


class _TextGenerator(ASQLGenerator):
    """ASQL spelling for the text the JSON carries (expressions, raw nodes).

    Expressions use ASQL spellings (`month(x)`, `week(x)`, backticked names)
    so the ASQL parser reads them back to the same nodes. Statement shapes
    (SELECT, WITH, FROM, JOIN) use plain SQL, which ASQL also accepts and
    which nests inside parentheses where the pipeline form does not.
    """

    # The JSON it is part of is what is read back.
    READS_BACK = False

    with_sql = Generator.with_sql
    # `* EXCLUDE (...)`, which the ASQL parser reads (not BigQuery's EXCEPT)
    STAR_EXCEPT = "EXCLUDE"

    # Set for a statement that is the tree the parser read: a pipeline
    # inside it is then written as its text.
    as_written = False

    def select_sql(self, expression: exp.Select) -> str:
        record = expression.meta.get(PIPELINE_META)
        if (
            self.as_written
            and record is not None
            and record.text
            # A step after a set operation's last branch is the operation's.
            and not isinstance(expression.parent, exp.SetOperation)
        ):
            return str(record.text)
        # An `order by` written before the projection reads the input
        # columns; after SQL's SELECT a name reads the alias first
        # (`SELECT -x AS x ... ORDER BY x`), so it is qualified.
        order = expression.args.get("order")
        if order is not None and order.meta.get(ORDER_BEFORE_PROJECTION):
            expression = _order_reads_input(expression)
        return Generator.select_sql(self, expression)

    def group_sql(self, expression: exp.Group) -> str:
        # `group by month(d) as m` holds its alias until a pass resolves it
        # (to `GROUP BY m`, the SELECT's column): SQL's GROUP BY has no AS.
        if any(isinstance(each, exp.Alias) for each in expression.expressions):
            expression = expression.copy()
            for each in list(expression.expressions):
                if isinstance(each, exp.Alias):
                    each.replace(exp.column(each.args["alias"].copy()))
        return Generator.group_sql(self, expression)

    from_sql = Generator.from_sql
    join_sql = Generator.join_sql

    def ordered_sql(self, expression: exp.Ordered) -> str:
        # SQL's `key [DESC]`. ASQL reads a leading `-` on a key as
        # descending, in the SQL it reads too.
        if self.sql(expression, "this").startswith("-"):
            expression = expression.copy()
            expression.set("this", exp.Paren(this=expression.this))
        return Generator.ordered_sql(self, expression)

    def if_sql(self, expression: exp.If) -> str:
        # IF(c, a, b) parses back to exp.If; CASE WHEN would come back as exp.Case,
        # which some dialects (Snowflake IFF) print differently.
        return self.func(
            "IF",
            expression.this,
            expression.args.get("true"),
            expression.args.get("false"),
        )

    def trycast_sql(self, expression: exp.TryCast) -> str:
        # ASQL's own printer drops the TRY_; this text is read back.
        this = self.sql(expression, "this")
        return f"TRY_CAST({this} AS {self.sql(expression, 'to')})"

    def groupconcat_sql(self, expression: exp.GroupConcat) -> str:
        """`STRING_AGG(x, sep ORDER BY k)`, the spelling the ASQL parser reads
        back; the default (`GROUP_CONCAT(x ORDER BY k, sep)`) comes back with
        the separator as a second sort key."""
        extras = {
            key
            for key, value in expression.args.items()
            if value and key not in ("this", "separator")
        }
        if extras:
            return self.function_fallback_sql(expression)
        value = expression.this
        order = ""
        if isinstance(value, exp.Order):
            order = f" ORDER BY {self.expressions(value, flat=True)}"
            value = value.this
        separator = self.sql(expression, "separator")
        separator = f", {separator}" if separator else ""
        return f"STRING_AGG({self.sql(value)}{separator}{order})"

    def star_sql(self, expression: exp.Star) -> str:
        for key in ("replace", "rename"):
            if expression.args.get(key):
                # ASQL reads `replace` / `rename` after a star as its own
                # steps, which move the column to the end without a schema.
                raise ASQLCompilationError.from_code(
                    STAR_MODIFIER, node=expression, modifier=key.upper()
                )
        return super().star_sql(expression)

    def sql(
        self,
        expression: str | exp.Expr | None,
        key: str | None = None,
        comment: bool = True,
    ) -> str:
        # An ASQL-only function (`days_since(x)`, `slugify(x)`) is spelled as
        # written, not as the SQL it expanded to.
        if key is None and isinstance(expression, exp.Expr):
            origin = origin_of(expression)
            if origin and (origin.kind == "call" or origin.name not in _JSON_OPERATORS):
                text = origin.spell(self.sql)
                over = expression.meta.get(OVER_META)
                if over:
                    text += f" over {self.sql(exp.column(over))}"
                return text
        return super().sql(expression, key, comment)

    TRANSFORMS: t.ClassVar[dict[type[exp.Expr], t.Callable[..., str]]] = {}


def _inside_a_query(node: exp.Expr, top: exp.Expr) -> bool:
    """Whether a query below `top` holds `node`."""
    parent = node.parent
    while parent is not None and parent is not top:
        if isinstance(parent, exp.Query):
            return True
        parent = parent.parent
    return False


def _text_pipeline(text: str) -> dict[str, t.Any]:
    """A pipeline that is ASQL text."""
    return {
        "name": None,
        "from": {"table": "", "raw": text, "output_columns": []},
        "transforms": [],
        "raw": text,
    }


class _WholeStatement(Signal):
    """The statement is carried as one piece of text (see `_raw_pipeline`)."""


def _reads_a_column_added(tree: exp.Expr) -> bool:
    """Whether a SELECT in `tree` sorts by a column the compiler added to the
    stage it reads (`carried_order`)."""
    return any(
        isinstance(order := select.args.get("order"), exp.Order)
        and bool(order.meta.get(CARRIED_HELPERS))
        for select in tree.find_all(exp.Select)
    )


def _adds_a_column(tree: exp.Expr) -> bool:
    """Whether a SELECT in `tree` returns a column the compiler added for a
    stage that reads it in order (`staging.carried_key`)."""
    return any(
        projection.meta.get(CARRIED_KEY)
        for select in tree.find_all(exp.Select)
        for projection in select.expressions
    )


def _order_reads_input(select: exp.Select) -> exp.Select:
    """A copy of `select` whose ORDER BY keys that name one of its aliases
    (other than the column itself) read the FROM relation's column."""
    source = select.args.get("from_")
    relation = source.this.alias_or_name if source is not None else ""
    shadowed = {
        projection.alias
        for projection in select.expressions
        if isinstance(projection, exp.Alias)
        and not (
            isinstance(projection.this, exp.Column)
            and projection.this.name == projection.alias
        )
    }
    if not relation or not shadowed:
        return select
    select = select.copy()
    for column in select.args["order"].find_all(exp.Column):
        if not column.table and column.name in shadowed:
            column.set("table", exp.to_identifier(relation))
    return select


def _visual_trunc_sql(generator: Generator, expression: exp.DateTrunc) -> str:
    """`month(x)` only when that is what was written; SQL DATE_TRUNC stays
    DATE_TRUNC so its auto alias (`date_trunc_x`) survives the round trip."""
    unit = expression.args.get("unit")
    if expression.meta.get(ALIAS_FUNC_META) or isinstance(unit, exp.WeekStart):
        return trunc_sql(expression, generator)
    return generator.func("DATE_TRUNC", unit, expression.this)


# What the JSON's text spells its own way, on top of the registry's spellings.
# Spine is not a sqlglot class, so it is dispatched through TRANSFORMS.
_TEXT_TRANSFORMS: dict[type[exp.Expr], t.Callable[..., str]] = {
    Spine: lambda self, e: f"spine({self.sql(e, 'this')})",
    exp.DateTrunc: lambda self, e: _visual_trunc_sql(self, e),
}
_TextGenerator.TRANSFORMS = {**ASQLGenerator.TRANSFORMS, **_TEXT_TRANSFORMS}


class VisualASQLGenerator(Generator):
    """Generator that outputs JSON array of pipelines with column tracking."""

    # The steps, and how each is written as transforms (`to_json` hooks).
    REGISTRY: t.ClassVar[Registry] = REGISTRY
    # An identifier as a name slot holds it: what the hooks spell names with.
    name_part = staticmethod(_name_part)

    # Prints the ASQL text the JSON carries; a plugin-aware subclass swaps it.
    TEXT_GENERATOR: t.ClassVar[type[_TextGenerator]] = _TextGenerator

    @classmethod
    def for_registry(cls, registry: Registry) -> type[VisualASQLGenerator]:
        """A JSON generator whose ASQL text uses `registry`'s spellings."""
        spellings = ASQLGenerator.for_registry(registry).TRANSFORMS
        text_generator = type(
            "_TextGenerator",
            (_TextGenerator,),
            {
                "TRANSFORMS": {**spellings, **_TEXT_TRANSFORMS},
                "REGISTRY": registry,
            },
        )
        return type(
            cls.__name__,
            (cls,),
            {"TEXT_GENERATOR": text_generator, "REGISTRY": registry},
        )

    _BINARY_OP_MAP: t.ClassVar[dict[type[exp.Expr], str]] = {
        exp.EQ: "=",
        exp.NEQ: "!=",
        exp.LT: "<",
        exp.GT: ">",
        exp.LTE: "<=",
        exp.GTE: ">=",
        exp.And: "AND",
        exp.Or: "OR",
        exp.Add: "+",
        exp.Sub: "-",
        exp.Mul: "*",
        exp.Div: "/",
        exp.Mod: "%",
        exp.DPipe: "||",
    }

    _SET_OP_MAP: t.ClassVar[dict[type[exp.Expr], str]] = {
        exp.Union: "union",
        exp.Intersect: "intersect",
        exp.Except: "except",
    }

    def __init__(self, *, schema: MappingSchema | None = None, **kwargs: t.Any) -> None:
        # `schema` is keyword-only: a positional argument is sqlglot's `pretty`.
        super().__init__(**kwargs)
        self._schema = schema
        # ids of the nodes whose comments a transform already carries
        self._commented: set[int] = set()
        # table → the columns the pipeline being written reads from it
        self._inferred: dict[str, list[dict[str, t.Any]]] = {}
        # each node as the compiler writes it out (`carried_order.written_out`)
        self._written_out: dict[int, exp.Expr] = {}
        self._text_generator = self.TEXT_GENERATOR(
            dialect=_TEXT_DIALECT, comments=False
        )
        # The plugins' steps whose hooks wrote a part of the statement
        # (`asql.dialect.reads_back`).
        self._plugin_steps: list[str] = []
        # The statement is the tree its text was read to: it is written
        # from the record of its pipelines (`asql.core.provenance`).
        self._record: Written | None = None
        # While a pipeline is written from its record: the clauses a hook
        # wrote, and the steps a pass folded into a clause, by id.
        self._by_hook: set[int] = set()
        self._absorbed: dict[int, exp.Expr] = {}

    def generate(self, expression: exp.Expr, copy: bool = True) -> str:
        """Generate JSON string from AST - always outputs array format."""
        try:
            return self._generate(expression, copy)
        except RecursionError:
            # The tree is walked, and its text printed, on the Python stack.
            raise nested_too_deeply() from None

    def _generate(self, expression: exp.Expr, copy: bool) -> str:
        """The JSON for `expression`. Where a plugin's hook wrote a part of
        it, the JSON is read back as ASQL and compared with `expression`
        before it is returned (`asql.dialect.reads_back`)."""
        from asql.json_schema import json_to_asql

        if copy:
            expression = expression.copy()
        self._record = written(expression)
        self._text_generator.as_written = self._record is not None
        self._plugin_steps = []
        text = self._written(expression)
        if self._plugin_steps:
            reads_back.check(
                expression,
                json_to_asql(json.loads(text), self.REGISTRY),
                self._plugin_steps,
                self.dialect,
                self.REGISTRY,
                with_settings=False,
            )
        return text

    def _written(self, expression: exp.Expr) -> str:
        definitions = expression.meta.get(DEFINITIONS_META)
        settings = expression.meta.get(SETTINGS_META)

        # Build JSON structure (always an array)
        self._commented = set()
        # What each node is with the carried orders written out: the SQL
        # text the JSON carries has no stage to go on from (`_written_out`).
        self._written_out = written_out(expression, self._schema)[1]
        as_text = False
        try:
            result = self._build_pipelines(expression)
        except _WholeStatement:
            as_text = self._record is not None
            result = [
                # As it was written, comments and all.
                _text_pipeline(self._record.text)
                if self._record is not None
                else self._raw_pipeline(expression, with_emitted=False)
            ]
        if result and not as_text and (leftover := self._take_comments(expression)):
            # On a node no transform stands for (the set operation itself).
            result[-1].setdefault("comments", []).extend(leftover)
        if definitions and result:
            # `def` lines in scope, as ASQL text: the pipelines spell calls to
            # them (`safe_divide(a, b)`), so the text has to travel along.
            result[0]["definitions"] = list(definitions)
        if settings and result:
            # `SET` statements in effect, as written: they change how the
            # text is read (`week_start`) and compiled (`auto_spine`).
            # `after_definitions` places one among the `def` lines, whose
            # bodies are read under the settings before them.
            result[0]["settings"] = [
                {"asql": text, **({"after_definitions": after} if after else {})}
                for after, text in settings
            ]

        return json.dumps(result, indent=2)

    # ------------------------------------------------------------------
    # Text helpers
    # ------------------------------------------------------------------

    def _queries_written(self, expr: exp.Expr) -> exp.Expr:
        """`expr` with each query in it as the compiler writes it out; the
        rest (a modelled pipeline's own `s.*`) as it is."""
        if isinstance(expr, exp.Query):
            return self._written_out.get(id(expr), expr)
        copy = expr.copy()
        outermost = [
            (copied, written)
            for original, copied in zip(expr.walk(), copy.walk(), strict=True)
            if isinstance(original, exp.Query)
            and (written := self._written_out.get(id(original))) is not None
            and not _inside_a_query(original, expr)
        ]
        for copied, written in outermost:
            copied.replace(written.copy())
        return copy

    def text(self, expr: exp.Expr) -> str:
        """ASQL text for a node, as pasted verbatim by json_to_asql: with
        the carried orders in it written out (`_written_out`)."""
        if (
            self._record is None
            and self._written_out
            and expr.find(exp.Query) is not None
        ):
            expr = self._queries_written(expr)
        return self._text_generator.generate(expr, copy=False).strip()

    def raw(self, expr: exp.Expr) -> dict[str, t.Any]:
        return {"type": "raw", "asql": self.text(expr)}

    @staticmethod
    def is_plain_column(expr: exp.Expr) -> TypeGuard[exp.Column]:
        """A column reference json_to_asql can emit from its name alone."""
        if not (
            isinstance(expr, exp.Column)
            and isinstance(expr.this, exp.Identifier)
            and not expr.args.get("db")
            and not expr.args.get("catalog")
        ):
            return False
        table = expr.args.get("table")
        return _name_part(expr.this) is not None and (
            table is None or _name_part(table) is not None
        )

    @staticmethod
    def column_name(column: exp.Column) -> str:
        """Name-slot spelling of a plain column: `col` or `t.col`."""
        name = _name_part(column.this) or column.name
        table = column.args.get("table")
        return f"{_name_part(table) or table.name}.{name}" if table else name

    @staticmethod
    def alias_name(node: exp.Expr) -> str:
        """Name-slot spelling of a node's alias: quoted here when it was
        written quoted and json_to_asql would not quote it by itself."""
        alias = node.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            alias = alias.this
        if isinstance(alias, exp.Identifier):
            return _name_part(alias) or alias.name
        return str(node.alias)

    def name_or_text(self, expr: exp.Expr) -> str:
        """Raw name for a plain column, ASQL text for anything else."""
        if self.is_plain_column(expr):
            return self.column_name(expr)
        return self.text(expr)

    # ------------------------------------------------------------------
    # Pipelines
    # ------------------------------------------------------------------

    def _build_pipelines(self, expression: exp.Expr) -> list[dict[str, t.Any]]:
        """Build array of pipeline representations."""
        pipelines: list[dict[str, t.Any]] = []
        if isinstance(expression, exp.Semicolon):
            return pipelines  # an empty statement (`;` with only comments)

        # Handle CTEs (WITH clause) - note: SQLGlot uses 'with_' not 'with'
        with_clause = (
            expression.args.get("with_")
            if isinstance(expression, (exp.Select, exp.SetOperation))
            else None
        )
        if with_clause and with_clause.args.get("recursive"):
            # `recurse` / WITH RECURSIVE has no pipeline form.
            raise _WholeStatement
        if self._record is not None:
            if expression.meta.get(PIPELINE_META) is not None:
                return self._recorded_pipelines(t.cast(exp.Select, expression))
            if with_clause:
                # Stages of pipelines that are branches of a set operation.
                raise _WholeStatement
        known_ctes: set[str] = set()
        # A stage read on under the name a `stash as` gave its rows
        # (`_names_the_rows`): stage name → that name.
        renamed: dict[str, str] = {}
        selects: list[exp.Expr | None] = []
        if with_clause:
            for cte in with_clause.expressions:
                cte_name = cte.alias
                cte_query = cte.this
                previous = pipelines[-1] if pipelines else None
                if previous is not None and self._names_the_rows(cte, previous):
                    # `... stash as s` of rows sorted by a key they do not
                    # have: one pipeline, `s`, which the steps after it go on
                    # from (the compiler's stage is made again when the
                    # text is read).
                    stage = str(previous.get("_cte"))
                    previous["name"] = self.alias_name(cte)
                    renamed[stage] = str(previous["name"])
                    known_ctes.add(cte_name)
                    continue
                if isinstance(cte_query, exp.Select):
                    pipeline = self._build_single_pipeline(
                        cte_query, cte_name, frozenset(known_ctes)
                    )
                else:
                    pipeline = self._raw_pipeline(cte_query)
                pipeline["name"] = self.alias_name(cte)
                pipeline["_cte"] = cte_name
                self._add_pipeline(pipelines, selects, pipeline, cte_query)
                known_ctes.add(cte_name)

        # Handle set operations (UNION, INTERSECT, EXCEPT)
        if isinstance(expression, exp.SetOperation):
            self._build_set_operation_pipelines(
                expression, pipelines, frozenset(known_ctes)
            )
        elif isinstance(expression, exp.Select):
            if self._schema:
                # Types only. The tree is the user's query and is printed
                # back as such: qualifying it (or expanding its stars) would
                # hand them a different query than they wrote.
                with contextlib.suppress(SqlglotError):
                    expression = annotate_types(expression, schema=self._schema)

            pipeline = self._build_single_pipeline(
                expression, None, frozenset(known_ctes)
            )
            pipeline["name"] = None  # Final output pipeline
            self._add_pipeline(pipelines, selects, pipeline, expression)
        else:
            pipelines.append(self._raw_pipeline(expression))
            selects.append(None)

        self._mark_continuations(pipelines, selects, renamed)
        if any(
            pipeline.get("raw") and not previous.get("set_operation")
            for previous, pipeline in itertools.pairwise(pipelines)
        ):
            # SQL text after a pipeline is read as its steps (`select ...`):
            # the whole statement is the text then.
            raise _WholeStatement
        for pipeline in pipelines:
            pipeline.pop("_cte", None)
        return pipelines

    def _recorded_pipelines(self, select: exp.Select) -> list[dict[str, t.Any]]:
        """The pipelines of a statement written from its record: one for
        each pipeline the parser read, the stages it closed (`__tmpN`) as
        the steps they were."""
        with_ = select.args.get("with_")
        ctes: list[exp.CTE] = list(with_.expressions) if with_ else []
        ends: list[tuple[int, t.Any, exp.CTE | None]] = [
            (index, cte.meta[PIPELINE_META], cte)
            for index, cte in enumerate(ctes)
            if cte.meta.get(PIPELINE_META) is not None
        ]
        ends.append((len(ctes), select.meta.get(PIPELINE_META), None))
        pipelines: list[dict[str, t.Any]] = []
        start = 0
        for index, record, stash in ends:
            if not isinstance(record, Pipeline) or record.stages < start:
                raise _WholeStatement
            for cte in ctes[start : record.stages]:
                # Of a WITH clause: a pipeline of its own, read by its body.
                inner = cte.this.meta.get(PIPELINE_META)
                if not isinstance(inner, Pipeline) or cte.this.args.get("with_"):
                    raise _WholeStatement
                self._add_recorded(pipelines, [cte], cte.this, inner, cte)
            own = ctes[record.stages : index + 1]
            last = stash.this if stash is not None else select
            self._add_recorded(pipelines, own, last, record, stash)
            start = index + 1
        return pipelines

    def _add_recorded(
        self,
        pipelines: list[dict[str, t.Any]],
        own: list[exp.CTE],
        last: exp.Expr,
        record: Pipeline,
        stash: exp.CTE | None,
    ) -> None:
        """Add the pipeline `record`: `own` are the CTEs it made (its
        stages, and the one `stash as` named, `stash`), `last` the SELECT
        it ends as."""
        chain = list(dict.fromkeys([*(cte.this for cte in own), last]))
        found = self._recorded_pipeline(chain, own, record, stash)
        previous = pipelines[-1] if pipelines else None
        table = found[0]["from"].get("table")
        if previous is not None and table and table == previous.get("name"):
            # It starts at a `from` of its own.
            found[0]["continues"] = False
        pipelines += found

    def _recorded_pipeline(
        self,
        chain: list[exp.Expr],
        own: list[exp.CTE],
        record: Pipeline,
        stash: exp.CTE | None,
    ) -> list[dict[str, t.Any]]:
        """A pipeline from its record: the SELECTs of `chain` are the
        stages its steps were folded into. One pipeline of the JSON up to
        each `stash as`, named by it."""
        steps, from_first = record.origins, record.from_first
        stages: list[Stage] = []
        names = {cte.alias for cte in own}
        for select in chain:
            source = select.args["from_"].this if select.args.get("from_") else None
            if (
                not isinstance(select, exp.Select)
                or source is None
                or reads_a_subquery_in_order(select)
                or any(
                    value and key not in _SUPPORTED_SELECT_ARGS and key != "with_"
                    for key, value in select.args.items()
                )
                # A stage reads the one before it, and nothing else does.
                or (
                    stages
                    and not (isinstance(source, exp.Table) and source.name in names)
                )
            ):
                raise _WholeStatement
            parent = select.parent
            stage = PipelineStage(
                select,
                self.REGISTRY,
                name=parent.alias if isinstance(parent, exp.CTE) else None,
                known=frozenset(self._ctes_before(select)),
            )
            stage.recorded = True
            stages.append(stage)

        if any(origin.rebuilt for origin in steps):
            # The SELECTs are not the steps folded, one after the other.
            raise _WholeStatement

        def of_step(origin: StepOrigin) -> t.Callable[[], list[dict[str, t.Any]]]:
            return lambda: self._origin_transforms(origin, stages, id(origin) in merged)

        units: list[tuple[Stage, t.Callable[[], list[dict[str, t.Any]] | None]]] = []
        first = stages[0]
        # What no step wrote is what the steps follow: the joins of the
        # FROM, or the clauses of a SQL query, which are written first
        # when no step added to one of them.
        head = [
            (slot, node)
            for slot, node in first.pieces()
            if first.origin(slot, node) is None and (slot == "joins" or not from_first)
        ]
        if not from_first and not all(origin.whole for origin in steps):
            raise _WholeStatement
        units += self._slot_units(first, head)
        self._by_hook = set()
        self._absorbed = {
            id(origin): node
            for stage in stages
            for _, node in stage.pieces()
            for origin in node.meta.get(ABSORBED_META, ())
        }
        # `where a where b` is one WHERE: steps one after the other that
        # share a clause are written as the clause, once.
        # Only where the last of them still holds all it wrote.
        held = {
            id(origin): sum(len(stage.written_by(origin)) for stage in stages)
            for origin in steps
        }
        if any(
            origin.marked and not held[id(origin)] and not origin.taken_by
            for origin in steps
            if id(origin) not in self._absorbed
        ):
            # What a step wrote is not in the pipeline's SELECTs: a set
            # operation took the ORDER BY of its last branch.
            raise _WholeStatement
        merged: set[int] = set()
        skipped: set[int] = set()
        for origin, following in reversed(list(itertools.pairwise(steps))):
            if (
                origin.marked
                and not held[id(origin)]
                and origin.taken_by == [following]
                and self._of_the_language(origin, following)
                and (
                    id(following) in skipped
                    or (
                        held[id(following)] == following.marked
                        and not following.taken_by
                    )
                )
            ):
                skipped.add(id(origin))
                merged.add(id(following))
        # The steps up to each `stash as` are a pipeline it names, which
        # the steps after it go on from.
        naming = self.REGISTRY.steps_at(NAME_SLOT)
        named = [cte for cte in own if not AUTO_CTE_RE.fullmatch(cte.alias)]
        if stash is not None and stash in named:
            named.remove(stash)
        cuts = [
            index
            for index, origin in enumerate(steps)
            if self.REGISTRY.steps.get(origin.keyword) in naming
        ]
        if stash is not None and cuts and cuts[-1] == len(steps) - 1:
            cuts.pop()  # the one that ends it: `stash`
            steps = steps[:-1]
        starts: list[Stage | None] = [first]
        for cte in named:
            starts.append(
                next(
                    (
                        stage
                        for stage in stages[1:]
                        if isinstance(stage.source, exp.Table)
                        and cte.alias in (stage.source.name, stage.source.alias)
                    ),
                    None,
                )
            )
        if len(cuts) != len(named) or None in starts:
            cuts, named, starts = [], [], [first]  # each as its text, then
        pipelines: list[dict[str, t.Any]] = []
        bounds = [-1, *cuts, len(steps)]
        for part, (after, upto) in enumerate(itertools.pairwise(bounds)):
            mine = [
                (first, of_step(origin))
                for origin in steps[after + 1 : upto]
                if id(origin) not in skipped
            ]
            if part and not mine and upto == len(steps):
                break  # nothing follows the last `stash as`
            start = starts[part]
            assert start is not None
            pipeline = self._pipeline_json(start, [*units, *mine], stages)
            units = []
            if part:
                # It goes on from the pipeline named before it, by its name
                # (the SELECT may read the stage under that name).
                if "raw" in pipeline["from"]:
                    raise _WholeStatement
                pipeline["from"].update(table=named[part - 1].alias, alias=None)
            ends = named[part] if part < len(named) else stash
            pipeline["name"] = self.alias_name(ends) if ends is not None else None
            pipelines.append(pipeline)
        if any(
            not stage.is_taken(node)
            for stage in stages
            for slot, node in stage.pieces()
            if stage.origin(slot, node) is not None
        ):
            # Something a step wrote, that no step was written with.
            raise _WholeStatement
        return pipelines

    def _of_the_language(self, *origins: StepOrigin) -> bool:
        steps = [self.REGISTRY.steps.get(origin.keyword) for origin in origins]
        return all(step is not None and of_the_language(step) for step in steps)

    @staticmethod
    def _ctes_before(select: exp.Expr) -> list[str]:
        """The names of the CTEs defined before `select` in its statement."""
        parent = select.parent
        if isinstance(parent, exp.CTE) and isinstance(parent.parent, exp.With):
            ctes = list(parent.parent.expressions)
            return [cte.alias for cte in ctes[: ctes.index(parent)]]
        with_ = select.args.get("with_")
        return [cte.alias for cte in with_.expressions] if with_ else []

    def _origin_transforms(
        self, origin: StepOrigin, stages: list[Stage], merged: bool = False
    ) -> list[dict[str, t.Any]]:
        """The step `origin` of a pipeline's record, as transforms.

        By its own `to_json` hook where the clauses it filled are its alone
        and still say they are its own; otherwise as its text, in a `raw`
        transform, which reads back as the step it was.
        """
        step = self.REGISTRY.steps.get(origin.keyword)
        places = [
            (stage, slot, node)
            for stage in stages
            for slot, node in stage.written_by(origin)
        ]
        free = [place for place in places if not place[0].is_taken(place[2])]
        if places and not free:
            return []  # written with another step, by its hook
        if not places and id(origin) in self._absorbed:
            if id(self._absorbed[id(origin)]) in self._by_hook:
                return []  # a pass made it part of a step a hook wrote
            raise _WholeStatement
        if len(free) != len(places):
            # Written in part already.
            raise _WholeStatement
        found: list[dict[str, t.Any]] | None = None
        if merged:
            found = []  # the clause, by the step that owns it (below)
        elif step is not None and step.shape is not None and origin.args is not None:
            # A step with a shape: a transform of its own, operands as text.
            operands = step.shape.texts(origin.args, self._text_generator)
            for stage, _, node in places:
                stage.take_node(node)
            return [{"type": step.json, **operands}]
        elif (
            step is not None
            and step.to_json is not None
            and origin.whole
            and places
            and len(places) == origin.marked
        ):
            stage, slot, node = next(
                (place for place in places if place[1] in step.slots), places[0]
            )
            if stage.is_step(step, slot, node):
                stage.take_node(node)
                hook = self.REGISTRY.hook(step).of("`to_json` hook")
                written = hook.call(step.to_json, stage, node, self)
                if written is None:
                    stage.release(node)
                else:
                    self._by_hook.add(id(node))
                    found = [written] if isinstance(written, dict) else list(written)
                    if not of_the_language(step):
                        self._plugin_steps.append(step.keyword)
        if found is None:
            for stage, _, node in places:
                stage.take_node(node)
            return [{"type": "raw", "asql": origin.text}]
        for stage, slot, node in places:
            if not stage.is_taken(node):
                # What its hook left to the step that owns the clause.
                more = self._step_transforms(stage, slot, node)
                if more is None:
                    raise _WholeStatement
                found += more
        return found

    @staticmethod
    def _add_pipeline(
        pipelines: list[dict[str, t.Any]],
        selects: list[exp.Expr | None],
        pipeline: dict[str, t.Any],
        select: exp.Expr,
    ) -> None:
        """Add `pipeline`; `selects` holds the query each pipeline ends with."""
        pipelines.append(pipeline)
        selects.append(select)

    @staticmethod
    def _names_the_rows(cte: exp.CTE, previous: dict[str, t.Any]) -> bool:
        """`cte` is what `stash as s` names when the rows were sorted by a
        key they do not have (`staging.HIDES_HELPERS_OF`): the rows of the
        stage `previous` is the pipeline of."""
        return (
            isinstance(cte.this, exp.Select)
            and previous.get("_cte") is not None
            and cte.this.meta.get(HIDES_HELPERS_OF) == previous.get("_cte")
        )

    @staticmethod
    def _mark_continuations(
        pipelines: list[dict[str, t.Any]],
        selects: list[exp.Expr | None],
        renamed: dict[str, str],
    ) -> None:
        """Say which pipelines are the steps after the one before them.

        A pipeline that reads the stage just before it is printed as more
        steps of that pipeline (`json_to_asql`), which reads its rows in the
        order they were sorted in. One that reads them as a table, in no
        order (`stash as s`, then `from s ...`), is marked `"continues":
        false`: printed as the steps after `stash as s`, it would be sorted.
        """
        for index in range(1, min(len(pipelines), len(selects))):
            select = selects[index]
            pipeline = pipelines[index]
            from_ = pipeline.get("from")
            if not isinstance(select, exp.Select) or not isinstance(from_, dict):
                continue
            table = from_.get("table")
            if table in renamed:
                from_["table"] = table = renamed[table]
                if from_.get("alias") == table:
                    # `FROM __tmp1 AS s`: the stage read as the name the
                    # stash gave its rows, which `s` now is.
                    from_["alias"] = None
            previous = pipelines[index - 1]
            if not previous.get("name") or table != previous.get("name"):
                continue
            stage = selects[index - 1]
            sorted_stage = isinstance(stage, exp.Select) and (
                stage.args.get("order") is not None or stage_order(stage) is not None
            )
            order = stage_order(select)
            if sorted_stage and (order is None or renamed.get(order, order) != table):
                pipeline["continues"] = False

    def _raw_pipeline(
        self, expression: exp.Expr, with_emitted: bool = True
    ) -> dict[str, t.Any]:
        """A pipeline the visual form cannot model: its body is ASQL text.

        ``with_emitted`` is False when the statement's CTEs were not turned
        into pipelines of their own, so the text has to keep its WITH.
        """
        # A SELECT that reads a stage in its order says so in the text, which
        # is read on its own: as the compiler writes it (`... ORDER BY
        # __tmp1.x`, with any column the key needs).
        body = self._written_out.get(id(expression), expression)
        with_ = None
        if (
            with_emitted
            and isinstance(expression, (exp.Select, exp.SetOperation))
            and expression.args.get("with_")
        ):
            # The CTEs were already emitted as their own pipelines.
            with_ = expression.args["with_"]
            body = body.copy()
            body.set("with_", None)
        if (
            with_emitted
            and body is not expression
            and (_reads_a_column_added(body) or _adds_a_column(body))
        ):
            # A column added to a stage, or read from one, that another
            # pipeline of the JSON stands for without it.
            raise _WholeStatement
        text = self.text(body)
        pipeline = _text_pipeline(text)
        # The text is printed without comments. All of the body's are listed,
        # including those a transform had taken before the pipeline went raw.
        if comments := self._take_comments(expression, again=True, skip=with_):
            pipeline["comments"] = comments
        return pipeline

    def _build_set_operation_pipelines(
        self,
        expression: exp.Expr,
        pipelines: list[dict[str, t.Any]],
        known_ctes: frozenset[str] = frozenset(),
    ) -> None:
        """Recursively build pipelines for set operations.

        Only a flat chain is modeled (`a union b union all c`). Anything on
        the operation itself (ORDER BY, LIMIT, BY NAME), a nested operation
        on the right, or a branch with CTEs of its own is emitted as text.
        """
        if isinstance(expression, exp.SetOperation):
            modeled = {"this", "expression", "distinct", "with_"}
            extra = [
                key
                for key, value in expression.args.items()
                if key not in modeled and value not in (None, False, [])
            ]
            branches = (expression.this, expression.expression)
            if (
                extra
                or isinstance(expression.expression, exp.SetOperation)
                or any(
                    isinstance(branch, exp.Select) and branch.args.get("with_")
                    for branch in branches
                )
            ):
                pipelines.append(self._raw_pipeline(expression))
                return
            op_type = self._SET_OP_MAP.get(type(expression), "union")
            is_all = expression.args.get("distinct") is False
            # Process left side
            left = expression.this
            if isinstance(left, exp.SetOperation):
                self._build_set_operation_pipelines(left, pipelines, known_ctes)
                # The chain so far continues with this operation.
                if "set_operation" in pipelines[-1] or pipelines[-1].get("raw"):
                    pipelines[-1] = self._raw_pipeline(expression)
                    return
                pipelines[-1]["set_operation"] = {"type": op_type, "all": is_all}
            else:
                pipeline = (
                    self._build_single_pipeline(left, None, known_ctes)
                    if isinstance(left, exp.Select)
                    else self._raw_pipeline(left)
                )
                pipeline["name"] = None

                # Add set operation info
                op_type = self._SET_OP_MAP.get(type(expression), "union")
                is_all = expression.args.get("distinct") is False
                pipeline["set_operation"] = {"type": op_type, "all": is_all}

                pipelines.append(pipeline)

            # Process right side
            right = expression.expression
            if isinstance(right, exp.SetOperation):
                self._build_set_operation_pipelines(right, pipelines, known_ctes)
            else:
                pipeline = (
                    self._build_single_pipeline(right, None, known_ctes)
                    if isinstance(right, exp.Select)
                    else self._raw_pipeline(right)
                )
                pipeline["name"] = None
                pipelines.append(pipeline)

    def _build_single_pipeline(
        self,
        expression: exp.Select,
        cte_name: str | None = None,
        known_ctes: frozenset[str] = frozenset(),
    ) -> dict[str, t.Any]:
        """Build JSON representation of a single SELECT query.

        ``cte_name`` is the CTE this SELECT is the body of, if any; a parser
        generated name (`__tmpN`) marks a stage the pipeline closed itself.
        ``known_ctes`` are the CTEs defined before it in the statement.
        """
        if reads_a_subquery_in_order(expression):
            # The rows of a subquery (a plugin's step), read in its order:
            # the text, with the ORDER BY the compiler writes.
            return self._raw_pipeline(expression)
        if any(
            value and key not in _SUPPORTED_SELECT_ARGS
            for key, value in expression.args.items()
        ):
            return self._raw_pipeline(expression)
        from_clause = expression.args.get("from_")
        if from_clause is None:
            # SELECT without FROM (`SELECT 1 AS a`): nothing to pipeline from.
            return self._raw_pipeline(expression)

        record = expression.meta.get(PIPELINE_META)
        if self._record is not None and isinstance(record, Pipeline):
            # A branch of a set operation that is a pipeline of its own.
            (only,) = self._recorded_pipeline([expression], [], record, None)
            return only
        stage = PipelineStage(
            expression, self.REGISTRY, name=cte_name, known=known_ctes
        )
        units = self._slot_units(stage, stage.pieces())
        result = self._pipeline_json(stage, units, [stage])
        return result if result is not None else self._raw_pipeline(expression)

    def _slot_units(
        self, stage: Stage, pieces: list[tuple[str, exp.Expr]]
    ) -> list[tuple[Stage, t.Callable[[], list[dict[str, t.Any]] | None]]]:
        """Each of `pieces` as the step that owns it, or says it is its own."""

        def of_piece(
            slot: str, node: exp.Expr
        ) -> t.Callable[[], list[dict[str, t.Any]] | None]:
            return lambda: (
                [] if stage.is_taken(node) else self._step_transforms(stage, slot, node)
            )

        return [
            (stage, of_piece(slot, node))
            for slot, node in pieces
            if slot not in SOURCE_SLOTS
        ]

    def _pipeline_json(
        self,
        stage: Stage,
        units: list[tuple[Stage, t.Callable[[], list[dict[str, t.Any]] | None]]],
        stages: list[Stage],
    ) -> t.Any:
        """A pipeline: its source, read from `stage`, and the transforms
        `units` give, each from the stage it writes. None when one of them
        has no transform for what is there."""
        expression = stage.select
        from_clause = expression.args["from_"]
        # Column references in the query: the columns of a table no schema has.
        self._inferred = self._extract_columns_from_query(expression)

        # Comments on the SELECT itself head the pipeline; each step takes
        # its own below, and what is left over joins these at the end. A
        # join on the source is inside the FROM clause, so its comments are
        # taken first.
        pipeline_comments = self._take_comments(expression, own=True)
        pieces = stage.pieces()
        join_comments = {
            id(node): self._take_comments(node)
            for each in stages
            for slot, node in each.pieces()
            if slot == "joins"
        }

        # A step found on the source (a pivot over a subquery) says what
        # the source is, so those are read before it is written.
        on_source: list[dict[str, t.Any]] = []
        for slot, node in pieces:
            # (what a step of the record wrote is written where the step is)
            if slot in SOURCE_SLOTS and not (
                stage.recorded and stage.origin(slot, node) is not None
            ):
                on_source += self._step_transforms(stage, slot, node) or []
        source = stage.source_left()
        has_joins = any(slot == "joins" for slot, _ in pieces)
        result: dict[str, t.Any] = {"name": None, "from": None, "transforms": []}
        current_columns: list[dict[str, t.Any]] = []
        if source is not None and self.is_plain_table(source):
            table_name = self.table_name(source)
            table_alias = self.table_alias(source)
            # Qualified only with joins, where a name alone may be ambiguous.
            current_columns = self.columns_of(table_name, table_alias, has_joins)
            result["from"] = {
                "table": table_name,
                "alias": table_alias if table_alias != table_name else None,
                "output_columns": current_columns.copy(),
            }
        else:
            # Subquery, table function, a sample no step spells, ...: the
            # source stays text.
            result["from"] = {
                "table": "",
                "raw": self.text(source) if source is not None else "",
                "alias": None,
                "output_columns": [],
            }
        if from_comments := self._take_comments(from_clause):
            result["from"]["comments"] = from_comments

        transforms: list[dict[str, t.Any]] = result["transforms"]
        for transform in on_source:
            transform["output_columns"] = current_columns.copy()
            transforms.append(transform)

        for _, unit in units:
            for each in stages:
                each.touched = []
            found = unit()
            if found is None:
                return None
            for transform in found:
                if "_columns" in transform:
                    current_columns = transform.pop("_columns")
                current_columns = current_columns + transform.pop("_more_columns", [])
                transform["output_columns"] = current_columns.copy()
                transforms.append(transform)
            # One step in the text, however many nodes it was read from.
            touched = [node for each in stages for node in each.touched]
            comments = [
                comment
                for node in touched
                for comment in join_comments.get(id(node), ())
            ] or self._take_comments(*touched)
            if found and comments:
                found[0]["comments"] = comments

        for index, transform in enumerate(transforms):
            # id first keeps the JSON readable
            transforms[index] = {"id": f"t{index}", **transform}

        # Comments on nodes no transform printed (a clause folded into
        # `sample`, the select list of a bare `group by`) stay with the pipeline.
        for each in stages:
            pipeline_comments += self._take_comments(each.select)
        if pipeline_comments:
            result["comments"] = pipeline_comments

        return result

    def _step_transforms(
        self, stage: Stage, slot: str, node: exp.Expr
    ) -> list[dict[str, t.Any]] | None:
        """The step that `node`, in `slot` of `stage`, is, as transforms.

        The registry says which step (`asql.core.steps`), and the step's
        `to_json` hook how it is written. A step without one is carried as
        the ASQL its `print` hook writes, in a `raw` transform. None: the
        pipeline form has nothing for what is there.
        """
        stage.take_node(node)
        for step in stage.steps_for(slot, node):
            written: t.Any
            if step.to_json is not None:
                hook = self.REGISTRY.hook(step).of("`to_json` hook")
                written = hook.call(step.to_json, stage, node, self)
            elif step.print is not None:
                printed = self._text_generator.step_print(step, stage, node)
                written = None
                if printed is not None:
                    text = "\n".join(printed_lines(step, printed, node))
                    written = {"type": "raw", "asql": text}
            else:
                continue
            if written is not None:
                self._by_hook.add(id(node))
                if not of_the_language(step):
                    self._plugin_steps.append(step.keyword)
                return [written] if isinstance(written, dict) else list(written)
        if slot in SOURCE_SLOTS:
            stage.release(node)  # stays on the source, as text
            return []
        return None

    # ------------------------------------------------------------------
    # FROM / JOIN
    # ------------------------------------------------------------------

    @staticmethod
    def is_plain_table(table_expr: exp.Expr) -> bool:
        """A table reference `from.table` + `alias` can carry."""
        if not isinstance(table_expr, exp.Table):
            return False
        parts = [
            table_expr.this,
            table_expr.args.get("db"),
            table_expr.args.get("catalog"),
        ]
        if not all(
            part is None
            or (isinstance(part, exp.Identifier) and _name_part(part) is not None)
            for part in parts
        ) or not isinstance(table_expr.this, exp.Identifier):
            return False
        extras = {
            key
            for key, value in table_expr.args.items()
            if value and key not in ("this", "db", "catalog", "alias")
        }
        if extras:
            return False
        alias = table_expr.args.get("alias")
        return not (alias and alias.args.get("columns"))

    def table_name(self, table_expr: exp.Expr) -> str:
        """Fully qualified table name (`catalog.schema.table`) for a name slot."""
        if isinstance(table_expr, exp.Table):
            parts = [
                part
                for part in (
                    table_expr.args.get("catalog"),
                    table_expr.args.get("db"),
                    table_expr.this,
                )
                if part is not None
            ]
            names = [
                (isinstance(part, exp.Identifier) and _name_part(part)) or part.name
                for part in parts
            ]
            if any("`" in name for name in names):
                # One part is written quoted, and json_to_asql pastes a name
                # with a backtick in it as it is: the others are quoted here
                # too where they need it (`my db`.`b`, not my db.`b`).
                names = [
                    name if "`" in name else quote_identifier(name) for name in names
                ]
            return ".".join(names)
        if hasattr(table_expr, "name"):
            return str(table_expr.name)
        return str(table_expr)

    def table_alias(self, table_expr: exp.Expr) -> str | None:
        """Extract alias from table expression."""
        if isinstance(table_expr, exp.Table) and table_expr.alias:
            return self.alias_name(table_expr)
        return None

    def columns_of(
        self, table_name: str, table_alias: str | None, qualify: bool = True
    ) -> list[dict[str, t.Any]]:
        """A table's columns: the schema's, or without one those the query
        reads from it (by name or alias)."""
        known = self._get_table_columns(table_name, qualify=qualify)
        if known:
            return known
        cols = list(self._inferred.get(table_name, []))
        if table_alias and table_alias != table_name:
            cols = cols + self._inferred.get(table_alias, [])
        seen: set[str] = set()
        unique_cols = []
        for col in cols:
            if col["name"] not in seen:
                seen.add(col["name"])
                unique_cols.append(col)
        return unique_cols

    def _take_comments(
        self,
        *nodes: exp.Expr | None,
        again: bool = False,
        skip: exp.Expr | None = None,
        own: bool = False,
    ) -> list[str]:
        """The comments in these subtrees that no transform carries yet.

        Every comment of a statement ends up on exactly one transform, source
        or pipeline: the clause it sits in takes it, and the pipeline takes
        what is left. `own` looks at the nodes themselves only, `again` also
        returns comments already taken, `skip` leaves a subtree out.
        """
        comments: list[str] = []
        for root in nodes:
            if root is None:
                continue
            walk = [root] if own else root.walk(prune=lambda node: node is skip)
            for node in walk:
                if node is skip or not node.comments:
                    continue
                if id(node) in self._commented and not again:
                    continue
                self._commented.add(id(node))
                comments.extend(c.strip() for c in node.comments if c and c.strip())
        return comments

    def _get_table_columns(
        self, table_name: str, qualify: bool = True
    ) -> list[dict[str, t.Any]]:
        """Get columns for a table from schema.

        Args:
            table_name: The table name to look up
            qualify: If True, include qualified name (table.column) for disambiguation
        """
        if not self._schema:
            return []

        try:
            table_expr = exp.to_table(table_name)
            cols = self._schema.column_names(table_expr)
            result = []
            for col in cols:
                col_type = self._schema.get_column_type(table_expr, exp.column(col))
                type_str = str(col_type)
                # Use qualified name (table.column) for clarity after JOINs
                qualified_name = f"{table_name}.{col}" if qualify else col
                result.append(
                    {
                        "name": qualified_name,
                        "type": type_str,
                        "source": table_name,
                    }
                )
            return result
        except (KeyError, AttributeError, TypeError, ValueError):
            # Schema lookup can fail for missing tables, invalid column refs, etc.
            return []

    def _extract_columns_from_query(
        self, expression: exp.Select
    ) -> dict[str, list[dict[str, t.Any]]]:
        """Extract all column references from a query, grouped by table.

        Uses SQLGlot's find_all() to locate all Column nodes in the AST.
        Provides fallback column info when no schema is available.
        """
        columns_by_table: dict[str, list[dict[str, t.Any]]] = {}
        seen: set[str] = set()

        # Get FROM table name for unqualified columns in single-table queries
        from_table_name: str | None = None
        if from_clause := expression.args.get("from_"):
            if table_expr := from_clause.this:
                from_table_name = self.table_name(table_expr)

        # Count tables to determine if single or multi-table query
        table_count = 1 if from_table_name else 0
        table_count += len(expression.args.get("joins") or [])

        # Use SQLGlot's find_all to get all Column nodes
        for col in expression.find_all(exp.Column):
            table = col.table
            name = col.name
            if not name or name == "*":
                continue

            # For single-table queries, unqualified columns belong to FROM table
            if not table and table_count == 1 and from_table_name:
                table = from_table_name

            # Build qualified key for deduplication
            qualified_key = f"{table}.{name}" if table else name
            if qualified_key in seen:
                continue
            seen.add(qualified_key)

            # Group by table (or "_unqualified_" if no table)
            source = table or "_unqualified_"
            if source not in columns_by_table:
                columns_by_table[source] = []
            columns_by_table[source].append(
                {
                    "name": name,  # Use just the column name, not qualified
                    "source": table,
                }
            )

        return columns_by_table

    # ------------------------------------------------------------------
    # Expressions
    # ------------------------------------------------------------------

    def expression(self, expr: exp.Expr | None) -> dict[str, t.Any]:
        """Convert SQLGlot expression to JSON representation."""
        if expr is None:
            return {"type": "null"}
        written = expr.meta.get(ALIAS_FUNC_META)
        if written:
            return {
                "type": "function",
                "name": written,
                "args": [self.expression(unit_function_arg(expr))],
            }
        origin = origin_of(expr)
        if origin and origin.kind == "call":
            node: dict[str, t.Any] = {
                "type": "function",
                "name": origin.name,
                "args": [self.expression(arg) for arg in origin.args],
            }
            if expr.meta.get(OVER_META):
                node["over"] = {"type": "column", "name": expr.meta[OVER_META]}
            return node
        if origin and origin.name not in _JSON_OPERATORS:
            # A word operator the JSON has no node type for (a plugin's):
            # carried as the ASQL text that was written.
            return self.raw(expr)
        if isinstance(expr, exp.Column):
            if not self.is_plain_column(expr):
                return self.raw(expr)
            result: dict[str, t.Any] = {
                "type": "column",
                "name": _name_part(expr.this) or expr.name,
            }
            if table := expr.args.get("table"):
                result["table"] = _name_part(table) or table.name
            if hasattr(expr, "type") and expr.type:
                result["data_type"] = str(expr.type)
            return result

        if isinstance(expr, exp.Literal):
            value = expr.this
            if expr.is_number:
                data_type = "number"
                try:
                    typed_value: t.Any = (
                        int(value) if "." not in str(value) else float(value)
                    )
                except (ValueError, TypeError):
                    typed_value = value
                if str(typed_value) != str(value):
                    # 1e5, 007, ...: keep the written form rather than a value
                    # whose spelling would change the SQL.
                    return self.raw(expr)
            else:
                data_type = "string"
                typed_value = value

            return {"type": "literal", "value": typed_value, "data_type": data_type}

        if isinstance(expr, exp.Boolean):
            return {"type": "literal", "value": expr.this, "data_type": "boolean"}

        if isinstance(expr, exp.Null):
            return {"type": "literal", "value": None, "data_type": "null"}

        if isinstance(expr, exp.Star) and not expr.args.get("except_"):
            return {"type": "star"}

        if isinstance(expr, exp.Paren):
            return {"type": "paren", "expression": self.expression(expr.this)}

        if isinstance(expr, exp.Neg):
            return {
                "type": "unary_op",
                "operator": "-",
                "operand": self.expression(expr.this),
            }

        # Comparison, logical and arithmetic operators
        op = self._BINARY_OP_MAP.get(type(expr))
        if op is not None and type(expr) in self._BINARY_OP_MAP:
            return {
                "type": "binary",
                "op": op,
                "left": self.expression(expr.this),
                "right": self.expression(expr.expression),
            }

        if isinstance(expr, exp.Not):
            inner = expr.this
            if isinstance(inner, exp.In) and self._in_values(inner) is not None:
                return {
                    "type": "not_in",
                    "operand": self.expression(inner.this),
                    "values": self._in_values(inner),
                }
            if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
                return self._null_check(inner, negate=not inner.args.get("negate"))
            return {
                "type": "unary_op",
                "operator": "not",
                "operand": self.expression(inner),
            }

        # IS NULL / IS NOT NULL
        if isinstance(expr, exp.Is):
            if isinstance(expr.expression, exp.Null):
                return self._null_check(expr, negate=bool(expr.args.get("negate")))
            return self.raw(expr)

        # IN operator
        if isinstance(expr, exp.In):
            values = self._in_values(expr)
            if values is None:
                return self.raw(expr)
            return {
                "type": "in",
                "operand": self.expression(expr.this),
                "values": values,
            }

        # LIKE family: `contains`, `starts with`, ... keep their own node types
        if isinstance(expr, (exp.Like, exp.ILike)):
            return self._like_json(expr)

        if isinstance(expr, exp.RegexpLike):
            return {
                "type": "matches",
                "operand": self.expression(expr.this),
                "pattern": self.expression(expr.expression),
            }

        # BETWEEN operator
        if isinstance(expr, exp.Between) and not expr.args.get("symmetric"):
            return {
                "type": "between",
                "operand": self.expression(expr.this),
                "low": self.expression(expr.args.get("low")),
                "high": self.expression(expr.args.get("high")),
            }

        # Function calls
        if isinstance(expr, exp.Func):
            function_json = self._function_json(expr)
            if function_json is not None:
                return function_json

        # Fallback: ASQL text, reproduced verbatim by json_to_asql
        return self.raw(expr)

    def _null_check(self, expr: exp.Is, negate: bool) -> dict[str, t.Any]:
        return {
            "type": "null_check",
            "operator": "is not null" if negate else "is null",
            "operand": self.expression(expr.this),
        }

    def _in_values(self, expr: exp.In) -> list[dict[str, t.Any]] | None:
        """Values of a plain `x in (a, b)`; None for subqueries and the like."""
        extras = {
            key
            for key, value in expr.args.items()
            if value and key not in ("this", "expressions")
        }
        if extras or not expr.expressions:
            return None
        return [self.expression(e) for e in expr.expressions]

    def _like_json(self, expr: exp.Like | exp.ILike) -> dict[str, t.Any]:
        origin = origin_of(expr, "infix")
        spec = _STRING_OP_WRAPS.get(origin.name if origin else "")
        if spec and not expr.args.get("negate"):
            node_type, wrap_left, wrap_right = spec
            value = self._unwrap_pattern(expr.expression, wrap_left, wrap_right)
            if value is not None:
                return {
                    "type": node_type,
                    "operand": self.expression(expr.this),
                    "value": self.expression(value),
                }
        result: dict[str, t.Any] = {
            "type": "ilike" if isinstance(expr, exp.ILike) else "like",
            "operand": self.expression(expr.this),
            "pattern": self.expression(expr.expression),
        }
        if expr.args.get("negate"):
            result["negate"] = True
        return result

    @staticmethod
    def _unwrap_pattern(
        pattern: exp.Expr, wrap_left: str, wrap_right: str
    ) -> exp.Expr | None:
        """Recover the written value from the LIKE pattern the parser built."""
        if isinstance(pattern, exp.Literal) and pattern.is_string:
            text = pattern.this
            end = len(text) - len(wrap_right)
            if (
                text.startswith(wrap_left)
                and text.endswith(wrap_right)
                and end >= len(wrap_left)
            ):
                return exp.Literal.string(text[len(wrap_left) : end])
            return None
        if isinstance(pattern, exp.Concat):
            parts = list(pattern.expressions)
            if wrap_left:
                if not parts or parts[0] != exp.Literal.string(wrap_left):
                    return None
                parts = parts[1:]
            if wrap_right:
                if not parts or parts[-1] != exp.Literal.string(wrap_right):
                    return None
                parts = parts[:-1]
            if len(parts) == 1:
                return parts[0]
        return None

    def _function_json(self, expr: exp.Func) -> dict[str, t.Any] | None:
        """Structured call for functions that spell as NAME(arg, ...), else None.

        The candidate spelling is checked against the ASQL text of the node so
        that functions with their own syntax (CAST ... AS, EXTRACT ... FROM,
        DATE_TRUNC unit order, windows) fall through to a raw node instead of
        being re-read with different arguments.
        """
        if isinstance(expr, exp.Count):
            this = expr.this
            if this is None or isinstance(this, exp.Star):
                if not expr.expressions and not expr.args.get("big_int"):
                    return {
                        "type": "function",
                        "name": "count",
                        "args": [{"type": "star"}],
                    }
                return None
            if (
                isinstance(this, exp.Distinct)
                and len(this.expressions) == 1
                and not this.args.get("on")
                and not expr.expressions
            ):
                return {
                    "type": "function",
                    "name": "count",
                    "args": [self.expression(this.expressions[0])],
                    "distinct": True,
                }

        args: list[exp.Expr] = []
        for value in expr.args.values():
            if value is None or value is False or value == []:
                continue
            if isinstance(value, list):
                if not all(isinstance(item, exp.Expr) for item in value):
                    return None
                args.extend(value)
            elif isinstance(value, exp.Expr):
                args.append(value)
            else:
                return None

        name = expr.name if isinstance(expr, exp.Anonymous) else expr.sql_name()
        if not name:
            return None
        candidate = f"{name}({', '.join(self.text(arg) for arg in args)})"
        if candidate != self.text(expr):
            return None
        return {
            "type": "function",
            "name": name,
            "args": [self.expression(arg) for arg in args],
        }

    @staticmethod
    def alias_fits(alias: exp.Alias) -> bool:
        """Can a name slot hold this alias? Not an unquoted keyword
        (`a as case`): json_to_asql would quote it."""
        identifier = alias.args.get("alias")
        return not (
            isinstance(identifier, exp.Identifier) and _name_part(identifier) is None
        )

    def aliased_column(self, alias: exp.Alias) -> dict[str, t.Any]:
        """Column entry for `expr as name`; an alias that does not fit a name
        slot stays in the expression text."""
        if not self.alias_fits(alias):
            text = self.text(alias)
            return {"name": text, "expression": text}
        return {"name": self.alias_name(alias), "expression": self.text(alias.this)}
