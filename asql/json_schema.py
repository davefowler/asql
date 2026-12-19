"""
The Visual ASQL JSON, read back as ASQL text.

For JSON output, use the visual_asql dialect:
    sqlglot.transpile(sql, read="asql", write="visual_asql")

JSON format: always an array of pipelines:
    [
        {"name": "cte_name", "from": {...}, "transforms": [...], "set_operation": {...}},
        {"name": null, "from": {...}, "transforms": [...]}
    ]

    - name: null for output/unnamed queries, string for a `stash as`
    - from: {"table": name, "alias": name}, or {"raw": text} for a source
      that is not a table
    - set_operation: {"type": "union"|"intersect"|"except", "all": bool}
    - raw: ASQL text for a whole pipeline the form does not model
    - definitions / settings (first pipeline of a statement): the `def` lines
      and `SET` statements the statement is read under, as ASQL text
    - comments (pipeline, from, transform): printed above the pipeline, or at
      the end of the step's line

A transform is a step: `{"type": <the step>, ...its operands}`. The fields
are the step's operands as its registration declares them
(`asql.core.hooks.StepDef`), and a transform is read back by the same
`print` that writes the step from the operands the parser read. Each
expression is ASQL text, as the ASQL generator prints it, and is pasted as
it is. Two kinds of operand have a structure, for an editor:

    {"expression": text, "name": alias}                    amount * 2 as double
    {"expression": text, "direction": "asc" | "desc",      -created_at
     "nulls": "first" | "last"}

A *name* (from.table, an alias, a column of a step that takes column names)
is quoted here when it is not a plain identifier; one already quoted with
backticks is kept as written.
"""

import json
import re
from typing import TYPE_CHECKING, Any

from sqlglot.errors import SqlglotError
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from asql.core.checked import Signal
from asql.core.macros import nested_too_deeply
from asql.core.steps import RAW_TRANSFORM
from asql.dialect.generator import (
    comment_lines,
    ordered_text,
    printed,
    set_off,
    with_comments,
)
from asql.dialect.tokenizer import ASQLTokenizer
from asql.errors import ASQLCompilationError, ASQLError
from asql.stdlib.diagnostics import visual as dx

if TYPE_CHECKING:
    from asql.core import Registry

_PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Words the ASQL tokenizer reads as keywords (`order`, `select`, `limit`); a
# column or table with such a name must be quoted. Type names (`date`, `int`)
# and plain words the tokenizer marks VAR stay unquoted, as users write them.
_RESERVED = frozenset(
    word.split()[0]  # `ORDER BY` is one token, but bare `order` is still unsafe
    for word, token in ASQLTokenizer.KEYWORDS.items()
    if _PLAIN_IDENTIFIER.fullmatch(word.split()[0])
    and token is not TokenType.VAR
    and token not in Parser.TYPE_TOKENS
)
_NUMBER = re.compile(r"-?\d+(\.\d+)?")

# A string in a name slot that contains one of these can only be expression
# text (hand-written JSON such as {"dimensions": ["month(created_at)"]}) and is
# pasted as written. Dashes, dots and spaces are left for names.
_EXPRESSION_CHARS = frozenset("()[]{}+*/<>=!'\"`,:;?|&%#@~^$")


class WrongValue(Signal):
    """A value of the visual JSON of a kind that is not read where it is.

    The one exception a reader raises for the JSON being at fault: it is
    reported as `ERR-JSON-WRONG-VALUE`, with the place of `found`. Anything
    else a reader raises is its own defect and is left as it is.
    """

    def __init__(
        self,
        found: Any,
        expected: str,
        at: str | None = None,
        problem: str | None = None,
    ) -> None:
        super().__init__(problem or f"{kind_of(found)} where {expected} is read")
        self.found = found
        # The path of the field, where the reader gives it (`r.place`).
        self.at = at


def kind_of(value: Any) -> str:
    """What a JSON value is, in words."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text" if value.strip() else "empty text"
    if isinstance(value, list):
        return "a list" if value else "an empty list"
    if isinstance(value, dict):
        return "an object" if value else "an empty object"
    return type(value).__name__


def is_nothing(value: Any) -> bool:
    """Whether a field holds nothing: it is absent (null) or empty text.
    (`0` and `false` are values.)"""
    return value is None or (isinstance(value, str) and not value.strip())


def flag_of(value: Any, expected: str = "true or false") -> bool:
    """A value read as a switch; one that is absent (null) is off."""
    if value is None or isinstance(value, bool):
        return bool(value)
    raise WrongValue(value, expected)


class _Node(dict[str, Any]):
    """An object of the JSON being read, which knows where it is and notes
    each value read from it: the place of a wrong one is in the error."""

    def __init__(self, value: dict[str, Any], path: str, trail: "_Trail") -> None:
        super().__init__(
            (key, _tracked(child, f"{path}.{key}" if path else str(key), trail))
            for key, child in value.items()
        )
        self.path = path
        self.trail = trail

    def _read(self, key: Any, value: Any) -> Any:
        self.trail.append((f"{self.path}.{key}" if self.path else str(key), value))
        return value

    def get(self, key: Any, default: Any = None) -> Any:
        return self._read(key, super().get(key, default))

    def __getitem__(self, key: Any) -> Any:
        return self._read(key, super().__getitem__(key))


class _Text(str):
    """Text of the JSON being read, which knows where it is. It is not a
    list of its letters: read where several items are, it is refused."""

    path: str

    def __iter__(self) -> Any:
        raise WrongValue(self, "a list")


class _Whole(int):
    """A whole number of the JSON being read, which knows where it is.
    `0` is a value like any other: it is there."""

    path: str

    def __bool__(self) -> bool:
        return True


class _Real(float):
    """A number of the JSON being read (see `_Whole`)."""

    path: str

    def __bool__(self) -> bool:
        return True


class _Items(list[Any]):
    """A list of the JSON being read (see `_Node`)."""

    def __init__(self, value: list[Any], path: str, trail: "_Trail") -> None:
        super().__init__(
            _tracked(child, f"{path}[{index}]", trail)
            for index, child in enumerate(value)
        )
        self.path = path
        self.trail = trail

    def __iter__(self) -> Any:
        for index, value in enumerate(list.__iter__(self)):
            self.trail.append((f"{self.path}[{index}]", value))
            yield value


_Trail = list[tuple[str, Any]]


def _tracked(value: Any, path: str, trail: _Trail) -> Any:
    """`value` as one that knows its place. Text and numbers are copies of
    their own kind that carry it; `null`, `true` and `false` cannot."""
    if isinstance(value, dict):
        return _Node(value, path, trail)
    if isinstance(value, list):
        return _Items(value, path, trail)
    placed: Any
    if isinstance(value, str):
        placed = _Text(value)
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    else:
        placed = _Whole(value) if isinstance(value, int) else _Real(value)
    placed.path = path
    return placed


def place_of(holder: Any, key: Any) -> str | None:
    """The path of `holder[key]` in the JSON being read (None for an
    object that is not part of it)."""
    if isinstance(holder, _Node):
        return f"{holder.path}.{key}" if holder.path else str(key)
    return f"{holder.path}[{key}]" if isinstance(holder, _Items) else None


def _place(error: WrongValue, trail: _Trail) -> str | None:
    """Where in the JSON the refused value is: where the reader says, or
    the value's own place. `null`, `true` and `false` have none: theirs is
    the last place a reader took one from, so a reader checks such a field
    before it reads the next, or says where it is."""
    found = error.found
    if error.at is not None:
        return error.at
    if isinstance(found, (_Node, _Items, _Text, _Whole, _Real)):
        return found.path or None
    for path, value in reversed(trail):
        if value is found:
            return path
    return None


def text_of(value: Any, expected: str = "text") -> str:
    """A value read as text: text, or a number as it is written."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise WrongValue(value, expected)


def items_of(value: Any, expected: str = "a list") -> list[Any]:
    """A value read as a list; one that is absent (null) is empty."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    raise WrongValue(value, expected)


def node_of(value: Any, expected: str = "an object") -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    raise WrongValue(value, expected)


def quote_identifier(name: str) -> str:
    """Backtick-quote a single identifier unless it is plain and not reserved."""
    if _PLAIN_IDENTIFIER.fullmatch(name) and name.upper() not in _RESERVED:
        return name
    return "`" + name.replace("`", "``") + "`"


def name_sql(name: Any) -> str:
    """ASQL for a name slot: `col`, `t.col`, `db.table`, `t.*`, or expression text."""
    text = text_of(name, "a name").strip()
    if not text or text == "*":
        return text
    if "`" in text:
        return text  # already quoted by the writer
    if _NUMBER.fullmatch(text) or any(c in _EXPRESSION_CHARS for c in text):
        return text  # expression text, pasted verbatim
    parts = text.split(".")
    if parts[-1] == "*":
        return ".".join(quote_identifier(p) for p in parts[:-1]) + ".*"
    return ".".join(quote_identifier(p) for p in parts)


def _alias_sql(name: Any) -> str:
    """One identifier (an alias, a column node's name): quoted unless plain.

    The generator backtick-quotes a name that was written quoted although it
    is plain (`Total`, case-sensitive on some engines): text with a backtick
    is one quoted identifier and nothing else, or it is refused.
    """
    text = text_of(name, "a name")
    if "`" not in text:
        return quote_identifier(text)
    try:
        tokens = ASQLTokenizer().tokenize(text)
    except SqlglotError:
        tokens = []
    if (
        len(tokens) != 1
        or tokens[0].token_type is not TokenType.IDENTIFIER
        or tokens[0].comments
    ):
        raise WrongValue(
            name, "one name", problem=f"text that is not one name: {text!r}"
        )
    return text


def _comments(comments: Any) -> list[str]:
    """The texts of a `comments` field."""
    return [
        text
        for comment in items_of(comments, "a list of comments")
        if (text := text_of(comment, "the text of a comment").strip())
    ]


def _table_sql(table: Any, alias: Any = None) -> str:
    text = name_sql(table)
    if not text.strip():
        raise WrongValue(table, "the name of a table")
    if not is_nothing(alias):
        text = f"{text} AS {_alias_sql(alias)}"
    return text


def json_to_asql(
    query_json: Any,
    registry: "Registry | None" = None,
) -> str:
    """
    Convert JSON representation to ASQL text.

    Args:
        query_json: the list of pipelines (anything else is refused)
        registry: The steps that read the transforms back, and the syntax
            their text is in; the standard library's, unless plugins add
            transform types or syntax of their own
            (`ASQL.with_plugins([...]).REGISTRY`).

    Returns:
        ASQL query as string
    """
    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    trail: _Trail = []
    try:
        if not isinstance(query_json, list):
            raise WrongValue(query_json, "a list of pipelines")
        return _json_to_asql(_tracked(query_json, "", trail), registry)
    except RecursionError:
        # The JSON is walked on the Python stack.
        raise nested_too_deeply() from None
    except _Wrong as wrong:
        raise _wrong_value(wrong.where, wrong.error, trail) from wrong.error
    except WrongValue as error:
        raise _wrong_value("", error, trail) from error


class _Wrong(Signal):
    """A `WrongValue` on its way out, with the transform it was found in."""

    def __init__(self, where: str, error: WrongValue) -> None:
        super().__init__(where)
        self.where = where
        self.error = error


def _wrong_value(where: str, error: WrongValue, trail: _Trail) -> ASQLCompilationError:
    """The coded error for a wrong value: the field it is in (its path
    from the top of the JSON), and `where` (the transform) when known."""
    place = _place(error, trail)
    named = f"`{place}`" if place else "A value"
    if where:
        named = f"{named} ({where})" if place else where[0].upper() + where[1:]
    return ASQLCompilationError.from_code(
        dx.JSON_WRONG_VALUE, where=named, problem=str(error)
    )


def _json_to_asql(pipelines: list[dict[str, Any]], registry: "Registry") -> str:
    if not pipelines:
        raise ASQLCompilationError.from_code(dx.JSON_NO_PIPELINE, found="an empty list")

    result_lines: list[str] = []

    # `SET` statements and the `def` lines the pipelines' function calls rely
    # on, verbatim. A SET goes after the definitions written before it.
    pipelines = [node_of(pipeline, "a pipeline object") for pipeline in pipelines]
    definitions = [
        text_of(definition, "the text of a `def`")
        for pipeline in pipelines
        for definition in items_of(pipeline.get("definitions"))
    ]
    settings: list[tuple[int, str]] = []
    for pipeline in pipelines:
        for setting in items_of(pipeline.get("settings")):
            written = setting.get("asql", "") if isinstance(setting, dict) else setting
            entry = setting if isinstance(setting, dict) else {}
            text = text_of(written, "the text of a `SET`")
            text = text.strip().rstrip(";").strip()
            if text:
                place = entry.get("after_definitions") or 0
                if isinstance(place, bool) or not isinstance(place, int):
                    raise WrongValue(place, "a number of `def` lines")
                settings.append((min(place, len(definitions)), f"{text};"))
    for index in range(len(definitions) + 1):
        result_lines.extend(text for after, text in settings if after == index)
        if index < len(definitions):
            result_lines.append(definitions[index])
    if result_lines:
        result_lines.append("")

    for i, pipeline in enumerate(pipelines):
        from_clause = pipeline.get("from", {})
        from_table = (
            from_clause.get("table", "") if isinstance(from_clause, dict) else ""
        )
        name = pipeline.get("name")

        # Check if this pipeline continues from a CTE we just created
        # If so, we don't need a new FROM - just continue the pipeline
        previous = pipelines[i - 1] if i > 0 else None
        is_continuation = (
            previous is not None
            and bool(previous.get("name"))
            and from_table == previous.get("name")
            and not pipeline.get("raw")
            and not (isinstance(from_clause, dict) and from_clause.get("alias"))
            # `false`: it reads the stage as a table, in no order.
            and pipeline.get("continues", True)
        )

        if is_continuation:
            # Continue the pipeline - just add transforms (no FROM)
            if pipeline.get("comments"):
                result_lines += comment_lines(_comments(pipeline["comments"]))
            transforms_lines = _transforms_to_asql_lines(
                pipeline.get("transforms", []), registry
            )
            result_lines.extend(transforms_lines)
        else:
            # Start a new pipeline with FROM
            # Handle set operations (UNION, INTERSECT, EXCEPT) before this pipeline
            set_op = previous.get("set_operation") if previous else None
            if set_op:
                set_op = node_of(set_op, "a set operation object")
                kind = set_op.get("type", "union")
                if kind not in ("union", "intersect", "except"):
                    raise WrongValue(
                        kind,
                        "`union`, `intersect` or `except`",
                        problem=f"{kind!r} where `union`, `intersect` or "
                        "`except` is read"
                        if isinstance(kind, str)
                        else None,
                    )
                op_type = kind.upper()
                if flag_of(set_op.get("all")):
                    op_type += " ALL"
                result_lines.append(op_type)
            elif previous is not None and previous.get("name"):
                # `stash as x` then a fresh `from`: the CTEs carry over
                result_lines.append("")
            elif previous is not None:
                # Independent pipelines are separate statements
                result_lines.append(";")

            pipeline_asql = _pipeline_to_asql(pipeline, registry)
            result_lines.append(pipeline_asql)

        # Add stash for named pipelines (CTEs)
        if name:
            result_lines += with_comments(
                [_named(name, registry)], _comments(pipeline.get("name_comments") or [])
            )

    return "\n".join(result_lines)


# What a transform holds beside its step's operands.
_ENVELOPE = ("id", "type", "comments", "output_columns")
# The fields of an expression given as an object.
_EXPRESSION_FIELDS = ("expression", "name", "direction", "nulls")
_RAW_FIELDS = ("type", "asql")


class _Fields:
    """A transform (or an object inside one) as the record a step's `print`
    reads: an attribute for each field, None for one that is absent or
    empty text. It keeps which fields were read: one that holds something
    and that the step never read would be dropped, and is refused."""

    def __init__(self, node: dict[str, Any], read: tuple[str, ...] = ()) -> None:
        self.node = node
        self.taken: dict[str, Any] = dict.fromkeys(read)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if name not in self.taken:
            self.taken[name] = _field(self.node.get(name))
        return self.taken[name]

    def reads(self, *names: str) -> None:
        """`names` are read from the node itself, not through the record."""
        for name in names:
            self.taken.setdefault(name)

    def refuse_unread(self, by: str) -> None:
        """Refuse a field that holds something and was not read."""
        for key, value in self.node.items():
            if key not in self.taken:
                if value is None or value is False or value == "" or value == []:
                    continue
                raise WrongValue(
                    value,
                    "",
                    at=place_of(self.node, key),
                    problem=f"a field `{key}` that {by} does not read",
                )
            _refuse_unread(self.taken[key], by)


def _refuse_unread(taken: Any, by: str) -> None:
    if isinstance(taken, _Fields):
        taken.refuse_unread(by)
    elif isinstance(taken, list):
        for item in taken:
            _refuse_unread(item, by)


def _field(value: Any) -> Any:
    if isinstance(value, dict):
        return _Fields(value)
    if isinstance(value, list):
        return [_field(item) for item in value]
    return None if is_nothing(value) else value


_DIRECTIONS = ("asc", "desc")
_NULLS = ("first", "last")


class _Reader:
    """What a step's `print` writes a transform's fields with, in the place
    of the ASQL generator: a field is ASQL text already. A value of another
    kind is refused (`ERR-JSON-WRONG-VALUE`), and so is text that is not one
    expression: nothing a field holds can end its step or add an item to it.
    Without a registry the text is the generator's own and is not read."""

    def __init__(self, registry: "Registry | None" = None) -> None:
        self.registry = registry

    def one(self, text: str, value: Any, expected: str) -> str:
        """`text`, which is one operand (an expression, or a table) and
        nothing after it."""
        if self.registry is None:
            return text
        from asql.dialect import ASQL
        from asql.dialect.parser import ASQLParser

        dialect = ASQL.with_plugins(self.registry.plugins)()
        parser = dialect.parser()
        assert isinstance(parser, ASQLParser)
        where = ""
        try:
            tokens = dialect.tokenize(text)
            tree = parser.parse_operand(tokens, text)
        except (SqlglotError, ASQLError) as error:
            tokens, tree = [], None
            for found in getattr(error, "errors", None) or ():
                where = f" (line {found.get('line')}, col {found.get('col')} of it)"
                break
        if any(token.token_type is TokenType.SEMICOLON for token in tokens):
            tree = None
        if any(token.comments for token in tokens):
            raise WrongValue(
                value,
                expected,
                problem="a comment in the text of an expression; a step's "
                "comments are its `comments`",
            )
        if tree is None:
            raise WrongValue(
                value,
                expected,
                problem=f"text that is not {expected}: {text!r}{where}",
            )
        return text

    def sql(self, value: Any) -> str:
        """An expression: its text, or one of the two structures."""
        if not isinstance(value, _Fields):
            return self.one(_text_needed(value, "ASQL text"), value, "one expression")
        node = value.node
        if node.get("type") == RAW_TRANSFORM:
            value.reads(*_RAW_FIELDS)
            return _text_needed(node.get("asql"), "ASQL text")
        value.reads(*_EXPRESSION_FIELDS)
        expression = node.get("expression")
        if "direction" in node or "nulls" in node:
            nulls, direction = node.get("nulls"), node.get("direction")
            return ordered_text(
                self.one(
                    _text_needed(expression, "an expression to order by"),
                    expression,
                    "one expression",
                ),
                not is_nothing(direction)
                and self.word(direction, _DIRECTIONS) == "desc",
                "" if is_nothing(nulls) else f" nulls {self.word(nulls, _NULLS)}",
            )
        name = node.get("name")
        if is_nothing(expression):
            if is_nothing(name):
                raise WrongValue(node, "ASQL text")
            return self.name(name)
        text = self.one(
            _text_needed(expression, "an expression"), expression, "one expression"
        )
        return text if is_nothing(name) else f"{text} AS {_alias_sql(name)}"

    def name(self, value: Any) -> str:
        if isinstance(value, _Fields):
            raise WrongValue(value.node, "a name")
        text = name_sql(value)
        if not text.strip():
            raise WrongValue(value, "a name")
        return self.one(text, value, "a name or one expression")

    @staticmethod
    def word(value: Any, words: Any) -> str:
        """A field that holds one of `words`."""
        expected = " or ".join(f"`{word}`" for word in words)
        word = text_of(value, expected).strip().lower()
        if word not in words:
            raise WrongValue(value, expected)
        return word


_READER = _Reader()


def _text_needed(value: Any, expected: str) -> str:
    """ASQL text a field holds (a number is its digits), trimmed; one that
    is absent or empty is refused: a step is never written without a part
    of it."""
    text = text_of(value, expected).strip()
    if not text:
        raise WrongValue(value, expected)
    return text


def _step_lines(step: Any, transform: dict[str, Any], registry: "Registry") -> Any:
    """The transform as the lines its step prints: each field of it read
    as the operand of that name, and none left unread."""
    fields = _Fields(transform, read=_ENVELOPE)
    said = f"`{step.keyword.lower()}`"
    if step.shape is not None and (missing := step.shape.missing(fields)):
        raise ASQLCompilationError.from_code(
            dx.JSON_MISSING_OPERAND,
            type=repr(transform.get("type")),
            operand=missing[0],
            step=f"{step.keyword.lower()} {step.shape.text}",
        )
    if step.shape is not None and (miscounted := step.shape.miscounted(transform)):
        field, wanted = miscounted
        raise WrongValue(transform[field], wanted, at=place_of(transform, field))
    try:
        lines = printed(registry, step, fields, _Reader(registry), checked=False)
    except (TypeError, AttributeError) as error:
        # From a step of the language (a plugin's is reported as its own):
        # a field of another kind than the step reads there, a list where
        # an object is, nothing where a list is.
        raise WrongValue(transform, f"{said} with each field of its kind") from error
    fields.refuse_unread(said)
    return lines


def _named(name: Any, registry: "Registry") -> str:
    """`stash as name`: the step that names a stage writes it."""
    step = registry.steps["STASH"]
    return f"  {''.join(_step_lines(step, {'name': name}, registry))}"


def _transforms_to_asql_lines(
    transforms: list[dict[str, Any]], registry: "Registry"
) -> list[str]:
    """Convert transforms list to ASQL lines (without FROM clause).

    Each transform is written by the step registered for its type; a `raw`
    transform is ASQL text as it is.
    """
    steps = registry.json_steps()
    lines: list[str] = []
    before: Any = None  # the type of the transform before

    for transform in items_of(transforms, "a list of transforms"):
        transform = node_of(transform, "a transform object")
        kind = transform.get("type")
        first_line = len(lines)
        step = steps.get(kind) if isinstance(kind, str) else None
        try:
            if step is not None:
                written = _step_lines(step, transform, registry)
            elif kind == RAW_TRANSFORM:
                written = [_text_needed(transform.get("asql"), "ASQL text")]
            else:
                raise ASQLCompilationError.from_code(
                    dx.JSON_UNKNOWN_TYPE, kind="transform", type=repr(kind)
                )
            written = set_off("" if kind == before or not lines else lines[-1], written)
            before = kind
            lines.extend(f"  {line}" for line in written)

            comments = transform.get("comments")
            if comments is not None:
                _add_comments(lines, first_line, comments)
        except WrongValue as error:
            raise _Wrong(f"the {kind!r} transform", error) from error

    return lines


def _add_comments(lines: list[str], first_line: int, comments: list[Any]) -> None:
    """Put a step's comments with its lines (those from `first_line`), as
    the ASQL writer does."""
    lines[first_line:] = with_comments(lines[first_line:], _comments(comments))


def _pipeline_to_asql(pipeline: dict[str, Any], registry: "Registry") -> str:
    """Convert a single pipeline to ASQL text (including FROM clause)."""
    lines: list[str] = []
    # Comments on the pipeline itself lead it, on lines of their own.
    if pipeline.get("comments"):
        lines += comment_lines(_comments(pipeline["comments"]))

    raw = pipeline.get("raw")
    if raw:
        return "\n".join([*lines, text_of(raw, "the text of a pipeline").strip()])

    # FROM clause
    written = pipeline.get("from")
    from_clause = written if isinstance(written, dict) else {}
    table = from_clause.get("table", "")
    source = from_clause.get("raw")
    first_line = len(lines)
    if source:
        lines.append(f"from {text_of(source, 'the text of a source').strip()}")
    elif table:
        _Reader(registry).one(name_sql(table), table, "the name of a table")
        lines.append(f"from {_table_sql(table, from_clause.get('alias'))}")
    else:
        raise ASQLCompilationError.from_code(
            dx.JSON_NO_SOURCE,
            found=(
                "it has no `from`"
                if written is None
                else f"its `from` is {json.dumps(written)}, which names no table"
            ),
        )
    if from_clause.get("comments"):
        _add_comments(lines, first_line, from_clause["comments"])

    # Add transforms
    transform_lines = _transforms_to_asql_lines(
        pipeline.get("transforms", []), registry
    )
    lines.extend(transform_lines)

    return "\n".join(lines)


def validate_pipelines(pipelines: dict[str, Any] | list[dict[str, Any]]) -> list[str]:
    """
    Validate pipeline JSON for common errors.

    Args:
        pipelines: Pipeline(s) to validate

    Returns:
        List of warning/error messages (empty if valid)
    """
    if isinstance(pipelines, dict):
        pipelines = [pipelines]

    if not pipelines:
        return ["No pipelines provided"]

    errors: list[str] = []

    # Track defined pipeline names for reference validation
    defined_names: list[str] = []

    for i, pipeline in enumerate(pipelines):
        pipeline_label = f"Pipeline {i + 1}"
        name = pipeline.get("name")

        # Validate pipeline name format
        if name:
            if not _is_valid_identifier(name):
                errors.append(
                    f"{pipeline_label}: Invalid pipeline name '{name}'. "
                    "Use only letters, numbers, and underscores."
                )
            if name in defined_names:
                errors.append(
                    f"{pipeline_label}: Duplicate pipeline name '{name}'. "
                    "Each CTE must have a unique name."
                )
            defined_names.append(name)

        # Validate FROM clause
        from_clause = pipeline.get("from", {})
        table = from_clause.get("table", "") or from_clause.get("raw", "")

        if not table and not pipeline.get("raw"):
            errors.append(f"{pipeline_label}: Missing FROM table")

        # Check if FROM references an undefined pipeline
        if table and table in defined_names:
            # Valid reference to previous pipeline
            pass
        elif table and _looks_like_cte_reference(table, defined_names):
            # Might be referencing a pipeline defined later
            pass

        # Validate set_operation on non-last pipeline
        set_op = pipeline.get("set_operation")
        if set_op and i == len(pipelines) - 1:
            errors.append(
                f"{pipeline_label}: set_operation should not be on the last pipeline"
            )

    # Check for circular references (basic check)
    circular_errors = _check_circular_references(pipelines)
    errors.extend(circular_errors)

    return errors


def _is_valid_identifier(name: str) -> bool:
    """Check if name is a valid SQL identifier."""
    if not name:
        return False
    # Must start with letter or underscore
    if not (name[0].isalpha() or name[0] == "_"):
        return False
    # Rest must be alphanumeric or underscore
    return all(c.isalnum() or c == "_" for c in name)


def _looks_like_cte_reference(table: str, defined_names: list[str]) -> bool:
    """Check if table name looks like it could be a CTE reference."""
    # If it's a simple identifier (no dots), it could be a CTE
    return "." not in table and _is_valid_identifier(table)


def _check_circular_references(pipelines: list[dict[str, Any]]) -> list[str]:
    """
    Check for circular references between pipelines.

    A circular reference occurs when pipeline A references pipeline B,
    and pipeline B (directly or indirectly) references pipeline A.
    """
    errors: list[str] = []

    # Build dependency graph
    # name -> set of names it references
    dependencies: dict[str, set[str]] = {}
    name_to_idx: dict[str, int] = {}

    for i, pipeline in enumerate(pipelines):
        name = pipeline.get("name")
        if not name:
            continue

        name_to_idx[name] = i
        deps: set[str] = set()

        # Check FROM clause
        from_table = pipeline.get("from", {}).get("table", "")
        if from_table and _is_valid_identifier(from_table):
            deps.add(from_table)

        # Check JOIN transforms
        for transform in pipeline.get("transforms", []):
            if transform.get("type") == "join":
                join_table = transform.get("table", "")
                if join_table and _is_valid_identifier(join_table):
                    deps.add(join_table)

        dependencies[name] = deps

    # Check for cycles using DFS
    visited: set[str] = set()
    rec_stack: set[str] = set()

    def has_cycle(name: str, path: list[str]) -> bool:
        if name in rec_stack:
            cycle_start = path.index(name)
            cycle = path[cycle_start:] + [name]
            errors.append(f"Circular reference detected: {' -> '.join(cycle)}")
            return True

        if name in visited:
            return False

        visited.add(name)
        rec_stack.add(name)
        path.append(name)

        for dep in dependencies.get(name, set()):
            if dep in dependencies:  # Only check if it's a defined pipeline
                if has_cycle(dep, path):
                    return True

        path.pop()
        rec_stack.remove(name)
        return False

    for name in dependencies:
        if name not in visited:
            has_cycle(name, [])

    return errors
