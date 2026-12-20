"""MkDocs hook: publish the Markdown an AI agent reads instead of the HTML.

Two things are written into the built site:

- a Markdown twin beside every page (`syntax/pipe.md` next to
  `syntax/pipe.html`), so the address of a page with `.md` for `.html` is its
  source, and the relative links between pages keep working;
- `llms-full.txt`, every page of the nav in nav order, each under a
  `source:` line with its address, for an agent that wants the whole site in
  one fetch. The short, hand-written index is
  `docs/llms.txt`, which MkDocs copies as it is.

The Markdown is the page's source with the generated parts filled in
(`<!-- asql:... -->` markers, by `docs/macros.py`) and with ` ```asql-play `
fences turned into ` ```asql `: the first is a docs-site convention for a
runnable example, which no other reader knows.

Listed under `hooks:` in `mkdocs.yml`; needs nothing beyond MkDocs.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

from mkdocs.plugins import event_priority

_PLAY_FENCE = re.compile(r"^([ \t]*`{3,})asql-play\b", re.MULTILINE)

# src_uri → markdown; filled per page, written once the build is done.
_PAGES: dict[str, str] = {}
_NAV: list[str] = []
_macros: Any = None


def _docs_macros(config: Any) -> Any:
    """`docs/macros.py`, which owns the `<!-- asql:... -->` markers."""
    global _macros
    if _macros is None:
        path = Path(config["docs_dir"]) / "macros.py"
        spec = importlib.util.spec_from_file_location("asql_docs_macros", path)
        assert spec is not None and spec.loader is not None
        _macros = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_macros)
    return _macros


def agent_markdown(markdown: str, macros: Any) -> str:
    """A page's source as an agent should read it."""
    return _PLAY_FENCE.sub(r"\1asql", macros.expand_markers(markdown)).strip() + "\n"


def on_pre_build(*, config: Any, **_: Any) -> None:
    _PAGES.clear()
    _NAV.clear()


def on_nav(nav: Any, *, config: Any, files: Any, **_: Any) -> None:
    _NAV.extend(page.file.src_uri for page in nav.pages)


# Before the macros plugin, which turns the runnable examples into HTML.
@event_priority(100)
def on_page_markdown(markdown: str, *, page: Any, config: Any, **_: Any) -> None:
    _PAGES[page.file.src_uri] = agent_markdown(markdown, _docs_macros(config))


def on_post_build(*, config: Any, **_: Any) -> None:
    site_dir = Path(config["site_dir"])
    site_url = (config["site_url"] or "").rstrip("/")
    for src_uri, markdown in _PAGES.items():
        twin = site_dir / src_uri
        twin.parent.mkdir(parents=True, exist_ok=True)
        twin.write_text(markdown, encoding="utf-8")

    blocks = []
    for src_uri in dict.fromkeys(_NAV):
        if src_uri not in _PAGES:
            # `mkdocs serve --dirty` re-renders only the pages that changed.
            continue
        # Each page is introduced by where its own Markdown is served.
        blocks.append(f"---\nsource: {site_url}/{src_uri}\n---\n\n{_PAGES[src_uri]}")
    (site_dir / "llms-full.txt").write_text("\n".join(blocks), encoding="utf-8")
