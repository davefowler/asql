"""
VisualASQLGenerator: a query as the Visual ASQL JSON.

The JSON is the query's pipelines (`asql.core.pipeline`), written down: an
array of them, each a source and its steps in the order written.

    [
        {"name": "cte_name", "from": {...}, "transforms": [...], "set_operation": {...}},
        {"name": null, "from": {...}, "transforms": [...]}
    ]

A step is a transform, `{"type": <the step>, ...its operands}`: the record
the step's `parse` half returned, each expression in it as the ASQL text the
ASQL generator prints. `asql.json_schema.json_to_asql` reads a transform
back with the same `print` that writes the step as ASQL, so a step has no
code of its own for the JSON, and the round trip keeps the query.

A tree that has no pipelines (SQL read from another dialect, a tree that
was changed after it was parsed) is first written as ASQL and read again:
the JSON is that of the ASQL it prints as.

What the form does not model is ASQL text, which `json_to_asql` pastes as
it is:

- `{"type": "raw", "asql": "..."}`: a step that does not say how it prints
  (a plugin's), or the call of a step `def`.
- `{"from": {"table": "", "raw": "..."}}`: a source that is not a table.
- `{"raw": "...", ...}` on a pipeline: the whole statement (a WITH clause,
  a set operation with parentheses, a query SQL has no ASQL spelling for).
"""

from __future__ import annotations

import contextlib
import json
import typing as t

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.generator import Generator

from asql.core import Registry
from asql.core.checked import Signal, is_hook_failure
from asql.core.macros import nested_too_deeply
from asql.core.pipeline import PIPELINE_META, Pipeline, Step, comments_in
from asql.core.provenance import DEFINITIONS_META, SETTINGS_META, written
from asql.core.shapes import record
from asql.core.steps import RAW_TRANSFORM
from asql.dialect import ASQL
from asql.dialect.generator import ASQLGenerator
from asql.dialect.staging import PipelineStage
from asql.errors import ASQLError
from asql.expressions import Definition
from asql.json_schema import _READER, WrongValue, _Fields, name_sql
from asql.stdlib import REGISTRY

_SET_OPERATIONS: dict[type[exp.Expr], str] = {
    exp.Union: "union",
    exp.Intersect: "intersect",
    exp.Except: "except",
}


def reading_dialect(writer: t.Any) -> t.Any:
    """A dialect to read written text with: the writer's ASQL, with the
    settings the query was read with where `asql.compile` gave them
    (`reads_with`), else the writer's own. A new instance: a `SET` or a
    warning of the reading stays out of the caller's. A writer made with
    no dialect of ASQL (a generator built by hand) is read with ASQL."""
    kind: t.Any = getattr(type(writer), "ASQL_DIALECT", type(writer))
    if not issubclass(kind, ASQL):
        kind = ASQL
    settings = getattr(writer, "reads_with", None) or getattr(writer, "settings", {})
    reader = kind()
    reader.settings.update(settings)
    return reader


class _SqlShaped(ASQLGenerator):
    """A statement in SQL's shape (SELECT, WITH, JOIN) with ASQL's
    expressions: the text for a query ASQL's steps have no spelling for.
    ASQL reads it."""

    select_sql = Generator.select_sql
    with_sql = Generator.with_sql
    from_sql = Generator.from_sql
    join_sql = Generator.join_sql
    query_modifiers = Generator.query_modifiers
    STAR_EXCEPT = "EXCLUDE"


class _WholeStatement(Signal):
    """The statement is carried as one piece of text."""


def _text_pipeline(text: str) -> dict[str, t.Any]:
    """A pipeline that is ASQL text."""
    return {
        "name": None,
        "from": {"table": "", "raw": text},
        "transforms": [],
        "raw": text,
    }


class VisualASQLGenerator(Generator):
    """Generator that outputs the JSON array of pipelines."""

    REGISTRY: t.ClassVar[Registry] = REGISTRY
    # Prints the ASQL text the JSON carries.
    ASQL_GENERATOR: t.ClassVar[type[ASQLGenerator]] = ASQLGenerator.for_registry(
        REGISTRY
    )

    @classmethod
    def for_registry(cls, registry: Registry) -> type[VisualASQLGenerator]:
        """A JSON generator for `registry`'s steps and spellings."""
        return type(
            cls.__name__,
            (cls,),
            {
                "REGISTRY": registry,
                "ASQL_GENERATOR": ASQLGenerator.for_registry(registry),
            },
        )

    def __init__(self, **kwargs: t.Any) -> None:
        super().__init__(**kwargs)
        # The ASQL the text is read back as: the writer's, in ASQL's own style.
        self._reader = reading_dialect(self.dialect)
        self._asql = self.ASQL_GENERATOR(dialect=self._reader)

    def generate(self, expression: exp.Expr, copy: bool = True) -> str:
        """The JSON for `expression`: always an array."""
        try:
            return json.dumps(self._statement(expression), indent=2)
        except RecursionError:
            # The tree is walked, and its text printed, on the Python stack.
            raise nested_too_deeply() from None

    def _statement(self, expression: exp.Expr) -> list[dict[str, t.Any]]:
        if isinstance(expression, exp.Semicolon):
            return []  # an empty statement (`;` with only comments)
        definitions = expression.meta.get(DEFINITIONS_META)
        settings = expression.meta.get(SETTINGS_META)
        self._asql._recorded = True
        try:
            try:
                if written(expression) is None:
                    raise _WholeStatement
                result = self._pipelines_of(expression)
            except _WholeStatement:
                # No pipelines of its own (SQL, a tree that was changed
                # after it was parsed): those of the ASQL it prints as.
                result = self._pipelines_of(self._as_read(expression))
        except _WholeStatement:
            result = [_text_pipeline(self._text_of(expression))]
        finally:
            self._asql._recorded = False
        for pipeline in result:
            # id first keeps the JSON readable
            pipeline["transforms"] = [
                {"id": f"t{index}", **transform}
                for index, transform in enumerate(pipeline["transforms"])
            ]
        if definitions:
            # `def` lines in scope, as ASQL text: the pipelines spell calls to
            # them (`safe_divide(a, b)`), so the text has to travel along.
            result[0]["definitions"] = list(definitions)
        if settings:
            # `SET` statements in effect, as written: they change how the
            # text is read (`week_start`) and compiled (`auto_spine`).
            # `after_definitions` places one among the `def` lines, whose
            # bodies are read under the settings before them.
            result[0]["settings"] = [
                {"asql": text, **({"after_definitions": after} if after else {})}
                for after, text in settings
            ]
        return result

    def _text_of(self, expression: exp.Expr) -> str:
        """`expression` as ASQL text that reads: as ASQL's steps, or, where
        they have no spelling for it, in SQL's shape."""
        self._asql._recorded = written(expression) is not None
        try:
            text = Generator.generate(self._asql, expression)
            if self._read(text) is not None:
                return text
        except (ASQLError, SqlglotError) as error:
            if is_hook_failure(error):
                raise  # a bug in a hook, not a query ASQL has no steps for
        finally:
            self._asql._recorded = True
        shaped = type("_Shaped", (_SqlShaped,), {"TRANSFORMS": self._asql.TRANSFORMS})
        return Generator.generate(shaped(dialect=self._reader), expression)

    def _read(self, text: str) -> exp.Expr | None:
        statements = [
            statement
            for statement in self._reader.parse(text)
            if statement is not None and not isinstance(statement, Definition)
        ]
        return statements[0] if len(statements) == 1 else None

    def _as_read(self, expression: exp.Expr) -> exp.Expr:
        """`expression` written as ASQL and read again: the tree the parser
        makes of that text, with the pipelines it read."""
        read = self._read(self._text_of(expression))
        if read is None or written(read) is None:
            raise _WholeStatement
        return read

    # ------------------------------------------------------------------
    # Pipelines
    # ------------------------------------------------------------------

    def _pipelines_of(self, expression: exp.Expr) -> list[dict[str, t.Any]]:
        """The pipelines of a statement: of its one pipeline, or of the
        branches of a flat chain of set operations."""
        record = expression.meta.get(PIPELINE_META)
        if isinstance(record, Pipeline) and record.source is not expression:
            return self._pipelines(record)
        branches: list[tuple[exp.Expr, dict[str, t.Any] | None]] = []
        node = expression
        while isinstance(node, exp.SetOperation):
            extra = [
                key
                for key, value in node.args.items()
                if key not in ("this", "expression", "distinct", *exp.QUERY_MODIFIERS)
                and value not in (None, False, [])
            ]
            record = node.meta.get(PIPELINE_META)
            if extra or (isinstance(record, Pipeline) and record.with_ is not None):
                raise _WholeStatement
            operation = {
                "type": _SET_OPERATIONS.get(type(node), "union"),
                "all": node.args.get("distinct") is False,
            }
            branches.insert(0, (node.expression, operation))
            node = node.this
        branches.insert(0, (node, None))
        pipelines: list[dict[str, t.Any]] = []
        for branch, joined in branches:
            record = branch.meta.get(PIPELINE_META)
            if not isinstance(record, Pipeline):
                raise _WholeStatement
            found = self._pipelines(record)
            if joined is not None and len(found) != 1:
                # A `stash as` after an operation names its result.
                raise _WholeStatement
            if joined is not None:
                pipelines[-1]["set_operation"] = joined
            pipelines += found
        return pipelines

    def _pipelines(self, record: Pipeline) -> list[dict[str, t.Any]]:
        """A pipeline, from its source and its steps in the order written:
        one pipeline of the JSON up to each `stash as`, named by it, after
        those of the pipeline a `stash as` ended before this one's `from`."""
        source = record.source
        if (
            record.with_ is not None
            or not isinstance(source, exp.Select)
            or source.args.get("from_") is None
            or (source.args.get("with_") and not record.from_first)
        ):
            raise _WholeStatement
        pipelines = self._pipelines(record.before) if record.before else []
        stage = PipelineStage(source, self.REGISTRY)
        # What the steps follow: the joins of the FROM, or the clauses of a
        # SQL query.
        steps = [
            step
            for slot, node in stage.pieces()
            if not stage.is_taken(node)
            for step in self._raised(stage, slot, node)
        ]
        left = stage.source_left()
        pipeline: dict[str, t.Any] = {
            "name": None,
            "from": self.commented(
                self._from(left), [left] if left is not None else []
            ),
            "transforms": [],
        }
        if own := [text for c in source.comments or () if (text := c.strip())]:
            pipeline["comments"] = own
        if pipelines and pipeline["from"].get("table") == pipelines[-1]["name"]:
            pipeline["continues"] = False  # it starts at a `from` of its own
        # Whether the pipeline being filled starts at a `from`, and so is
        # one even with no step.
        fresh = True
        calls: set[int] = set()
        for step in [*steps, *record.steps]:
            if step.call is not None:
                # A step `def` is one step, its call, as it was written.
                if id(step.call) not in calls:
                    calls.add(id(step.call))
                    pipeline["transforms"].append(
                        {"type": RAW_TRANSFORM, "asql": step.call.text}
                    )
            elif step.keyword == "STASH":
                pipeline["name"] = self.text(step.operands.name)
                # Its comments: a `stash as` is the pipeline's name here.
                if said := step.said():
                    pipeline["name_comments"] = said
                pipelines.append(pipeline)
                # The steps after it go on from the pipeline it named.
                pipeline = {
                    "name": None,
                    "from": {"table": pipeline["name"], "alias": None},
                    "transforms": [],
                }
                fresh = False
            else:
                pipeline["transforms"].append(self.transform(step))
        if pipeline["transforms"] or fresh:
            pipelines.append(pipeline)
        return pipelines

    def _raised(self, stage: PipelineStage, slot: str, node: exp.Expr) -> list[Step]:
        stage.take_node(node)
        steps = stage.raised(slot, node)
        if steps is None:
            raise _WholeStatement
        return steps

    def _from(self, source: exp.Expr | None) -> dict[str, t.Any]:
        """A table by its name and alias; any other source as text."""
        if isinstance(source, exp.Table) and not any(
            value
            for key, value in source.args.items()
            if key not in ("this", "db", "catalog", "alias")
        ):
            alias = source.args.get("alias")
            named = source.copy()
            named.set("alias", None)
            table = self.text(named)
            columns = alias.args.get("columns") if alias is not None else None
            if name_sql(table) == table and not columns:
                return {
                    "table": table,
                    "alias": self.text(alias.this) if alias is not None else None,
                }
        return {"table": "", "raw": self.text(source) if source is not None else ""}

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    def text(self, node: exp.Expr) -> str:
        """ASQL text for a node, as `json_to_asql` pastes it. Its comments
        are a field of their own, beside the text."""
        return self._asql.commented((), lambda: [self._asql.sql(node).strip()])[0]

    def transform(self, step: Step) -> dict[str, t.Any]:
        """A step as a transform: its operands, or its text when its
        registration does not say how it prints."""
        definition = step.definition
        if definition.json is None:
            found = {"type": RAW_TRANSFORM, "asql": step.text}
        else:
            if wanted := definition.wrong(step.operands):
                raise (
                    self.REGISTRY.hook(definition)
                    .of("operands")
                    .wrong(step.operands, wanted)
                )
            found = {"type": definition.json, **self.fields(step.operands)}
        return self.commented(found, (), step.said())

    @staticmethod
    def commented(
        holder: dict[str, t.Any], nodes: t.Iterable[exp.Expr], own: t.Iterable[str] = ()
    ) -> t.Any:
        """`holder` with the comments written on `nodes`."""
        if comments := comments_in(nodes, own):
            holder["comments"] = comments
        return holder

    def fields(self, operands: t.Any) -> dict[str, t.Any]:
        """A record of operands as the fields of a transform."""
        if operands is None:
            return {}  # a step that is its keyword
        named = record(operands)
        if named is None:
            raise TypeError(
                f"the operands of a step are a record (a dataclass, or "
                f"`asql.core.shapes.Operands`), not {type(operands).__name__}"
            )
        return {
            name: self.value(value)
            for name, value in named.items()
            if value is not None and value is not False
        }

    def value(self, value: t.Any) -> t.Any:
        if isinstance(value, exp.Expr):
            return self.expression(value)
        if isinstance(value, (list, tuple)):
            return [self.value(each) for each in value]
        if isinstance(value, (str, int, float, bool)):
            return value
        return self.fields(value)

    def expression(self, node: exp.Expr) -> t.Any:
        """An expression: its ASQL text. `x as name` and a sort key are an
        object, for an editor, where that reads back as the same text."""
        text = self.text(node)
        found: dict[str, t.Any] | None = None
        if isinstance(node, exp.Alias) and isinstance(
            node.args.get("alias"), exp.Identifier
        ):
            found = {
                "expression": self.text(node.this),
                "name": self.text(node.args["alias"]),
            }
        elif isinstance(node, exp.Ordered):
            found = {
                "expression": self.text(node.this),
                "direction": "desc" if node.args.get("desc") else "asc",
            }
            nulls = node.args.get("nulls_first")
            if nulls is not None and bool(nulls) is bool(node.args.get("desc")):
                found["nulls"] = "first" if nulls else "last"
        with contextlib.suppress(WrongValue):
            if found is not None and _READER.sql(_Fields(found)) == text:
                return found
        return text
