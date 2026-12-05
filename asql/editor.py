"""What an editor needs to know about the language, read from the registry.

`vocabulary()` is the list of words a syntax highlighter or completer should
know. Two files are generated from it by `just vocabulary`: the playground's
word lists (`asql/playground/static/asql-vocabulary.js`) and the VS Code
extension's grammar (`vscode-extension/syntaxes/asql.tmLanguage.json`). A test
fails when either differs from what the registry says, so a function or step
added to the registry cannot be missed by an editor.
"""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

from asql.core import Registry

VOCABULARY_JS = Path(__file__).parent / "playground" / "static" / "asql-vocabulary.js"
VSCODE_GRAMMAR = (
    Path(__file__).parent.parent
    / "vscode-extension"
    / "syntaxes"
    / "asql.tmLanguage.json"
)
# Words of the expression grammar itself, which no step or operator registers.
_GRAMMAR_WORDS = (
    "and", "as", "asc", "between", "by", "case", "def", "desc", "else", "end",
    "ilike", "in", "is", "like", "not", "of", "on", "or", "otherwise", "over",
    "set", "then", "using", "when", "with",
)  # fmt: skip


def vocabulary(registry: Registry | None = None) -> dict[str, list[str]]:
    """Words by role: `keywords` (step and operator words) and `functions`
    (names and aliases), lowercase and sorted."""
    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    described = registry.describe()
    keywords: set[str] = set()
    for step in described["steps"]:
        keywords.update(step["keyword"].split())
    for operators in described["operators"].values():
        for operator in operators:
            keywords.update(operator["spelling"].split())
    functions: set[str] = set()
    for function in described["functions"]:
        functions.add(function["name"])
        functions.update(function["aliases"])
    return {"keywords": sorted(keywords), "functions": sorted(functions)}


def vocabulary_js(registry: Registry | None = None) -> str:
    """The vocabulary as the script the playground loads."""
    words: dict[str, t.Any] = vocabulary(registry)
    return (
        "// Generated from the ASQL registry by `just vocabulary`. Do not edit.\n"
        f"window.ASQL_VOCABULARY = {json.dumps(words, indent=2)};\n"
    )


def write_vocabulary_js() -> Path:
    """Regenerate the playground's vocabulary script."""
    VOCABULARY_JS.write_text(vocabulary_js())
    return VOCABULARY_JS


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
    functions = vocabulary(registry)["functions"]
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
                        "match": _words([*operators, *_GRAMMAR_WORDS]),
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
    return [write_vocabulary_js(), VSCODE_GRAMMAR]
