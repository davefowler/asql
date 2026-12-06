"""
JSON Schema for Visual ASQL Editor

Provides conversion from JSON representation to ASQL text.
For JSON output, use the visual_asql dialect:
    sqlglot.transpile(sql, read="asql", write="visual_asql")

JSON Format:
    Always an array of pipelines:
    [
        {"name": "cte_name", "from": {...}, "transforms": [...], "set_operation": {...}},
        {"name": null, "from": {...}, "transforms": [...]}
    ]

    - name: null for output/unnamed queries, string for CTEs
    - set_operation: {"type": "union"|"intersect"|"except", "all": bool}
    - raw: ASQL text for a whole pipeline the visual form cannot model
    - from.raw: ASQL text for a FROM source that is not a plain table
    - definitions / settings (first pipeline of a statement): the `def` lines
      and `SET` statements the statement is read under, as ASQL text
    - comments (pipeline, from, transform): printed above the pipeline, or at
      the end of the step's line

Names versus expressions:
    Fields that hold a *name* (from.table, join.table, column nodes, aliases,
    dimension strings, order-by columns, aggregate columns, except/rename
    columns) are raw, unquoted identifiers; anything that is not a plain
    identifier is backtick-quoted here, and a name that is already
    backtick-quoted is kept as written. Fields that hold an *expression*
    (``expression`` keys and ``raw`` nodes) are ASQL text pasted verbatim.
"""

import json
import re
from typing import TYPE_CHECKING, Any

from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from asql.core.macros import nested_too_deeply
from asql.core.steps import NAME_SLOT, RAW_TRANSFORM, lines as step_lines
from asql.dialect.tokenizer import ASQLTokenizer
from asql.errors import ASQLCompilationError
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

# Binary operator precedence, highest binds tightest. Children of lower
# precedence are parenthesized so a hand-built tree keeps its shape.
_PRECEDENCE: dict[str, int] = {
    "OR": 1,
    "AND": 2,
    "=": 4,
    "==": 4,
    "!=": 4,
    "<>": 4,
    "<": 4,
    ">": 4,
    "<=": 4,
    ">=": 4,
    "||": 5,
    "+": 6,
    "-": 6,
    "*": 7,
    "/": 7,
    "%": 7,
}
# `a + (b + c)` may drop its parentheses; `a * (b / c)` and `a - (b - c)` may not.
_ASSOCIATIVE = frozenset({"AND", "OR", "+", "*", "||"})
# Structured comparison-like nodes bind like comparisons.
_COMPARISON_NODES = frozenset(
    {
        "in",
        "not_in",
        "like",
        "ilike",
        "matches",
        "between",
        "null_check",
        "contains",
        "icontains",
        "starts_with",
        "istarts_with",
        "ends_with",
        "iends_with",
    }
)


class WrongValue(Exception):
    """A value of the visual JSON of a kind that is not read where it is."""

    def __init__(self, found: Any, expected: str) -> None:
        super().__init__(f"{kind_of(found)} where {expected} is read")


def kind_of(value: Any) -> str:
    """What a JSON value is, in words."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    return "an object" if isinstance(value, dict) else type(value).__name__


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
    is plain (`Total`, case-sensitive on some engines); that is kept as is.
    """
    name = text_of(name, "a name")
    if len(name) > 2 and name.startswith("`") and name.endswith("`"):
        return name
    return quote_identifier(name)


def _comment_sql(comments: Any, inline: bool) -> str:
    """Comments as ASQL: `-- text`, or `/* text */` where a line comment
    cannot stand (several on one line, or text with a line break)."""
    texts = [
        text
        for comment in items_of(comments, "a list of comments")
        if (text := text_of(comment, "the text of a comment").strip())
    ]
    if all("\n" not in text for text in texts) and (len(texts) == 1 or not inline):
        return "\n".join(f"-- {text}" for text in texts)
    blocks = [f"/* {text.replace('*/', '* /')} */" for text in texts]
    return (" " if inline else "\n").join(blocks)


def _table_sql(table: Any, alias: Any = None) -> str:
    text = name_sql(table)
    if alias:
        text = f"{text} as {_alias_sql(alias)}"
    return text


def json_to_asql(
    query_json: dict[str, Any] | list[dict[str, Any]],
    registry: "Registry | None" = None,
) -> str:
    """
    Convert JSON representation to ASQL text.

    Args:
        query_json: Either:
            - List of pipeline dicts (new format)
            - Single dict with 'from' and 'transforms' keys (legacy format)
        registry: The steps that read the transforms back; the standard
            library's, unless plugins add transform types of their own
            (`ASQL.with_plugins([...]).REGISTRY`).

    Returns:
        ASQL query as string
    """
    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    try:
        return _json_to_asql(query_json, registry)
    except RecursionError:
        # The JSON is walked on the Python stack.
        raise nested_too_deeply() from None
    except (WrongValue, *_NOT_READ) as error:
        raise _wrong_value("A pipeline", error) from error


# What reading a value of the wrong kind raises where nothing checked it.
_NOT_READ = (AttributeError, TypeError, KeyError, IndexError)


def _wrong_value(
    where: str, error: Exception, holder: Any = None
) -> ASQLCompilationError:
    """The coded error for a value of the wrong kind in `where`."""
    if isinstance(error, WrongValue):
        problem = str(error)
    else:
        problem = "a value of a kind that is not read there"
        if isinstance(holder, dict):
            fields = ", ".join(
                f"`{name}`: {kind_of(value)}"
                for name, value in holder.items()
                if name not in ("type", "id", "output_columns")
            )
            problem += f" (it has {fields})" if fields else ""
    return ASQLCompilationError.from_code(
        dx.JSON_WRONG_VALUE, where=where, problem=problem
    )


def _json_to_asql(
    query_json: dict[str, Any] | list[dict[str, Any]], registry: "Registry"
) -> str:
    # Handle legacy single-pipeline format
    pipelines = [query_json] if isinstance(query_json, dict) else query_json

    if not pipelines:
        raise ASQLCompilationError.from_code(
            dx.JSON_NO_PIPELINE,
            found="an empty list" if isinstance(query_json, list) else "empty",
        )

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
            entry = setting if isinstance(setting, dict) else {"asql": setting}
            text = text_of(entry.get("asql", ""), "the text of a `SET`")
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
        )

        if is_continuation:
            # Continue the pipeline - just add transforms (no FROM)
            if pipeline.get("comments"):
                result_lines.append(_comment_sql(pipeline["comments"], inline=False))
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
                op_type = text_of(set_op.get("type", "union")).upper()
                if set_op.get("all"):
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
            result_lines.append(_named(name, registry))

    return "\n".join(result_lines)


class _Reader:
    """What a step's `from_json` hook spells with: names, expressions, and
    the values of a transform read as what they have to be. A value of
    another kind is refused (`ERR-JSON-WRONG-VALUE`)."""

    name = staticmethod(name_sql)
    alias = staticmethod(_alias_sql)
    table = staticmethod(_table_sql)
    items = staticmethod(items_of)
    node = staticmethod(node_of)

    @staticmethod
    def text(value: Any, expected: str = "text") -> str:
        """ASQL text a field holds (a number is its digits), trimmed."""
        return text_of(value, expected).strip()

    @staticmethod
    def expression(node: dict[str, Any] | str) -> str:
        return _expression_to_asql(node)


_READER = _Reader()


def _named(name: Any, registry: "Registry") -> str:
    """`stash as name`: the step that names a stage writes it."""
    step = registry.steps_at(NAME_SLOT)[-1]
    assert step.from_json is not None
    return f"  {''.join(step_lines(step.from_json({'name': name}, _READER)))}"


def _transforms_to_asql_lines(
    transforms: list[dict[str, Any]], registry: "Registry"
) -> list[str]:
    """Convert transforms list to ASQL lines (without FROM clause).

    Each transform is written by the step registered for its type
    (`from_json`); a `raw` transform is ASQL text as it is.
    """
    steps = registry.json_steps()
    lines: list[str] = []

    for transform in items_of(transforms, "a list of transforms"):
        transform = node_of(transform, "a transform object")
        kind = transform.get("type")
        first_line = len(lines)
        step = steps.get(kind) if isinstance(kind, str) else None
        try:
            if step is not None and step.from_json is not None:
                if step.shape is not None:
                    _check_operands(step, kind, transform)
                written = step_lines(step.from_json(transform, _READER))
            elif kind == RAW_TRANSFORM:
                written = [text_of(transform.get("asql", "")).strip()]
            else:
                raise ASQLCompilationError.from_code(
                    dx.JSON_UNKNOWN_TYPE, kind="transform", type=repr(kind)
                )
            lines.extend(f"  {line}" for line in written if line)

            if transform.get("comments"):
                _add_comments(lines, first_line, transform["comments"])
        except (WrongValue, *_NOT_READ) as error:
            raise _wrong_value(f"The {kind!r} transform", error, transform) from error

    return lines


def _check_operands(step: Any, kind: Any, transform: dict[str, Any]) -> None:
    """Refuse a transform of a step with a `shape` whose operands are not
    all there as text: each one, and each item of one that takes several."""
    from asql.core.shapes import KINDS

    shape = step.shape

    def lacks(operand: str) -> ASQLCompilationError:
        return ASQLCompilationError.from_code(
            dx.JSON_MISSING_OPERAND,
            type=repr(kind),
            operand=operand,
            step=f"{step.keyword.lower()} {shape.text}",
        )

    for operand in shape.operands:
        value = transform.get(operand.name)
        if value is None:
            continue
        expected = f"text for `{operand.name}`"
        if not KINDS[operand.kind].several:
            text_of(value, expected)
            continue
        for item in items_of(value, f"a list of texts for `{operand.name}`"):
            if item is None or item == "":
                raise lacks(operand.name)
            text_of(item, expected)
    if missing := shape.missing(transform):
        raise lacks(missing[0])


def _add_comments(lines: list[str], first_line: int, comments: list[Any]) -> None:
    """Put a step's comments at the end of its last line, where the parser
    keeps them with the step; a step that printed nothing leaves them on a
    line of their own."""
    if len(lines) > first_line:
        lines[-1] += f"  {_comment_sql(comments, inline=True)}"
    elif text := _comment_sql(comments, inline=False):
        lines.append(text)


def _pipeline_to_asql(pipeline: dict[str, Any], registry: "Registry") -> str:
    """Convert a single pipeline to ASQL text (including FROM clause)."""
    lines: list[str] = []
    # Comments on the pipeline itself lead it, on lines of their own.
    if pipeline.get("comments"):
        lines.append(_comment_sql(pipeline["comments"], inline=False))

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


def _string_literal(value: Any) -> str:
    """An ASQL string literal; double quotes unless the value contains one."""
    text = str(value)
    if '"' not in text:
        return f'"{text}"'
    return "'" + text.replace("'", "''") + "'"


def _binary_operand(parent_op: str, operand: dict[str, Any] | str, right: bool) -> str:
    """Render a binary operator's child, parenthesized if it binds looser."""
    text = _expression_to_asql(operand)
    if not isinstance(operand, dict):
        return text
    parent_prec = _PRECEDENCE.get(parent_op.upper(), 4)
    child_type = operand.get("type")
    if child_type in ("binary", "binary_op"):
        child_op = text_of(operand.get("op") or operand.get("operator", "=")).upper()
        child_prec = _PRECEDENCE.get(child_op, 4)
        same_associative_op = child_op == parent_op.upper() and child_op in _ASSOCIATIVE
        if child_prec < parent_prec or (
            child_prec == parent_prec
            and (right or parent_prec == 4)
            and not same_associative_op
        ):
            return f"({text})"
    elif child_type in _COMPARISON_NODES and parent_prec >= 4:
        return f"({text})"
    return text


def _expression_to_asql(expr: dict[str, Any] | str) -> str:
    """Convert JSON expression to ASQL text.

    Args:
        expr: Either a dict with 'type' field for structured expressions,
              or a plain string that gets returned as-is.
    """
    if not expr and not isinstance(expr, bool):
        return ""

    # If it's already a string (plain SQL condition), return as-is
    if isinstance(expr, str):
        return expr
    expr = node_of(expr, "an expression (text, or an object with a `type`)")

    expr_type = expr.get("type")

    if expr_type == "column":
        table = expr.get("table", "")
        name = text_of(expr.get("name", ""), "a name")
        column_sql = "*" if name == "*" else _alias_sql(name)
        if table:
            return f"{name_sql(table)}.{column_sql}"
        return column_sql

    elif expr_type == "star":
        return "*"

    elif expr_type == "literal":
        value = expr.get("value", "")
        data_type = expr.get("data_type", "string")

        if value is None:
            return "null"
        if data_type == "string":
            return _string_literal(value)
        elif data_type == "number":
            return str(value)
        elif data_type == "boolean":
            return str(value).lower()
        elif data_type == "null":
            return "null"
        else:
            # Fallback: treat as string
            return _string_literal(value)

    elif expr_type == "paren":
        return f"({_expression_to_asql(expr.get('expression', {}))})"

    elif expr_type == "binary" or expr_type == "binary_op":
        # Support both 'op' (generator format) and 'operator' (legacy format)
        operator = text_of(expr.get("op") or expr.get("operator", "="))
        left = _binary_operand(operator, expr.get("left", {}), right=False)
        right = _binary_operand(operator, expr.get("right", {}), right=True)

        # Convert SQL = to ASQL ==
        if operator == "=":
            operator = "=="

        return f"{left} {operator} {right}"

    elif expr_type == "unary_op":
        operand_json = expr.get("operand", {})
        operand = _expression_to_asql(operand_json)
        operator = expr.get("operator", "")
        if operator == "not":
            return f"not ({operand})"
        child_type = (
            operand_json.get("type") if isinstance(operand_json, dict) else None
        )
        if (
            child_type in ("binary", "binary_op")
            or child_type in _COMPARISON_NODES
            # `--1` would start a comment
            or (operator == "-" and operand.startswith("-"))
        ):
            operand = f"({operand})"
        return f"-{operand}" if operator == "-" else f"{operator} {operand}"

    # Null checks
    elif expr_type == "null_check":
        operand = _expression_to_asql(expr.get("operand", {}))
        operator = expr.get("operator", "is null")
        if operator == "is null":
            return f"{operand} == null"
        elif operator == "is not null":
            return f"{operand} != null"
        return f"{operand} {operator}"

    # IN operator
    elif expr_type == "in":
        operand = _expression_to_asql(expr.get("operand", {}))
        values = items_of(expr.get("values"))
        value_strs = [_expression_to_asql(v) for v in values]
        return f"{operand} in ({', '.join(value_strs)})"

    # NOT IN operator
    elif expr_type == "not_in":
        operand = _expression_to_asql(expr.get("operand", {}))
        values = items_of(expr.get("values"))
        value_strs = [_expression_to_asql(v) for v in values]
        return f"{operand} not in ({', '.join(value_strs)})"

    # LIKE / ILIKE operators (SQL patterns, kept as LIKE)
    elif expr_type in ("like", "ilike"):
        operand = _expression_to_asql(expr.get("operand", {}))
        pattern = _expression_to_asql(expr.get("pattern", {}))
        negate = "not " if expr.get("negate") else ""
        return f"{operand} {negate}{expr_type} {pattern}"

    # MATCHES operator (regex)
    elif expr_type == "matches":
        operand = _expression_to_asql(expr.get("operand", {}))
        pattern = _expression_to_asql(expr.get("pattern", {}))
        return f"{operand} matches {pattern}"

    # BETWEEN operator
    elif expr_type == "between":
        operand = _expression_to_asql(expr.get("operand", {}))
        low = _expression_to_asql(expr.get("low", {}))
        high = _expression_to_asql(expr.get("high", {}))
        return f"{operand} between {low} and {high}"

    # String operators (ASQL-specific)
    elif expr_type == "contains":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} contains {value}"

    elif expr_type == "icontains":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} icontains {value}"

    elif expr_type == "starts_with":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} starts with {value}"

    elif expr_type == "istarts_with":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} istarts with {value}"

    elif expr_type == "ends_with":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} ends with {value}"

    elif expr_type == "iends_with":
        operand = _expression_to_asql(expr.get("operand", {}))
        value = _expression_to_asql(expr.get("value", {}))
        return f"{operand} iends with {value}"

    # Function call
    elif expr_type == "function":
        name = text_of(expr.get("name", ""), "a name")
        args = items_of(expr.get("args"))
        arg_strs = [_expression_to_asql(a) for a in args]
        distinct = "distinct " if expr.get("distinct") else ""
        text = f"{name}({distinct}{', '.join(arg_strs)})"
        if expr.get("over"):
            # `running_sum(x) over cohort`: partition shorthand
            text += f" over {_expression_to_asql(expr['over'])}"
        return text

    # Verbatim ASQL text for anything the visual form cannot model
    elif expr_type == "raw":
        return text_of(expr.get("asql", "")).strip()

    elif expr_type == "unknown":
        # Legacy spelling of `raw`
        return text_of(expr.get("value", "")).strip()

    else:
        raise ASQLCompilationError.from_code(
            dx.JSON_UNKNOWN_TYPE, kind="expression", type=repr(expr_type)
        )


# ============================================================================
# Validation Functions
# ============================================================================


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
