"""The hook records a plugin registers.

- `FunctionDef`: a name that expands to an expression (`days_since(x)`).
- `StepDef`: a pipeline keyword (`deduplicate by ...`).
- `OperatorDef`: expression syntax that is not a function call (`x contains y`).
- `PassDef`: an AST pass, at parse stage or at compile stage.
- `SpellingDef`: how one node type prints back as ASQL.
- `SyntaxDef`: a layer around one of the parser's methods.
- `TableDef`: one entry in one of the parser's lookup tables.

`Setting` (in `asql.core.settings`) is the remaining record; it declares an
option.
"""

from __future__ import annotations

import inspect
import typing as t
from dataclasses import dataclass, field

from sqlglot import exp

from asql.core.shapes import record
from asql.core.steps import NAME_SLOT, SLOTS

if t.TYPE_CHECKING:
    from asql.core.context import Context
    from asql.core.shapes import Shape

# A builder is build(args), or build(args, dialect) when it has a `dialect`
# parameter. (sqlglot finds out by calling build(args) and retrying with the
# dialect on a TypeError; the registry hands it wrappers that always take the
# dialect, so that retry never hides a TypeError raised inside a plugin.)
Builder = t.Callable[..., t.Any]
Stage = t.Literal["parse", "compile"]


# On a node a function built: the call's argument count was checked against
# the function's own parameters (see `FunctionDef.checks_arguments`).
ARGUMENTS_CHECKED_META = "asql_arguments_checked"


def arguments_checked(node: exp.Expr) -> exp.Expr:
    """Mark `node` as built by a function that checked the call's arguments."""
    node.meta[ARGUMENTS_CHECKED_META] = True
    return node


# On a node a function declared `aggregate=True` built: "call" when the
# node is one aggregate call, "parts" when it is an expression made of
# sqlglot aggregates (see `declare_aggregate`).
AGGREGATE_META = "asql_aggregate"


def declare_aggregate(built: exp.Expr, args: t.Sequence[t.Any]) -> exp.Expr:
    """Mark what a function declared `aggregate=True` built from `args`.

    Decided here, where the arguments can still be told from what the
    function wrote around them: `exp.Anonymous("MY_AGG", [x])` is one
    aggregate call whatever `x` is (`my_agg(cost + (from t select max(c)))`
    has an aggregate in its argument, not in itself), and
    `(sum(r) - sum(c)) / sum(r)` is an expression whose parts are aggregates.
    """
    given = [arg for arg in args if isinstance(arg, exp.Expr)]

    def own(node: exp.Expr) -> t.Iterator[exp.Expr]:
        # The nodes of `node` the function wrote: not an argument (the node
        # it was given, or a copy of it), nor anything in one.
        if any(node is arg or node == arg for arg in given):
            return
        yield node
        for child in node.iter_expressions():
            yield from own(child)

    made_of_aggregates = any(isinstance(node, exp.AggFunc) for node in own(built))
    built.meta[AGGREGATE_META] = "parts" if made_of_aggregates else "call"
    return built


def is_declared_aggregate(node: exp.Expr) -> bool:
    """Whether a function declared `aggregate=True` built `node`, be it one
    aggregate call or an expression of several (what names it: its call)."""
    meta = node._meta
    return bool(meta and meta.get(AGGREGATE_META))


def is_aggregate(node: exp.Expr) -> bool:
    """Whether `node` is an aggregate call: the one answer for every pass.

    It is a sqlglot `AggFunc`, or what a function registered `aggregate=True`
    built when the function wrote no `AggFunc` of its own
    (`exp.Anonymous("MY_AGG", ...)`, a warehouse's own aggregate). A declared
    expansion made of sqlglot aggregates (`(sum(r) - sum(c)) / sum(r)`) is
    not one aggregate: its parts are, and they are found as such.
    """
    if isinstance(node, exp.AggFunc):
        return True
    meta = node._meta
    return meta is not None and meta.get(AGGREGATE_META) == "call"


def find_aggregates(node: exp.Expr) -> t.Iterator[exp.Expr]:
    """The aggregate calls in `node`, itself included (see `is_aggregate`)."""
    return (found for found in node.walk() if is_aggregate(found))


def has_aggregates(node: exp.Expr) -> bool:
    """Whether there is an aggregate call anywhere in `node`."""
    return next(find_aggregates(node), None) is not None


def aggregate_above(node: exp.Expr, *also: type[exp.Expr]) -> exp.Expr | None:
    """The nearest ancestor of `node` that is an aggregate call, or one of
    the classes in `also`."""
    parent = node.parent
    while parent is not None:
        if is_aggregate(parent) or (also and isinstance(parent, also)):
            return parent
        parent = parent.parent
    return None


def takes_dialect(build: Builder) -> bool:
    """Whether a builder has a `dialect` parameter."""
    try:
        return "dialect" in inspect.signature(build).parameters
    except (TypeError, ValueError):  # a builtin without a signature
        return False


@dataclass(frozen=True)
class FunctionDef:
    """`name(args)` → expression.

    `build` receives the parsed argument list and returns the node, or None
    when it has no reading for those arguments (`ERR-ARGUMENTS-REFUSED`;
    not for a builder that `checks_arguments`, where None is a `return`
    left out). `parse` replaces argument parsing altogether, for functions
    with their own argument grammar (`bucket(x, start=0, end=100,
    width=10)`); it is called after the opening parenthesis has been
    consumed.

    Besides `name(args)`, a one-argument function can be given two paren-free
    spellings:

    - `natural`: the name as a prefix word, `sum amount` / `sum of amount`,
      and as an identifier prefix, `sum_amount`.
    - `spoken`: the underscores of the name written as spaces,
      `days since created_at` for `days_since`, and `days_since_created_at`.

    `call=False` registers only those spellings, for a name whose call form
    sqlglot already parses (`sum`, `count`).
    """

    name: str
    build: Builder | None = None
    parse: t.Callable[[t.Any], exp.Expr | None] | None = None
    aliases: tuple[str, ...] = ()
    natural: bool = False
    spoken: bool = False
    call: bool = True
    # The function folds a group of rows into one value. Its name opens an
    # aggregate block (`group by region (revenue(amount, status))`) and an
    # unaliased call is named after it. A function whose builder returns a
    # sqlglot `AggFunc` needs no declaration; this is for one that returns
    # something else (`exp.Anonymous("SUM", ...)`, an expression of several
    # aggregates) and for the paren-free spellings in a block (`net amount`).
    aggregate: bool = False
    # Target dialect → `build(args, ctx)`, the expansion on that target; the
    # function's own builder is the one for every other (asql/core/targets.py).
    targets: t.Mapping[str, t.Callable[..., exp.Expr]] = field(default_factory=dict)
    # Another registered function this one is a second name for (`total` for
    # `sum`), when the two cannot share one registration. Descriptive only.
    alias_of: str | None = None
    # Tag the built node with the written call so SQL → ASQL and the visual
    # editor print `name(args)` and not its expansion.
    remember: bool = False
    # The builder checks the number of arguments of the call itself (as the
    # ones `Plugin.function` and `Plugin.macro` make do, against the
    # function's parameters). The node it returns is then validated for what
    # that node requires, not against the call: sqlglot would refuse
    # `revenue(amount, status)` returning a one-argument SUM.
    checks_arguments: bool = False
    # One line for editors and generated documentation.
    doc: str = ""
    # One runnable ASQL query that uses it, for the same readers.
    example: str = ""
    # For an editor that lists functions (`asql/ui_schema.py`): the group it
    # is filed under ("date", "window", "aggregate", ...), the name shown
    # (default: the name, underscores as spaces), what each argument is
    # (`("column", "window_size")`, `"labels?"` for an optional one) and the
    # type of the result.
    category: str = ""
    label: str = ""
    args: tuple[str, ...] = ()
    returns: str = ""

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


# The parts of a SELECT a step can say it writes (`StepDef.writes`). What
# each one is staged after is ASQL's to say: `asql.dialect.staging.STAGE_BEFORE`.
WRITES: t.Final = frozenset(
    {
        "where",
        "joins",
        "group",
        "window",
        "projection",
        "having",
        "qualify",
        "distinct",
        "order",
        "limit",
        "offset",
        "source",
    }
)


# The parts of a stage a step can be found in when a query is written back
# (`StepDef.slot`): the slots of a SELECT, and the name of the stage.
STEP_SLOTS: t.Final = (*SLOTS, NAME_SLOT)


@dataclass(frozen=True)
class Foreign:
    """Another language's word for a step: `filter` for `where`.

    Written where the step can stand, the word is refused with the step
    named (`ERR-FOREIGN-STEP`); anywhere else it is the name it always was.
    `write` is what is offered for it when that is more than the step's
    keyword (`select distinct` for `distinct`), and `fix` the whole fix
    where writing the keyword in the word's place is not a query (the
    block of a `group by` for `summarize count(*)`). A step may give its
    own keyword: ASQL's `distinct` takes no columns, another language's
    does.
    """

    word: str
    write: str | None = None
    fix: str | None = None

    def __post_init__(self) -> None:
        if len(self.word.split()) != 1 or self.word != self.word.lower():
            raise ValueError(
                f"another language's word for a step is one word, in lower "
                f"case, not {self.word!r}"
            )


@dataclass(frozen=True)
class StepDef:
    """A pipeline step: `keyword ...` after a source.

    A step is declared in two halves, and there is one way to declare one:

    - `parse(parser)` reads the step's tokens (the keyword itself is already
      consumed) and returns its *operands*: a small record of the sqlglot
      expressions it read, of the step's own making (a dataclass, or
      `asql.core.shapes.Operands`). It builds no query and sees none: the parser's product is the pipeline,
      the steps with their operands in order (`asql.core.pipeline`).
      `shape` (below) supplies this half for a step whose grammar is regular.
    - `apply(lowering, query, operands)` writes the step onto the SELECT
      being built when the pipeline is lowered to SQL, and returns the
      query (`apply(lowering, query)` for a step that is its keyword and
      nothing else: one with no `parse` half and no `shape`): the SELECT it was given, another, or a set operation. Anything
      else, None included, is the plugin's mistake (`ERR-PLUGIN-HOOK-RESULT`).
      `lowering` is `asql.dialect.lowering.Lowering`: `close_stage`,
      `stage_for`, `setting`, `raise_coded`, and `pipeline` / `step`, the
      whole pipeline and where this step is in it.

    How the step is staged against the query built so far:

    - `writes`: the parts of the SELECT the step writes, in the names of
      `asql.dialect.staging.STAGE_BEFORE` ("source", "where", "joins",
      "group", "window", "projection", "having", "qualify", "distinct",
      "order", "limit", "offset"). A step reads the rows of the step before it, so
      where the SELECT already has something those parts cannot be merged
      past (a `where` after a `limit`), the query is closed into a stage
      first and the step gets `select * from` it. `()` for a step that
      writes none of them, or that stages the query itself
      (`lowering.stage_for`, `lowering.close_stage`). Every step says.
    - `trailing`: the step may also follow a SELECT-first SQL query.

    `token`: the keyword is a SQL keyword token (WHERE, `&`), recognized by
    token type; without it the keyword is matched as a word.

    A keyword can mean something else too. Two hooks say where it is the
    step; both are called with the parser standing on the keyword (`_curr`),
    and neither may consume anything:

    - `guard(parser)`: whether the keyword starts the step here at all. For a
      token with another meaning (`*` is also multiplication), and for a word
      that is as good a column name as a step (`rank`, `number`): where the
      guard says no, the word is read as a name.
    - `starts_with`: what follows the keyword when it starts its step, as
      words (`("BY",)`, `("AS",)`) or as a check like `guard`. It is asked
      where a column of that name could be meant just as well, which is
      after a paren-free function: `max sample` is `max(sample)`, and
      `max price sample 10` a step. Without it the step is taken to start
      with an operand (`extend total * 2 as double`).

    `followed_by("BY")` makes a check from words.

    How the step is written back, as ASQL text and as the visual editor's
    JSON, follows from its operands, which are a record with a field for
    each (`asql.core.shapes.Operands`, or a dataclass of the step's own):

    - `shape`: the operands described once, for a step that is words and
      operands in a fixed order (`asql.core.shapes`). It is the `parse`
      half, how the step prints, and its transform in the JSON.
    - `print(operands, writer)`: for a step with a `parse` half of its own,
      the step as ASQL, one string or a list of lines. `writer.sql(x)`
      writes a field and `writer.name(x)` one that is a name; the function
      looks at nothing inside a field. It is called with the operands the
      parser read and the ASQL generator, and with a transform of the
      visual JSON and its reader: the transform is the record, each
      expression in it as ASQL text. A step with a `parse` half and
      neither this nor a shape is written as the text it was read from,
      and has neither `json` nor `recognise`.
    - `json`: the transform's type; the keyword, unless given.
    - `slot` and `recognise(stage, node)`: how the step is found in a
      SELECT that was never ASQL (SQL read from another dialect). `slot` is
      the part of a stage it is found in: one of `asql.core.steps.SLOTS`
      ("where", "joins", "expressions" for the projection, ...) or "name",
      or several. `recognise` returns the operands the step would have
      been read with, or None when what is there is not its own; it may
      return other steps instead (`stage.step(keyword, operands)`, a list
      of them), and an empty list for a node that needs no step. Among the
      steps of a slot, the first that returns something is the step.

    `foreign`: the words other languages write for the step (`Foreign`),
    for the error of one written in its place. They stay names.
    """

    keyword: str
    apply: t.Callable[..., t.Any]
    writes: tuple[str, ...]
    parse: t.Callable[[t.Any], t.Any] | None = None

    def __post_init__(self) -> None:
        writes: t.Any = self.writes
        # A str would be read as its letters.
        if isinstance(writes, str) or not all(
            isinstance(part, str) and part in WRITES for part in writes
        ):
            names = ", ".join(repr(name) for name in sorted(WRITES))
            raise ValueError(
                f"step {self.keyword.lower()!r}: writes={writes!r} is not a "
                f"tuple of the parts of a SELECT a step can write: {names}"
            )
        # A slot no stage has is a step that is never found.
        if not all(at in STEP_SLOTS for at in self.slots):
            names = ", ".join(repr(name) for name in STEP_SLOTS)
            raise ValueError(
                f"step {self.keyword.lower()!r}: slot={self.slot!r} is not a "
                f"part of a stage a step is found in: {names}"
            )
        if problem := self._no_kind():
            raise ValueError(f"step {self.keyword.lower()!r}: {problem}")

    def _no_kind(self) -> str | None:
        """What to change when the arguments do not make one of the kinds
        of step: `shape`; `parse` with `print`; `parse` alone, which is
        written as the text it was read from; the keyword and nothing
        else. Every writer relies on there being no other."""
        printed = self.shape is not None or self.print is not None
        if self.shape is not None and self.parse is not None:
            return "`shape` is the `parse` half; give one of the two"
        if self.shape is not None and self.print is not None:
            return "`shape` prints the step; give `shape`, or `parse` with `print`"
        if self.print is not None and self.parse is None:
            return (
                "`print` writes the operands `parse` returns; give `parse` "
                "too, or `shape` in place of both"
            )
        if self.slot is not None and self.recognise is None:
            return (
                "`slot` says where `recognise` looks for the step; give `recognise` too"
            )
        if self.recognise is not None and self.slot is None:
            return "`recognise` is asked about one part of a stage; give `slot` too"
        if self.recognise is not None and not printed:
            return (
                "`recognise` returns operands, which are written by the "
                "step's `shape` or its `print`; "
                + ("give `print` too" if self.parse is not None else "give `shape`")
            )
        if self.json is not None and self.parse is not None and not printed:
            return (
                "a transform of the JSON is the operands `print` writes; "
                "give `print` too, or leave `json` out: the step is kept "
                "as its text"
            )
        return None

    trailing: bool = False
    token: t.Any = None
    guard: t.Callable[[t.Any], bool] | None = None
    starts_with: tuple[str, ...] | t.Callable[[t.Any], bool] | None = None
    # One line for editors and generated documentation.
    doc: str = ""
    # One runnable ASQL query that uses it, for the same readers.
    example: str = ""
    # False: another spelling of a step that is listed (a symbol for a word),
    # left out of what the registry describes to those readers.
    listed: bool = True
    # Writing the step back (see above).
    slot: str | tuple[str, ...] | None = None
    recognise: t.Callable[[t.Any, t.Any], t.Any] | None = None
    print: t.Callable[[t.Any, t.Any], str | t.Sequence[str]] | None = None
    json: str | None = None
    shape: Shape | None = None
    foreign: tuple[Foreign, ...] = ()

    def read(self, parser: t.Any) -> t.Any:
        """The operands of the step the parser stands in, after its keyword."""
        if self.parse is not None:
            return self.parse(parser)
        if self.shape is not None:
            return self.shape.read(parser, self.keyword)
        return None

    @property
    def takes_operands(self) -> bool:
        """Whether anything follows the keyword: the step has a `parse`
        half or a `shape`."""
        return self.parse is not None or self.shape is not None

    def wrong(self, operands: t.Any) -> str | None:
        """What `operands` would have to be, when they are not what this
        step declares; None when they are. Checked wherever operands come
        in: from `parse`, from `recognise`, and before they are printed."""
        if not self.takes_operands:
            return None if operands is None else "no operands: the step has none"
        if self.shape is not None:
            return self.shape.wrong(operands)
        if self.print is not None and record(operands) is None:
            return (
                "a record of the step's operands (a dataclass, or "
                "`asql.Operands`), which its `print` reads"
            )
        return None  # `parse` alone: the step is kept as its text

    def lines(self, operands: t.Any, writer: t.Any) -> list[str] | None:
        """The step as lines of ASQL; None when the registration does not
        say how it is written."""
        if self.print is not None:
            # (What a plugin's hook returns is not known to be that.)
            written: t.Any = self.print(operands, writer)
            if written is None:
                return []  # no text: the writers refuse it
            # (Anything but lines is one line; the writers refuse what
            # is not text.)
            return list(written) if isinstance(written, (list, tuple)) else [written]
        if self.shape is not None:
            return [self.shape.spell(self.keyword, operands, writer)]
        if not self.takes_operands:
            return [self.keyword.lower()]
        return None

    @property
    def slots(self) -> tuple[str, ...]:
        if self.slot is None:
            return ()
        return (self.slot,) if isinstance(self.slot, str) else tuple(self.slot)


def followed_by(*words: str) -> t.Callable[[t.Any], bool]:
    """A step's `guard` or `starts_with` check: these words follow the keyword.

    @plugin.step("score", guard=followed_by("BY"))      # score by points
    """
    expected = [word.upper() for word in words]

    def check(parser: t.Any) -> bool:
        first = parser._index + 1
        following = parser._tokens[first : first + len(expected)]
        return [token.text.upper() for token in following] == expected

    return check


@dataclass(frozen=True)
class OperatorDef:
    """Expression syntax keyed by words, at one precedence level.

    position="infix":  `left WORDS right`, build(left, right)
    position="prefix": `WORDS operand`,    build(operand)

    `level` is the sqlglot precedence level the operator binds at:
    "comparison" for infix, "unary" for prefix.
    """

    words: tuple[str, ...]
    build: t.Callable[..., exp.Expr]
    position: t.Literal["infix", "prefix"] = "infix"
    level: t.Literal["comparison", "unary"] = "comparison"
    # Target dialect → `build(args, ctx)`, as for a function.
    targets: t.Mapping[str, t.Callable[..., exp.Expr]] = field(default_factory=dict)
    # One line for editors and generated documentation.
    doc: str = ""
    # One runnable ASQL query that uses it, for the same readers.
    example: str = ""
    # The group an editor lists it under ("string"); "words" when not given.
    category: str = ""

    @property
    def spelling(self) -> str:
        return " ".join(self.words).lower()


@dataclass(frozen=True)
class PassDef:
    """An AST pass: `fn(ast, ctx) -> ast` (returning None keeps `ast`).
    Given a query it returns a query; a statement that is not one (a
    `CREATE` written in SQL) may become any expression.

    stage="parse" passes run inside the ASQL parser, with no target dialect,
    so SQL → ASQL and the visual editor see their effect too. stage="compile"
    passes run in `asql.transpile()` once the target is known.

    `after` / `before` name passes this one must follow / precede; the runner
    sorts on them and refuses a cycle. `targets` limits a compile pass to
    those target dialects; `skip_targets` excludes some.
    """

    name: str
    fn: t.Callable[[exp.Expr, Context], exp.Expr | None]
    stage: Stage = "compile"
    after: tuple[str, ...] = ()
    before: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    skip_targets: tuple[str, ...] = ()

    def applies_to(self, target: str | None) -> bool:
        if self.targets and target not in self.targets:
            return False
        return target not in self.skip_targets


@dataclass(frozen=True)
class SyntaxDef:
    """A layer around one of the parser's methods: the escape hatch for
    grammar that is neither a function, a step nor a word operator.

    `fn(parser, parse_next, *args)` is called in place of the method;
    `parse_next(*args)` continues to the layer below and finally to the
    parser's own method. Layers apply in registration order, the last
    registered outermost.

    The method names are sqlglot's (`_parse_unary`, `_parse_bracket`, ...) and
    are not a stable API across sqlglot releases.
    """

    method: str
    fn: t.Callable[..., t.Any]
    # What the layer lets a query say, in one line, and a query that says
    # it: for editors and generated documentation. No one can tell from the
    # method's name.
    doc: str = ""
    example: str = ""


@dataclass(frozen=True)
class SpellingDef:
    """How to print one node type back as ASQL: `fn(node, generator) -> str`,
    or None to leave the node to the spelling registered for the type before
    this one, and at last to the default way of printing it. Used wherever
    ASQL text is written: SQL → ASQL and the text carried in the visual
    editor's JSON.

    Function calls and word operators need none: their written form is
    recorded when they are parsed (`asql.core.provenance`).
    """

    node: type[exp.Expr]
    fn: t.Callable[[t.Any, t.Any], str | None]
    # One line and one query, for the same readers as a function's.
    doc: str = ""
    example: str = ""


# Marks a parser-table entry to delete (see `TableDef`).
REMOVE: t.Final = object()


@dataclass(frozen=True)
class TableDef:
    """One entry in one of the parser's lookup tables (`PRIMARY_PARSERS`,
    `COLUMN_OPERATORS`, ...): set `key` to `value`, or delete it when `value`
    is `REMOVE`. The second escape hatch, for syntax keyed by a single token.
    """

    table: str
    key: t.Any
    value: t.Any


def summary(func: t.Any, doc: str | None = None) -> str:
    """`doc` if given, else the first line of the function's docstring."""
    if doc is not None:
        return doc
    text = (getattr(func, "__doc__", None) or "").strip()
    return text.splitlines()[0].strip() if text else ""
