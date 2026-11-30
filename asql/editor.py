"""What an editor needs to know about the language, read from the registry.

`vocabulary()` is the list of words a syntax highlighter or completer should
know. The playground's copy (`asql/playground/static/asql-vocabulary.js`) is
generated from it by `just vocabulary`, and a test fails when the two differ,
so a function or step added to the registry cannot be missed by the editor.
"""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

from asql.core import Registry

VOCABULARY_JS = Path(__file__).parent / "playground" / "static" / "asql-vocabulary.js"


def vocabulary(registry: Registry | None = None) -> dict[str, list[str]]:
    """Words by role: `keywords` (step and operator words) and `functions`
    (names and aliases), lowercase and sorted."""
    if registry is None:
        from asql.stdlib import REGISTRY

        registry = REGISTRY
    described = registry.describe()
    keywords: set[str] = set()
    for step in described["steps"]:
        keywords.update(step.split())
    for spellings in described["operators"].values():
        for spelling in spellings:
            keywords.update(spelling.split())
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
