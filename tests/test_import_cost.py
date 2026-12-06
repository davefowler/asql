"""What `import asql` and a first compile load, checked by module name (not
by wall clock: `scripts/benchmark.py` has the timings)."""

from __future__ import annotations

import subprocess
import sys

import pytest


def _modules_after(code: str) -> set[str]:
    out = subprocess.run(
        [sys.executable, "-c", f"{code}\nimport sys\nprint(*sorted(sys.modules))"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return set(out.split())


def test_import_does_not_load_inflect():
    # ~600 ms of a ~700 ms import, used only to match table names to keys.
    loaded = _modules_after(
        "import asql\nasql.transpile('from users where active', write='postgres')"
    )
    assert "inflect" not in loaded


@pytest.mark.parametrize(
    "word",
    [
        "users",
        "user",
        "categories",
        "category",
        "people",
        "person",
        "addresses",
        "status",
        "order_items",
        "companies",
        "data",
    ],
)
def test_inflection_is_what_the_inflect_library_gives(word):
    import inflect

    from asql.schema import pluralize, singularize
    from asql.stdlib.rewrites.join_inference import _singularize

    engine = inflect.engine()
    assert singularize(word) == (engine.singular_noun(word) or word)
    assert pluralize(word) == (engine.plural(word) or word + "s")
    assert _singularize(word.upper()) == (engine.singular_noun(word) or word)
