"""The ASQL skill: what an AI agent reads before it writes a query.

Five pages, rendered from `templates/` against a registry:

- `asql`: the core page (pipeline shape, the steps most queries use, the
  operators, the shorthand rule, `def`, the CLI, how to read a diagnostic),
  with one line for each thing the other pages hold. Kept to 1-2k tokens.
- `patterns`: worked examples of what takes more than one step.
- `steps`: every step with an example.
- `functions`: every function with its forms and an example.
- `diagnostics`: every error and warning code with its fix.

The prose is hand-written in the templates; names, one-line descriptions and
examples come from the registry (`doc=` / `example=` on each registration). A
template names what it places (`steps("where", ...)`), and a name the registry
no longer has fails the render.

`asql skill` renders against the live registry, so the functions, steps and
definitions of plugins given with `--plugin` are on the page. The copies under
`asql/skills/asql/` are the standard language's, committed so they can be read
without running anything; `just skills` rewrites them and a test fails when
they are stale. `stub/SKILL.md` is the short pointer `asql init skills`
installs into a project: it says to run `asql skill`, so nothing installed
goes out of date.
"""

from __future__ import annotations

import functools
import re
import textwrap
import typing as t
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

if t.TYPE_CHECKING:
    from asql.core import Registry

SKILLS_DIR = Path(__file__).parent
TEMPLATES_DIR = SKILLS_DIR / "templates"
# The committed render of the standard language.
GENERATED_DIR = SKILLS_DIR / "asql"
STUB = SKILLS_DIR / "stub" / "SKILL.md"

# page name → (file under GENERATED_DIR, what it holds)
PAGES: dict[str, tuple[str, str]] = {
    "asql": (
        "SKILL.md",
        "the language on one page: steps, operators, shorthand, def, the CLI",
    ),
    "patterns": (
        "patterns.md",
        "worked examples: windows after group by, spine, pivot, subqueries, "
        "set operations, fan-out",
    ),
    "steps": ("steps.md", "every step, with an example"),
    "functions": ("functions.md", "every function, with its forms and an example"),
    "diagnostics": ("diagnostics.md", "every error and warning code, with its fix"),
}


# The targets the pages speak for. An example one of them refuses is marked
# on the page with the target and the error's code.
TARGETS = ("duckdb", "postgres", "bigquery", "snowflake")


def target_notes(example: str, plugins: t.Sequence[t.Any] = ()) -> dict[str, str]:
    """target → the code of the error (or its first line), for each of
    `TARGETS` that does not compile `example`."""
    return dict(_target_notes(example, tuple(plugins)))


@functools.cache
def _target_notes(
    example: str, plugins: tuple[t.Any, ...]
) -> tuple[tuple[str, str], ...]:
    import sqlglot.errors

    import asql
    from asql.core.settings import SettingError
    from asql.errors import ASQLError

    notes = []
    for target in TARGETS if example.strip() else ():
        try:
            asql.compile(example, write=target, plugins=plugins)
        except (ASQLError, sqlglot.errors.SqlglotError, SettingError) as error:
            code = getattr(error, "code", None)
            notes.append((target, code or "does not compile"))
    return tuple(notes)


class SkillError(LookupError):
    """A template names something the registry does not have."""


class StubEdited(Exception):
    """The pointer skill is already installed and someone changed it."""


def render(name: str = "asql", registry: Registry | None = None) -> str:
    """The page `name` as Markdown, for `registry` (default: the standard
    language)."""
    from asql.stdlib import REGISTRY

    if name not in PAGES:
        raise SkillError(f"no skill page named {name!r}; there are: {', '.join(PAGES)}")
    page = _Page(registry or REGISTRY, REGISTRY)
    environment = Environment(  # noqa: S701 - Markdown for a reader, not HTML
        loader=FileSystemLoader(TEMPLATES_DIR),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.globals.update(page.helpers())
    text = environment.get_template(f"{PAGES[name][0]}.j2").render()
    # A helper that had nothing to add leaves a run of blank lines.
    return re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"


def body(name: str = "asql", registry: Registry | None = None) -> str:
    """`render` without the YAML front matter, for a page of a site."""
    text = render(name, registry)
    if text.startswith("---\n"):
        text = text.split("\n---\n", 1)[1]
    return text.lstrip("\n")


def reference_table(
    kind: str, which: str = "", registry: Registry | None = None
) -> str:
    """A Markdown table of everything of one kind in the registry, with
    examples: `functions`, `steps`, or `operators` (`which`: `infix`, `prefix`
    or both). The docs site's reference pages are filled in with these."""
    from asql.stdlib import REGISTRY

    page = _Page(registry or REGISTRY, REGISTRY)
    if kind == "functions" and not which:
        return page.other_functions()
    if kind == "steps" and not which:
        return page.steps_table(*page.steps, examples=True)
    if kind == "operators" and which in ("", "infix", "prefix"):
        return page.operators_table(which, examples=True)
    raise SkillError(f"no reference table for {' '.join((kind, which)).strip()!r}")


def write_skill_files() -> list[Path]:
    """Rewrite the committed pages (`just skills`)."""
    written = []
    for name, (filename, _) in PAGES.items():
        path = GENERATED_DIR / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render(name), encoding="utf-8")
        written.append(path)
    return written


def install_stub(directory: str | Path = ".claude/skills", force: bool = False) -> Path:
    """Write the pointer skill to `<directory>/asql/SKILL.md`.

    A file already there with other content is left alone unless `force`
    (`StubEdited`). A path that cannot be written is an `OSError`.
    """
    stub = STUB.read_text(encoding="utf-8")
    path = Path(directory) / "asql" / "SKILL.md"
    if path.is_file() and path.read_bytes() != stub.encode() and not force:
        raise StubEdited(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stub, encoding="utf-8")
    return path


def approximate_tokens(text: str) -> int:
    """About four characters a token: close enough to keep a page in budget."""
    return len(text) // 4


# -- what the templates call ------------------------------------------------------


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _code(text: str) -> str:
    return f"`{_cell(text)}`" if text else ""


def _setting_value(value: t.Any) -> str:
    """A setting's default as it is written after `SET name =`."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f"'{value}'"
    return "null" if value is None else str(value)


def _table(header: tuple[str, ...], rows: t.Iterable[tuple[str, ...]]) -> str:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]
    return "\n".join(lines)


class _Page:
    """One render: the registry's entries, and which of them the template
    has placed so far (so `other_...()` can list the rest)."""

    def __init__(self, registry: Registry, standard: Registry) -> None:
        self.registry = registry
        described = registry.describe()
        self.functions: dict[str, dict[str, t.Any]] = {
            f["name"]: f for f in described["functions"]
        }
        self.names = {
            alias: f["name"] for f in described["functions"] for alias in f["aliases"]
        } | {name: name for name in self.functions}
        self.steps: dict[str, dict[str, str]] = {
            s["keyword"]: s for s in described["steps"]
        }
        self.operators: list[dict[str, str]] = [
            {**operator, "position": position}
            for position in ("infix", "prefix")
            for operator in described["operators"][position]
        ]
        self.placed_functions: set[str] = set()
        self.placed_steps: set[str] = set()

        from asql.core import Registry as _Registry

        extra = [p for p in registry.plugins if p not in standard.plugins]
        self.extra = _Registry(extra) if extra else None
        self.extra_plugins = tuple(extra)

    def _doc(self, entry: dict[str, t.Any]) -> str:
        """The one-line description, and which target refuses the example."""
        notes = _target_notes(entry["example"], self.extra_plugins)
        refused = "; ".join(f"{target}: `{code}`" for target, code in notes)
        return _cell(entry["doc"]) + (f" ({refused})" if refused else "")

    def helpers(self) -> dict[str, t.Any]:
        return {
            "steps": self.steps_table,
            "step_names": self.step_names,
            "other_steps": self.other_steps,
            "operators": self.operators_table,
            "operator_forms": self.operator_forms,
            "names": self.function_names,
            "functions": self.functions_table,
            "other_functions": self.other_functions,
            "diagnostics": self.diagnostics,
            "plugins": self.plugins,
        }

    # steps

    def steps_table(self, *keywords: str, examples: bool = False) -> str:
        """`| step | what it does |` for the named steps, in that order."""
        for keyword in keywords:
            if keyword not in self.steps:
                raise SkillError(
                    f"the template names step {keyword!r}; none is registered"
                )
        self.placed_steps.update(keywords)
        if examples:
            rows = [
                (*row, _code(self.steps[keyword]["example"]))
                for keyword, row in zip(
                    keywords, self._step_rows(keywords), strict=True
                )
            ]
            return _table(("Step", "What it does", "Example"), rows)
        return _table(("Step", "What it does"), self._step_rows(keywords))

    def step_names(self, *keywords: str) -> str:
        """The step keywords as inline code, checked against the registry."""
        for keyword in keywords:
            if keyword not in self.steps:
                raise SkillError(
                    f"the template names step {keyword!r}; none is registered"
                )
        self.placed_steps.update(keywords)
        return ", ".join(f"`{keyword}`" for keyword in keywords)

    def other_steps(self, examples: bool = False) -> str:
        """The steps no `steps(...)` or `step_names(...)` call has placed, or
        nothing."""
        rest = [k for k in self.steps if k not in self.placed_steps]
        if not rest:
            return ""
        return self.steps_table(*rest, examples=examples)

    def _step_rows(self, keywords: t.Iterable[str]) -> list[tuple[str, str]]:
        return [(_code(k), self._doc(self.steps[k])) for k in keywords]

    # operators

    def operators_table(self, position: str = "", examples: bool = False) -> str:
        """Every word operator (or those at one position), as it is written."""
        rows = [
            (
                _code(
                    f"a {op['spelling']} b"
                    if op["position"] == "infix"
                    else f"{op['spelling']} a"
                ),
                self._doc(op),
                *([_code(op["example"])] if examples else []),
            )
            for op in self.operators
            if position in ("", op["position"])
        ]
        header = ("Operator", "What it does", *(["Example"] if examples else []))
        return _table(header, rows)

    def operator_forms(self, position: str) -> str:
        """Every word operator at one position as it is written, on one
        line: `a contains b`, `a starts with b`, ..."""
        return ", ".join(
            _code(
                f"a {op['spelling']} b"
                if position == "infix"
                else f"{op['spelling']} a"
            )
            for op in self.operators
            if op["position"] == position
        )

    # functions

    def _function(self, name: str) -> dict[str, t.Any]:
        canonical = self.names.get(name)
        if canonical is None:
            raise SkillError(
                f"the template names function {name!r}; none is registered"
            )
        return self.functions[canonical]

    def function_names(self, *names: str) -> str:
        """The names as inline code, checked against the registry."""
        for name in names:
            self._function(name)
        return ", ".join(f"`{name}`" for name in names)

    def functions_table(self, *names: str) -> str:
        """Name, other spellings, description and example for the named
        functions, in that order."""
        functions = [self._function(name) for name in names]
        self.placed_functions.update(f["name"] for f in functions)
        return self._functions_table(functions)

    def other_functions(self) -> str:
        """The functions no `functions(...)` call has placed, or nothing."""
        rest = [f for n, f in self.functions.items() if n not in self.placed_functions]
        self.placed_functions.update(f["name"] for f in rest)
        return self._functions_table(rest) if rest else ""

    def _functions_table(self, functions: t.Iterable[dict[str, t.Any]]) -> str:
        rows = []
        for function in functions:
            name = function["name"]
            spellings = [f"`{alias}`" for alias in function["aliases"]]
            if function["natural"]:
                spellings.append(f"`{name} x`")
            if function["spoken"]:
                spellings.append(f"`{name.replace('_', ' ')} x`")
            if function["natural"] or function["spoken"]:
                spellings.append(f"`{name}_x`")
            rows.append(
                (
                    _code(name),
                    ", ".join(spellings),
                    self._doc(function),
                    _code(function["example"]),
                )
            )
        return _table(("Function", "Also written", "What it does", "Example"), rows)

    # diagnostics

    def diagnostics(self, level: str) -> str:
        """Every declared code of `level`: what it means and the fix."""
        blocks = []
        for code, declared in sorted(self.registry.diagnostics.items()):
            if declared.level != level:
                continue
            block = [f"### {code}", "", f"{declared.title}. {declared.doc}".strip()]
            block += ["", f"- Message: {declared.message}"]
            if declared.fix:
                block.append(f"- Fix: {declared.fix}")
            blocks.append("\n".join(block))
        return "\n\n".join(blocks) if blocks else f"No {level} has a code yet."

    # plugins

    def plugins(self) -> str:
        """What the plugins beyond the standard language add, or nothing."""
        if self.extra is None:
            return ""
        described = self.extra.describe()
        parts = [
            "## From the plugins loaded here",
            "",
            "Added by "
            + ", ".join(f"`{name}`" for name in described["plugins"])
            + ". These exist only when the same plugins are given to "
            "`asql compile` and `asql check` with `--plugin`.",
        ]
        if described["functions"]:
            parts += ["", self._functions_table(described["functions"])]
        if described["steps"]:
            rows = [
                (_code(s["keyword"]), self._doc(s), _code(s["example"]))
                for s in described["steps"]
            ]
            parts += ["", _table(("Step", "What it does", "Example"), rows)]
        operators = [
            (
                _code(
                    f"a {o['spelling']} b"
                    if position == "infix"
                    else f"{o['spelling']} a"
                ),
                self._doc(o),
                _code(o["example"]),
            )
            for position in ("infix", "prefix")
            for o in described["operators"][position]
        ]
        if operators:
            parts += ["", _table(("Operator", "What it does", "Example"), operators)]
        # Syntax that is neither a function, a step nor an operator, and how
        # nodes are printed back: only what the plugin said about them.
        other = [
            (_cell(entry["doc"]), _code(entry["example"]) if entry["example"] else "")
            for entry in (*described["syntax"], *described["spellings"])
            if entry["doc"] or entry["example"]
        ]
        if other:
            parts += ["", _table(("Other syntax", "Example"), other)]
        settings = [
            (
                _code(name),
                _code(_setting_value(setting["default"])),
                _cell(
                    setting["doc"]
                    + (
                        " One of: "
                        + ", ".join(f"`{choice}`" for choice in setting["choices"])
                        + "."
                        if setting["choices"]
                        else ""
                    )
                ).strip(),
                _code(setting["example"]) if setting["example"] else "",
            )
            for name, setting in sorted(described["settings"].items())
        ]
        if settings:
            parts += [
                "",
                _table(("Setting", "Default", "What it does", "Example"), settings),
            ]
        for _, source in self.extra.definitions():
            parts += ["", "```asql", textwrap.dedent(source).strip(), "```"]
        if described["diagnostics"]:
            parts += [
                "",
                "Codes: "
                + ", ".join(f"`{code}`" for code in described["diagnostics"])
                + " (see `asql skill diagnostics`).",
            ]
        return "\n".join(parts)
