"""The plugin guide's examples run, and every step they declare works.

Each ```python block of `docs/learn-more/plugins.md` is executed, in order,
in one namespace, as a reader following the page would; a block that
registers something does it on a new `mine`, since the page declares some
steps more than once, each a way to write the one before. After a block,
every step it declared is used in a query, which is compiled, written back as ASQL and
through the visual JSON (`asql.testing.check_plugin`).
"""

from __future__ import annotations

import re
import typing as t
from pathlib import Path

import pytest
from sqlglot import exp

import asql
from asql import Plugin
from asql.testing import check_plugin

PAGE = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
# A query for each step the page declares.
USES = {
    "top": "from orders top 5 by revenue",
    "keep": "from orders keep amount > 1",
    "score": "from orders score by points",
    "tail": "from orders tail 5",
    "recent": "from orders recent 7",
    "newest": "from orders newest 3 by created_at",
    "only": "from orders only amount > 1",
}
# For a step the page gives another language's words: one of them in a
# query, and the fix it is refused with.
FOREIGN = {"tail": ("from orders last 5", "Write `tail` in place of `last`.")}


def test_the_examples_of_the_plugin_guide_run() -> None:
    blocks = re.findall(r"```python\n(.*?)```", PAGE.read_text(), re.S)
    assert len(blocks) > 20
    names: dict[str, t.Any] = {"asql": asql, "exp": exp, "query": "from orders"}
    used: set[str] = set()
    foreign: set[str] = set()
    for block in blocks:
        declared = {word.lower() for word in re.findall(r'step\(\s*"(\w+)"', block)}
        if re.search(r"^@?mine\.\w+", block, re.M):
            names["mine"] = Plugin("mine")
        exec(block, names)  # noqa: S102
        for keyword in sorted(declared):
            assert keyword in USES, f"no query in USES for `{keyword}`"
            check_plugin(names["mine"], [USES[keyword]])
            used.add(keyword)
            if keyword in FOREIGN and "foreign=" in block:
                query, fix = FOREIGN[keyword]
                with pytest.raises(asql.errors.ASQLError) as refused:
                    asql.compile(query, plugins=[names["mine"]])
                assert refused.value.code == "ERR-FOREIGN-STEP"
                assert refused.value.diagnostic is not None
                assert refused.value.diagnostic.fix == fix
                foreign.add(keyword)
    assert used == set(USES)
    assert foreign == set(FOREIGN)
