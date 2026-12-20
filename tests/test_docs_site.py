"""What the docs site gives a search engine or an answer engine: a
description per page, `robots.txt` and the sitemap, the tags in each page's
`<head>` (`overrides/main.html`), and the one sentence that says what ASQL is
wherever it is introduced."""

from __future__ import annotations

import html
import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

from tests.conftest import DOCS, ROOT, SITE_URL, docs_nav, mkdocs_config

NAV = docs_nav()
# Search results show about 160 characters; under 50 says too little.
DESCRIPTION_LENGTH = range(50, 201)
# llms-full.txt is every nav page in one file, for one fetch. Past this it is
# no longer one fetch for most readers: split it or trim the nav.
LLMS_FULL_MAX_BYTES = 800_000

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_JSON_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL)


def _meta(page: str) -> dict[str, object]:
    match = _FRONT_MATTER.match((DOCS / page).read_text(encoding="utf-8"))
    return yaml.safe_load(match.group(1)) if match else {}


def _description(page: str) -> str:
    return str(_meta(page).get("description", ""))


def _html(site: Path, page: str) -> str:
    return (site / page).with_suffix(".html").read_text(encoding="utf-8")


def _url(page: str, suffix: str) -> str:
    return SITE_URL + str(Path(page).with_suffix(suffix))


def _tags(text: str, name: str) -> list[str]:
    """The `content` of every `<meta>` named (or with the property) `name`."""
    pattern = rf'<meta (?:name|property)="{re.escape(name)}" content="([^"]*)">'
    return [html.unescape(content) for content in re.findall(pattern, text)]


class TestPageDescriptions:
    @pytest.mark.parametrize("page", NAV)
    def test_every_nav_page_has_one(self, page):
        description = _description(page)
        assert description, f"{page} needs `description:` in its front matter"
        assert len(description) in DESCRIPTION_LENGTH, len(description)
        assert description.endswith("."), "one or two sentences"
        assert "\n" not in description

    def test_no_two_pages_share_one(self):
        descriptions = [_description(page) for page in NAV]
        assert len(set(descriptions)) == len(descriptions)

    def test_none_is_the_site_description(self):
        site_wide = mkdocs_config()["site_description"]
        assert site_wide not in [_description(page) for page in NAV]

    @pytest.mark.parametrize("page", NAV)
    def test_it_is_the_meta_description_of_the_built_page(self, site, page):
        assert _tags(_html(site, page), "description") == [_description(page)]


class TestHead:
    @pytest.mark.parametrize("page", NAV)
    def test_canonical_address_and_markdown_twin(self, site, page):
        text = _html(site, page)
        assert f'<link rel="canonical" href="{_url(page, ".html")}">' in text
        twin = f'<link rel="alternate" type="text/markdown" href="{SITE_URL}{page}">'
        assert twin in text
        assert (site / page).is_file(), "the twin the page points at is published"

    @pytest.mark.parametrize("page", NAV)
    def test_open_graph_and_twitter_tags(self, site, page):
        text = _html(site, page)
        assert _tags(text, "og:url") == [_url(page, ".html")]
        assert _tags(text, "og:description") == [_description(page)]
        assert _tags(text, "twitter:description") == [_description(page)]
        assert _tags(text, "twitter:card") == ["summary"]
        assert _tags(text, "og:site_name") == [mkdocs_config()["site_name"]]
        (title,) = _tags(text, "og:title")
        assert title and _tags(text, "twitter:title") == [title]

    @pytest.mark.parametrize("page", NAV)
    def test_structured_data(self, site, page):
        (block,) = _JSON_LD.findall(_html(site, page))
        data = json.loads(block)
        assert data["@context"] == "https://schema.org"
        assert data["url"] == _url(page, ".html")
        assert data["description"] == _description(page)
        if page == "index.md":
            assert data["@type"] == "SoftwareApplication"
            assert data["name"] == "ASQL"
            assert data["license"].endswith("Apache-2.0")
        else:
            assert data["@type"] == "TechArticle"
            assert data["headline"]

    def test_the_404_page_builds_without_a_page(self, site):
        text = (site / "404.html").read_text(encoding="utf-8")
        assert "text/markdown" not in text
        assert not _JSON_LD.findall(text)


class TestCrawlers:
    def test_robots_txt_allows_everything_and_names_the_sitemap(self, site):
        robots = (DOCS / "robots.txt").read_text()
        assert (site / "robots.txt").read_text() == robots
        lines = [line.strip() for line in robots.splitlines()]
        assert "User-agent: *" in lines
        assert "Allow: /" in lines
        assert not [line for line in lines if line.startswith("Disallow: /")]
        assert f"Sitemap: {SITE_URL}sitemap.xml" in lines

    def test_sitemap_lists_each_nav_page_once_as_html(self, site):
        locs = re.findall(r"<loc>([^<]+)</loc>", (site / "sitemap.xml").read_text())
        assert sorted(locs) == sorted(_url(page, ".html") for page in NAV)

    def test_every_response_names_llms_txt_in_a_link_header(self):
        config = tomllib.loads((ROOT / "netlify.toml").read_text())
        (everything,) = [h for h in config["headers"] if h["for"] == "/*"]
        assert everything["values"]["Link"].startswith("</llms.txt>; rel=")
        assert (DOCS / "llms.txt").is_file()

    def test_llms_full_stays_one_fetch(self, site):
        size = (site / "llms-full.txt").stat().st_size
        assert size < LLMS_FULL_MAX_BYTES, (
            f"llms-full.txt is {size:,} bytes; the limit is {LLMS_FULL_MAX_BYTES:,}"
        )


def _project() -> dict[str, object]:
    project: dict[str, object] = tomllib.loads((ROOT / "pyproject.toml").read_text())[
        "project"
    ]
    return project


# Where ASQL is introduced to someone who has not met it. Each says the same
# thing, in the grammar of its place.
INTRODUCTIONS = {
    "mkdocs.yml site_description": lambda: mkdocs_config()["site_description"],
    "pyproject.toml description": lambda: _project()["description"],
    "README.md": lambda: (ROOT / "README.md").read_text(),
    "docs/llms.txt": lambda: (DOCS / "llms.txt").read_text(),
    "docs/index.md": lambda: (DOCS / "index.md").read_text(),
}
POSITIONING = (
    "a language for analysts, readable top to bottom, for analytics and "
    "transformation queries, that compiles to plain SQL"
)
_FOR_AI = re.compile(
    r"\b(AI|LLM|agent)[- ](native|first)\b"
    r"|\b(language|SQL|syntax|dialect) (designed |built |made )?for (AI|LLMs?|agents)\b",
    re.IGNORECASE,
)


class TestPositioning:
    @pytest.mark.parametrize("place", INTRODUCTIONS)
    def test_the_same_sentence_everywhere(self, place):
        text = " ".join(str(INTRODUCTIONS[place]()).split())
        assert POSITIONING in text

    @pytest.mark.parametrize("place", INTRODUCTIONS)
    def test_asql_is_not_called_a_language_for_ai(self, place):
        assert not _FOR_AI.search(str(INTRODUCTIONS[place]()))

    @pytest.mark.parametrize("page", NAV)
    def test_no_page_calls_it_one(self, page):
        assert not _FOR_AI.search((DOCS / page).read_text(encoding="utf-8"))


class TestPackageMetadata:
    def test_keywords(self):
        wanted = {"sql", "analytics", "pipeline", "dbt", "transpiler"}
        assert wanted <= set(_project()["keywords"])  # type: ignore[call-overload]

    def test_project_urls(self):
        urls = _project()["urls"]
        assert isinstance(urls, dict)
        assert urls["Documentation"].startswith(SITE_URL.rstrip("/"))
        assert urls["Source"] == "https://github.com/davefowler/asql"
        assert urls["Changelog"].endswith("CHANGELOG.md")


class TestReadme:
    def test_says_how_to_use_asql_with_an_agent(self):
        readme = (ROOT / "README.md").read_text()
        section = readme.split("## Using ASQL with an AI agent\n", 1)[1]
        section = section.split("\n## ", 1)[0]
        assert "asql init skills" in section
        assert "asql skill" in section
        assert f"{SITE_URL}llms.txt" in section
