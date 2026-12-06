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


def test_plugins_do_not_load_every_sqlglot_dialect():
    # sqlglot's dialect table imports a dialect module the first time its
    # name is looked up; removing a generated class from it must not ask for
    # all of them.
    loaded = _modules_after(
        "import asql\n"
        "p = asql.Plugin('p')\n"
        "p.macro('half(a)', 'a / 2')\n"
        "asql.transpile('from t select half(x) as h', plugins=[p])"
    )
    assert "sqlglot.dialects.clickhouse" not in loaded
    assert "sqlglot.dialects.tsql" not in loaded


class TestWithPluginsIsCached:
    def _plugin(self):
        import asql

        plugin = asql.Plugin("cached")
        plugin.define(
            "def margin(revenue, cost) = (revenue - cost) / nullif(revenue, 0)"
        )
        return plugin

    def test_no_registry_is_built_for_a_known_plugin_set(self, monkeypatch):
        import asql
        from asql.core import plugin as core

        plugin = self._plugin()
        first = asql.ASQL.with_plugins([plugin])
        built = []
        init = core.Registry.__init__
        monkeypatch.setattr(
            core.Registry,
            "__init__",
            lambda self, plugins: (built.append(1), init(self, plugins))[1],
        )
        assert asql.ASQL.with_plugins([plugin]) is first
        assert asql.VisualASQL.with_plugins([plugin]) is asql.VisualASQL.with_plugins(
            [plugin]
        )
        assert not built

    def test_def_blocks_are_parsed_once_per_settings(self, monkeypatch):
        import asql
        from asql.dialect.parser import ASQLParser

        plugin = self._plugin()
        query = "from t select margin(a, b) as m"
        expected = ["SELECT ((a - b) / NULLIF(a, 0)) AS m FROM t"]
        assert asql.transpile(query, plugins=[plugin]) == expected

        parsed = []
        define = ASQLParser._parse_definition
        monkeypatch.setattr(
            ASQLParser,
            "_parse_definition",
            lambda self: (parsed.append(1), define(self))[1],
        )
        assert asql.transpile(query, plugins=[plugin]) == expected
        assert not parsed
        # Other settings: the bodies are read again, under them.
        assert asql.transpile(query, plugins=[plugin], week_start="sunday") == expected
        assert parsed == [1]

    def test_cached_definitions_follow_each_compile_s_own_limit(self):
        import pytest

        import asql
        from asql.errors import ASQLCompilationError

        plugin = self._plugin()
        query = "from t select margin(a, b) as m"
        asql.transpile(query, plugins=[plugin])
        # The budget is the calling dialect's, not that of the dialect the
        # definitions were first read under.
        with pytest.raises(ASQLCompilationError, match="ERR-DEF"):
            asql.transpile(query, plugins=[plugin], max_def_expansion=3)
        assert asql.transpile(query, plugins=[plugin])

    def test_a_set_is_still_seen_by_plugin_definitions(self):
        import asql

        plugin = asql.Plugin("dated")
        plugin.define("def recent(d) = d > 7 days ago")
        query = "from t where recent(created_at)"
        stamp = asql.transpile(query, plugins=[plugin])
        date = asql.transpile(
            "SET relative_date_type = 'date';\n" + query, plugins=[plugin]
        )
        assert "CURRENT_TIMESTAMP" in stamp[0] and "CURRENT_DATE" in date[0]
        assert asql.transpile(query, plugins=[plugin]) == stamp
