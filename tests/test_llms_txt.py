"""What the docs site publishes for AI agents: `llms.txt`, `llms-full.txt`
and a Markdown twin of every page (`scripts/mkdocs_agent_markdown.py`)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from asql import skills

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
LLMS_TXT = DOCS / "llms.txt"
SITE_URL = "https://analyticsql.com/"
_LINK = re.compile(r"\[[^\]]+\]\((https?://[^)\s]+)\)")
# Written by the build, so there is no source page to find.
_GENERATED = {"llms-full.txt"}
# A fence only the docs site understands (prose may still mention it).
_PLAY_FENCE = re.compile(r"^\s*```asql-play", re.MULTILINE)


def _config() -> dict:
    # The config has !!python/name tags for the Markdown extensions.
    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("tag:yaml.org,2002:python/", lambda *_: None)
    return yaml.load((ROOT / "mkdocs.yml").read_text(), Loader=Loader)  # noqa: S506


def _nav_pages(nav: list) -> list[str]:
    pages: list[str] = []
    for item in nav:
        value = next(iter(item.values())) if isinstance(item, dict) else item
        pages.extend(_nav_pages(value) if isinstance(value, list) else [value])
    return pages


NAV = _nav_pages(_config()["nav"])
SITE_LINKS = [
    url for url in _LINK.findall(LLMS_TXT.read_text()) if url.startswith(SITE_URL)
]


class TestLlmsTxt:
    def test_starts_with_the_install_command_and_the_cheat_sheet(self):
        title, blank, *rest = LLMS_TXT.read_text().splitlines()
        assert title.startswith("# ASQL")
        assert blank == ""
        opening = "\n".join(rest[:4])
        assert "install git+https://github.com/davefowler/asql" in opening
        assert "asql skill" in opening
        assert _LINK.findall(LLMS_TXT.read_text())[0] == (
            f"{SITE_URL}reference/cheatsheet.md"
        )

    def test_is_short(self):
        assert len(LLMS_TXT.read_text().split()) < 600

    def test_links_to_pages(self):
        assert len(SITE_LINKS) >= 10

    @pytest.mark.parametrize("url", SITE_LINKS)
    def test_link_resolves_to_a_source_page(self, url):
        path = url.removeprefix(SITE_URL)
        if path in _GENERATED:
            return
        assert path.endswith(".md"), "link the Markdown twin, which an agent can read"
        assert (DOCS / path).is_file(), f"{path} is not a page under docs/"
        assert path in NAV, f"{path} is not in the nav, so it may not be maintained"


def test_cheat_sheet_page_holds_only_the_marker():
    source = (DOCS / "reference" / "cheatsheet.md").read_text()
    assert "<!-- asql:skill asql -->" in source
    assert "| `where` |" not in source, "the steps come from the skill, at build time"
    assert "reference/cheatsheet.md" in NAV


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    pytest.importorskip("mkdocs")
    out = tmp_path_factory.mktemp("site")
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--quiet", "-d", str(out)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return out


class TestBuiltSite:
    def test_llms_txt_is_published(self, site):
        assert (site / "llms.txt").read_text() == LLMS_TXT.read_text()

    def test_every_nav_page_has_a_markdown_twin_beside_its_html(self, site):
        for page in NAV:
            assert (site / page).is_file(), page
            assert (site / page).with_suffix(".html").is_file(), page

    def test_twins_are_markdown_an_agent_can_read(self, site):
        twin = (site / "syntax" / "pipe.md").read_text()
        assert twin.startswith("# Pipe Syntax")
        assert "```asql\nfrom users\n```" in twin
        for page in NAV:
            text = (site / page).read_text()
            assert not _PLAY_FENCE.search(text), page

    def test_cheat_sheet_twin_is_the_core_skill(self, site):
        twin = (site / "reference" / "cheatsheet.md").read_text()
        steps = skills.body("asql").split("## Steps")[1]
        assert steps in twin
        assert "asql:skill" not in twin
        html = (site / "reference" / "cheatsheet.html").read_text()
        assert "deduplicate" in html

    def test_generated_reference_is_expanded_in_twins(self, site):
        errors = (site / "reference" / "errors.md").read_text()
        assert "asql:diagnostics" not in errors
        assert "ERR-FANOUT-UNPROTECTED" in errors

    def test_llms_full_has_every_nav_page_in_nav_order(self, site):
        full = (site / "llms-full.txt").read_text()
        assert not _PLAY_FENCE.search(full)
        positions = [full.index(f"source: {SITE_URL}{page}\n") for page in NAV]
        assert positions == sorted(positions)
        assert "# Pipe Syntax" in full
        assert skills.body("asql").split("## Steps")[1] in full
