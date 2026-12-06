"""What an editor needs to know about the language, read from the registry.

`vocabulary()` is the list of words a syntax highlighter or completer should
know. Three files are generated from it by `just vocabulary`: the word lists
of the playground's highlighter and of the docs site's
(`asql/playground/static/asql-vocabulary.js`,
`docs/static/asql-vocabulary.js`) and the VS Code extension's grammar
(`vscode-extension/syntaxes/asql.tmLanguage.json`). A test fails when one
differs from what the registry says, so a function or step added to the
registry cannot be missed by an editor. The highlighters themselves
(`asql-mode.js`, `asql-lang.js`) hold no words.

Two lists here are written by hand, because no registration names their
words: `GRAMMAR_WORDS`, and SQL's own functions, which are the ones the
visual editor lists (`asql/ui-overlay.json`).
"""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

from asql.core import Registry

VOCABULARY_JS = Path(__file__).parent / "playground" / "static" / "asql-vocabulary.js"
DOCS_VOCABULARY_JS = (
    Path(__file__).parent.parent / "docs" / "static" / "asql-vocabulary.js"
)
VSCODE_GRAMMAR = (
    Path(__file__).parent.parent
    / "vscode-extension"
    / "syntaxes"
    / "asql.tmLanguage.json"
)
# Words of the grammar itself, which no step or operator registers: the
# source (`from`), expression syntax, and the words inside a step (`per x
# first by y`, `unpivot a into name, value`, `7 days ago`).
GRAMMAR_WORDS = (
    "ago", "and", "as", "asc", "between", "by", "case", "def", "desc", "else",
    "end", "first", "from", "ilike", "in", "into", "is", "last", "like", "not",
    "of", "on", "or", "otherwise", "over", "partition", "set", "then", "using",
    "values", "when", "with",
)  # fmt: skip


# Words of the grammar that are read together. A relative date (`7 days
# ago`) is one too, for each unit the syntax takes.
GRAMMAR_PHRASES = (
    "dense rank", "from now", "is not", "is not null", "is null", "not in",
    "stash as",
)  # fmt: skip


def _sql_functions() -> set[str]:
    """SQL's own functions and aggregates, as the visual editor lists them."""
    from asql.ui_schema import OVERLAY_PATH

    overlay = json.loads(OVERLAY_PATH.read_text())
    names: set[str] = set()
    for group in (overlay["aggregates"], *overlay["functions"].values()):
        for name, entry in group.items():
            names.update((name, *entry.get("aliases", [])))
    return names


def vocabulary(registry: Registry | None = None) -> dict[str, list[str]]:
    """Words by role, lowercase and sorted.

    From the registry: `keywords` (the words of steps and word operators),
    `functions` (names and aliases) and the `phrases` among the keywords
    (`group by`, `starts with`). The phrases also hold the grammar's own
    (`GRAMMAR_PHRASES`) and a relative date for each unit the syntax reads
    (`days ago`). Written by hand, less whatever the registry already
    names: `grammar` (`GRAMMAR_WORDS`) and `builtins` (SQL's own functions).
    """
    from asql.stdlib.syntax import TIME_UNITS

    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    described = registry.describe()
    spellings = [step["keyword"] for step in described["steps"]]
    for operators in described["operators"].values():
        spellings.extend(operator["spelling"] for operator in operators)
    keywords = {word for spelling in spellings for word in spelling.split()}
    functions: set[str] = set()
    for function in described["functions"]:
        functions.add(function["name"])
        functions.update(function["aliases"])
    return {
        "keywords": sorted(keywords),
        "phrases": sorted(
            {
                *(spelling for spelling in spellings if " " in spelling),
                *GRAMMAR_PHRASES,
                *(f"{unit} ago" for unit in TIME_UNITS),
            }
        ),
        "functions": sorted(functions),
        "grammar": sorted(set(GRAMMAR_WORDS) - keywords),
        "builtins": sorted(_sql_functions() - functions),
    }


def vocabulary_js(registry: Registry | None = None) -> str:
    """The vocabulary as the script the playground loads."""
    words: dict[str, t.Any] = vocabulary(registry)
    return (
        "// Generated from the ASQL registry by `just vocabulary`. Do not edit.\n"
        f"window.ASQL_VOCABULARY = {json.dumps(words, indent=2)};\n"
    )


def write_vocabulary_js() -> list[Path]:
    """Regenerate the vocabulary script of the playground and of the docs."""
    for path in (VOCABULARY_JS, DOCS_VOCABULARY_JS):
        path.write_text(vocabulary_js())
    return [VOCABULARY_JS, DOCS_VOCABULARY_JS]


def _words(words: t.Iterable[str]) -> str:
    """A case-insensitive whole-word alternation, longest first so `group by`
    is tried before `group`."""
    ordered = sorted(set(words), key=lambda word: (-len(word), word))
    spaced = [r"\s+".join(part for part in word.split()) for word in ordered]
    return r"(?i)\b(" + "|".join(spaced) + r")\b"


def vscode_grammar(registry: Registry | None = None) -> dict[str, t.Any]:
    """The TextMate grammar the VS Code extension highlights with."""
    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    described = registry.describe()
    # `from` opens a pipeline; it is the source, so no step registers it.
    steps = ["from"] + [
        step["keyword"]
        for step in described["steps"]
        if step["keyword"].replace(" ", "").isalpha()
    ]
    operators = [
        operator["spelling"]
        for position in described["operators"].values()
        for operator in position
    ]
    words = vocabulary(registry)
    # The steps pattern is tried first: a word it takes (`left`, `rank`)
    # could never match as a function.
    taken = {step.lower() for step in steps}
    functions = [
        name for name in (*words["functions"], *words["builtins"]) if name not in taken
    ]
    return {
        "$schema": "https://raw.githubusercontent.com/martinring/tmlanguage/master/tmlanguage.json",
        "$comment": "Generated from the ASQL registry by `just vocabulary`. Do not edit.",
        "name": "ASQL",
        "scopeName": "source.asql",
        "patterns": [
            {"include": "#comments"},
            {"include": "#strings"},
            {"include": "#literals"},
            {"include": "#steps"},
            {"include": "#functions"},
            {"include": "#words"},
            {"include": "#symbols"},
        ],
        "repository": {
            "comments": {
                "patterns": [
                    {"name": "comment.line.double-dash.asql", "match": "--.*$"},
                    {
                        "name": "comment.block.asql",
                        "begin": r"/\*",
                        "end": r"\*/",
                    },
                ]
            },
            "strings": {
                "patterns": [
                    {
                        "name": "string.quoted.single.asql",
                        "begin": "'",
                        "end": "'",
                        "patterns": [
                            {"name": "constant.character.escape.asql", "match": "''"}
                        ],
                    },
                    {"name": "string.quoted.double.asql", "begin": '"', "end": '"'},
                    {"name": "variable.other.quoted.asql", "begin": "`", "end": "`"},
                ]
            },
            "literals": {
                "patterns": [
                    {
                        "name": "constant.other.date.asql",
                        "match": r"@\d{4}-\d{2}-\d{2}(T[0-9:.]+)?",
                    },
                    {
                        "name": "constant.numeric.asql",
                        "match": r"\b\d+(\.\d+)?\b",
                    },
                    {
                        "name": "constant.language.asql",
                        "match": r"(?i)\b(true|false|null)\b",
                    },
                ]
            },
            "steps": {
                "patterns": [{"name": "keyword.control.asql", "match": _words(steps)}]
            },
            "functions": {
                "patterns": [
                    {
                        "match": _words(functions) + r"(?=\s*\()",
                        "name": "support.function.asql",
                    }
                ]
            },
            "words": {
                "patterns": [
                    {
                        "name": "keyword.operator.word.asql",
                        "match": _words([*operators, *GRAMMAR_WORDS]),
                    }
                ]
            },
            "symbols": {
                "patterns": [
                    {"name": "keyword.operator.pipeline.asql", "match": r"\|"},
                    {
                        "name": "keyword.operator.join.asql",
                        "match": r"\?&\?|&\?|\?&|&",
                    },
                    {"name": "constant.numeric.count-shorthand.asql", "match": "#"},
                    {
                        "name": "keyword.operator.comparison.asql",
                        "match": "==|!=|<=>|<=|>=|<|>|=",
                    },
                    {
                        "name": "keyword.operator.arithmetic.asql",
                        "match": r"[+\-*/%]",
                    },
                ]
            },
        },
    }


def vscode_grammar_json(registry: Registry | None = None) -> str:
    return json.dumps(vscode_grammar(registry), indent=2) + "\n"


def write_editor_files() -> list[Path]:
    """Regenerate every editor file that follows the registry."""
    VSCODE_GRAMMAR.write_text(vscode_grammar_json())
    return [*write_vocabulary_js(), VSCODE_GRAMMAR]
