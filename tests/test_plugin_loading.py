"""Finding plugins by name: definition files, module paths, entry points, config."""

from __future__ import annotations

import json
import sys
import types
import typing as t
from importlib import metadata
from pathlib import Path

import pytest
import sqlglot

import asql
from asql import ASQLConfig, plugins
from asql.errors import ASQLCompilationError
from asql.json_schema import json_to_asql

DEFINITIONS = """
def safe_divide(a, b) = a / nullif(b, 0)
def pct(a, b) = 100 * safe_divide(a, b)
def paid() = where status = 'paid'
def big_orders(n) = (from orders where amount > n)
"""


@pytest.fixture
def macros_file(tmp_path: Path) -> Path:
    path = tmp_path / "macros.asql"
    path.write_text(DEFINITIONS)
    return path


class TestDefinitionBlocks:
    def test_plugin_define_gives_every_shape(self):
        plugin = asql.Plugin("shared")
        plugin.define(DEFINITIONS)
        (sql,) = asql.transpile(
            "from big_orders(10) paid() select pct(tax, amount) as p", plugins=[plugin]
        )
        assert sql == (
            "SELECT (100 * (tax / NULLIF(amount, 0))) AS p "
            "FROM (SELECT * FROM orders WHERE amount > 10) AS big_orders "
            "WHERE status = 'paid'"
        )

    def test_shared_definitions_last_across_calls_and_statements(self):
        plugin = asql.Plugin("shared")
        plugin.define("def double(x) = x * 2")
        for _ in range(2):
            assert asql.transpile(
                "from a select double(x) as y; from b select double(z) as w",
                plugins=[plugin],
            ) == ["SELECT (x * 2) AS y FROM a", "SELECT (z * 2) AS w FROM b"]

    def test_a_file_can_build_on_shared_definitions(self):
        plugin = asql.Plugin("shared")
        plugin.define("def double(x) = x * 2")
        (sql,) = asql.transpile(
            "def quadruple(x) = double(double(x))\nfrom t select quadruple(a) as b",
            plugins=[plugin],
        )
        assert sql == "SELECT ((a * 2) * 2) AS b FROM t"

    def test_a_file_cannot_redefine_a_shared_definition(self):
        plugin = asql.Plugin("shared")
        plugin.define("def double(x) = x * 2")
        with pytest.raises(ASQLCompilationError, match="`double` is already defined"):
            asql.transpile("def double(x) = x + x\nfrom t", plugins=[plugin])

    def test_later_blocks_see_earlier_ones(self):
        one, two = asql.Plugin("one"), asql.Plugin("two")
        one.define("def double(x) = x * 2")
        two.define("def twice_plus(x, y) = double(x) + y")
        (sql,) = asql.transpile(
            "from t select twice_plus(a, b) as c", plugins=[one, two]
        )
        assert sql == "SELECT ((a * 2) + b) AS c FROM t"

    def test_a_block_may_hold_only_definitions(self):
        plugin = asql.Plugin("wrong")
        plugin.define("def double(x) = x * 2; from t")
        with pytest.raises(ValueError, match="plugin 'wrong'.*only `def` statements"):
            asql.transpile("from t", plugins=[plugin])

    def test_a_mistake_is_reported_when_the_plugin_is_loaded(self):
        plugin = asql.Plugin("broken")
        plugin.define("def f(a, a) = a")
        with pytest.raises(ASQLCompilationError, match="duplicate parameter"):
            asql.ASQL.with_plugins([plugin])

    def test_shared_definitions_are_not_copied_into_the_visual_json(self):
        # They come with the plugin; only the file's own defs travel in the JSON.
        plugin = asql.Plugin("shared")
        plugin.define("def double(x) = x * 2")
        dialect = asql.ASQL.with_plugins([plugin])
        query = "def triple(x) = x * 3\nfrom t select double(a) as b, triple(a) as c"
        (text,) = sqlglot.transpile(query, read=dialect(), write="visual_asql")
        pipelines = json.loads(text)
        assert pipelines[0]["definitions"] == ["def triple(x) = x * 3"]
        back = json_to_asql(pipelines)
        assert asql.transpile(back, plugins=[plugin]) == asql.transpile(
            query, plugins=[plugin]
        )


class TestByName:
    def test_asql_file(self, macros_file: Path):
        (sql,) = asql.transpile(
            "from orders paid() select safe_divide(tax, amount) as r",
            plugins=[str(macros_file)],
        )
        assert sql == (
            "SELECT (tax / NULLIF(amount, 0)) AS r FROM orders WHERE status = 'paid'"
        )

    def test_a_file_is_one_plugin_until_it_changes(self, macros_file: Path):
        first = plugins.load(str(macros_file))
        assert plugins.load(str(macros_file)) is first
        assert first.name == "macros"

    def test_relative_file_resolves_against_base(self, macros_file: Path):
        assert plugins.load("macros.asql", base=macros_file.parent).name == "macros"

    def test_missing_file(self, tmp_path: Path):
        with pytest.raises(ValueError, match="plugin file not found"):
            plugins.load(str(tmp_path / "nope.asql"))

    def test_module_attribute(self, monkeypatch: pytest.MonkeyPatch):
        module = types.ModuleType("fake_asql_plugin")
        module.plugin = asql.Plugin("from_module")  # type: ignore[attr-defined]
        module.plugin.macro("double(x)", "x * 2")  # type: ignore[attr-defined]
        module.make = lambda: module.plugin  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "fake_asql_plugin", module)
        assert plugins.load("fake_asql_plugin:plugin") is module.plugin
        assert plugins.load("fake_asql_plugin:make") is module.plugin
        assert asql.transpile(
            "from t select double(a) as b", plugins=["fake_asql_plugin:plugin"]
        ) == ["SELECT (a * 2) AS b FROM t"]

    def test_module_attribute_that_is_not_a_plugin(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        module = types.ModuleType("fake_asql_plugin")
        module.thing = 3  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "fake_asql_plugin", module)
        with pytest.raises(ValueError, match="is not an asql.Plugin"):
            plugins.load("fake_asql_plugin:thing")
        with pytest.raises(ValueError, match="cannot load plugin"):
            plugins.load("fake_asql_plugin:missing")

    def test_entry_point(self, monkeypatch: pytest.MonkeyPatch):
        advertised = asql.Plugin("advertised")
        module = types.ModuleType("fake_asql_entry")
        module.plugin = advertised  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "fake_asql_entry", module)
        entry = metadata.EntryPoint(
            name="finance",
            value="fake_asql_entry:plugin",
            group=plugins.ENTRY_POINT_GROUP,
        )

        def entry_points(**params: str) -> list[metadata.EntryPoint]:
            assert params["group"] == plugins.ENTRY_POINT_GROUP
            return [entry] if params.get("name") in (None, "finance") else []

        monkeypatch.setattr(metadata, "entry_points", entry_points)
        assert plugins.available() == ["finance"]
        assert plugins.load("finance") is advertised

    def test_unknown_name_lists_what_is_installed(self):
        with pytest.raises(ValueError, match="unknown plugin 'no_such_plugin'"):
            plugins.load("no_such_plugin")


class TestConfig:
    def test_plugins_listed_in_the_config_file(self, macros_file: Path):
        config_path = macros_file.parent / "asql.config.json"
        config_path.write_text(
            json.dumps({"dialect": "postgres", "plugins": ["macros.asql"]})
        )
        config = ASQLConfig.load(config_path)
        assert config.plugins == ["macros.asql"]
        (sql,) = asql.transpile(
            "from orders paid()", plugins=config.load_plugins(), write=config.dialect
        )
        assert sql == "SELECT * FROM orders WHERE status = 'paid'"

    def test_one_plugin_written_as_a_string(self, macros_file: Path):
        # `plugins: macros.asql` in YAML is a string, not a list of one; it
        # was read as a list of its characters (unknown plugin 'm').
        config_path = macros_file.parent / "asql.config.json"
        config_path.write_text(json.dumps({"plugins": "macros.asql"}))
        config = ASQLConfig.load(config_path)
        assert config.plugins == ["macros.asql"]
        assert [plugin.name for plugin in config.load_plugins()] == ["macros"]

    def test_plugins_that_are_not_names_are_refused(self):
        with pytest.raises(ValueError, match="plugins.*a name or a list of names"):
            ASQLConfig.from_dict({"plugins": {"macros.asql": True}})
        with pytest.raises(ValueError, match="plugins.*a name or a list of names"):
            ASQLConfig.from_dict({"plugins": 3})

    def test_no_plugins_by_default(self):
        config = ASQLConfig.from_dict({})
        assert config.plugins == [] and config.load_plugins() == []
        assert config.to_dict()["plugins"] == []


def _fiscal() -> asql.Plugin:
    from sqlglot import exp

    plugin = asql.Plugin("fiscal")

    def month_number(value):
        if not isinstance(value, int) or not 1 <= value <= 12:
            raise ValueError("must be a month number, 1 to 12")

    plugin.setting("fiscal_year_start", 1, validate=month_number)

    @plugin.function
    def fiscal_start(ctx):
        return exp.Literal.number(ctx.get("fiscal_year_start"))

    return plugin


FISCAL = _fiscal()


class TestSettingValidator:
    def test_refuses_a_value_as_an_argument(self):
        from asql.core.settings import SettingError

        with pytest.raises(SettingError, match="fiscal_year_start.*99.*1 to 12"):
            asql.transpile("from t", plugins=[FISCAL], fiscal_year_start=99)

    def test_refuses_a_value_set_inline(self):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as e:
            asql.transpile("SET fiscal_year_start = 99;\nfrom t", plugins=[FISCAL])
        assert "1 to 12" in str(e.value)

    def test_accepts_a_good_value(self):
        (sql,) = asql.transpile(
            "from t select fiscal_start() as m", plugins=[FISCAL], fiscal_year_start=7
        )
        assert sql == "SELECT 7 AS m FROM t"
        (sql,) = asql.transpile(
            "SET fiscal_year_start = 4;\nfrom t select fiscal_start() as m",
            plugins=[FISCAL],
        )
        assert sql == "SELECT 4 AS m FROM t"

    def test_a_validator_may_return_the_value_to_keep(self):
        plugin = asql.Plugin("p")
        setting = plugin.setting("region", "eu", validate=lambda v: str(v).upper())
        assert setting.normalize("us") == "US"


class TestConfigSettings:
    """The `compile:` section holds settings: ASQL's own and a plugin's."""

    def _config(self, **compile_) -> ASQLConfig:
        return ASQLConfig.from_dict(
            {"plugins": ["tests.test_plugin_loading:FISCAL"], "compile": compile_}
        )

    def test_a_plugin_setting_is_read(self):
        config = self._config(fiscal_year_start=7, week_start="sunday")
        kwargs = config.compile_kwargs()
        assert kwargs == {"fiscal_year_start": 7, "week_start": "sunday"}
        (sql,) = asql.transpile(
            "from t select fiscal_start() as m",
            plugins=config.load_plugins(),
            **kwargs,
        )
        assert sql == "SELECT 7 AS m FROM t"

    def test_a_plugin_setting_is_validated(self):
        with pytest.raises(ValueError, match=r"compile\.fiscal_year_start.*1 to 12"):
            self._config(fiscal_year_start=99).compile_kwargs()

    def test_an_unknown_compile_key_is_an_error(self):
        with pytest.raises(ValueError, match=r"compile\.fiscal_yaer_start"):
            self._config(fiscal_yaer_start=7).compile_kwargs()
        # With no plugin that could declare it, already when the file is read.
        with pytest.raises(ValueError, match=r"compile\.week_strat"):
            ASQLConfig.from_dict({"compile": {"week_strat": "sunday"}})

    def test_a_setting_of_asql_s_own_without_a_field(self):
        config = ASQLConfig.from_dict({"compile": {"ignore_diagnostics": "WARN-X"}})
        assert config.compile_kwargs() == {"ignore_diagnostics": "WARN-X"}

    def test_alias_forms_are_passed_as_settings(self):
        config = ASQLConfig.from_dict(
            {
                "compile": {
                    "alias_prefixes": {"count": "num"},
                    "alias_template": "{prefix}",
                }
            }
        )
        assert config.compile_kwargs() == {
            "alias_prefixes": {"count": "num"},
            "alias_template": "{prefix}",
        }

    def test_nothing_written_is_nothing_passed(self):
        assert ASQLConfig.from_dict({}).compile_kwargs() == {}

    @pytest.mark.parametrize(
        ("data", "named"),
        [
            ({"dialcet": "postgres"}, "dialcet"),
            ({"style": {"equalty": "double"}}, r"style\.equalty"),
            ({"compile": "sunday"}, "compile"),
            ({"style": ["double"]}, "style"),
        ],
    )
    def test_an_unknown_key_anywhere_is_an_error(self, data, named):
        with pytest.raises(ValueError, match=named):
            ASQLConfig.from_dict(data)

    def test_the_error_names_the_file(self, tmp_path: Path):
        path = tmp_path / "asql.config.json"
        path.write_text(json.dumps({"compile": {"week_strat": "sunday"}}))
        with pytest.raises(ValueError, match=r"asql\.config\.json.*week_strat"):
            ASQLConfig.load(path)


def _scaled() -> tuple[asql.Plugin, list[object]]:
    """A setting whose validator is not idempotent, and the values it saw."""
    from sqlglot import exp

    plugin = asql.Plugin("scaled")
    seen: list[object] = []

    def times_ten(value):
        seen.append(value)
        return value * 10

    plugin.setting("scale", 1, validate=times_ten)

    @plugin.function
    def scale(ctx):
        return exp.Literal.number(ctx.get("scale"))

    return plugin, seen


SCALED, SCALED_SEEN = _scaled()


class TestAValidatorRunsOncePerValueGiven:
    QUERY = "from t select scale() as s"

    def setup_method(self):
        SCALED_SEEN.clear()

    def test_as_an_argument(self):
        assert asql.transpile(self.QUERY, plugins=[SCALED], scale=2) == [
            "SELECT 20 AS s FROM t"
        ]
        assert SCALED_SEEN == [2]

    def test_set_inline(self):
        assert asql.transpile(f"SET scale = 2;\n{self.QUERY}", plugins=[SCALED]) == [
            "SELECT 20 AS s FROM t"
        ]
        assert SCALED_SEEN == [2]

    def test_from_the_config_file(self):
        config = ASQLConfig.from_dict(
            {"plugins": ["tests.test_plugin_loading:SCALED"], "compile": {"scale": 2}}
        )
        kwargs = config.compile_kwargs()
        # Checked there, and handed on as written: the compile applies it.
        assert kwargs == {"scale": 2}
        SCALED_SEEN.clear()
        assert asql.transpile(self.QUERY, plugins=config.load_plugins(), **kwargs) == [
            "SELECT 20 AS s FROM t"
        ]
        assert SCALED_SEEN == [2]

    def test_from_the_config_file_through_the_command(self, tmp_path, capsys):
        from asql.cli import main

        (tmp_path / "asql.config.yaml").write_text(
            "plugins: ['tests.test_plugin_loading:SCALED']\ncompile:\n  scale: 2\n"
        )
        config = str(tmp_path / "asql.config.yaml")
        query = tmp_path / "query.asql"
        query.write_text(self.QUERY)
        assert main(["compile", str(query), "--config", config]) == 0
        assert "SELECT 20 AS s FROM t" in capsys.readouterr().out

    def test_the_default_is_not_a_value_given(self):
        # The declaration's default is what the plugin wrote: not validated,
        # and not replaced by what the validator returns.
        assert asql.transpile(self.QUERY, plugins=[SCALED]) == ["SELECT 1 AS s FROM t"]
        assert SCALED_SEEN == []

    def test_a_refused_value_in_the_config_names_the_key(self):
        with pytest.raises(ValueError, match="compile.fiscal_year_start.*1 to 12"):
            ASQLConfig.from_dict(
                {
                    "plugins": ["tests.test_plugin_loading:FISCAL"],
                    "compile": {"fiscal_year_start": 99},
                }
            )
        # One built in Python is checked when it is asked for its settings.
        config = ASQLConfig(plugins=["tests.test_plugin_loading:FISCAL"])
        config.compile = asql.CompileSettings.from_dict(
            {"fiscal_year_start": 99}, asql.ASQL.with_plugins([FISCAL]).REGISTRY
        )
        with pytest.raises(ValueError, match="compile.fiscal_year_start.*1 to 12"):
            config.compile_kwargs()


def _scaled_dialect() -> type[asql.ASQL]:
    return asql.ASQL.with_plugins([SCALED])


def _visual_json() -> str:
    """`from t select scale() as s` as the visual editor's JSON."""
    (text,) = asql.transpile(
        "from t select scale() as s", write="visual_asql", plugins=[SCALED]
    )
    return text


def _through_the_command(tmp_path: Path) -> str:
    import contextlib
    import io

    from asql.cli import main

    config = tmp_path / "asql.config.yaml"
    config.write_text(
        "plugins: ['tests.test_plugin_loading:SCALED']\ncompile:\n  scale: 2\n"
    )
    query = tmp_path / "query.asql"
    query.write_text("from t select scale() as s")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert main(["compile", str(query), "--config", str(config)]) == 0
    return out.getvalue().strip()


def _through_the_config() -> str:
    config = ASQLConfig.from_dict(
        {"plugins": ["tests.test_plugin_loading:SCALED"], "compile": {"scale": 2}}
    )
    kwargs = config.compile_kwargs()
    SCALED_SEEN.clear()  # checked there; the compile applies it
    return asql.transpile(_Q, plugins=config.load_plugins(), **kwargs)[0]


_Q = "from t select scale() as s"
_SQL_20 = "SELECT 20 AS s FROM t"
_SQL_1 = "SELECT 1 AS s FROM t"

# Every way a setting's value reaches a compile: (how, the call, the SQL,
# the values the validator is shown). `scale=2` given once is 20; a default
# is never shown to the validator.
SETTING_PATHS: list[tuple[str, t.Callable[..., str], str, list[object]]] = [
    (
        "keyword",
        lambda: asql.transpile(_Q, plugins=[SCALED], scale=2)[0],
        _SQL_20,
        [2],
    ),
    (
        "keyword to compile()",
        lambda: asql.compile(_Q, plugins=[SCALED], scale=2).sql[0],
        _SQL_20,
        [2],
    ),
    (
        "SET",
        lambda: asql.transpile(f"SET scale = 2;\n{_Q}", plugins=[SCALED])[0],
        _SQL_20,
        [2],
    ),
    ("config file, compile_kwargs", _through_the_config, _SQL_20, [2]),
    (
        "dialect instance, asql.transpile",
        lambda: asql.transpile(_Q, read=_scaled_dialect()(scale=2))[0],
        _SQL_20,
        [2],
    ),
    (
        "dialect instance, asql.compile",
        lambda: asql.compile(_Q, read=_scaled_dialect()(scale=2)).sql[0],
        _SQL_20,
        [2],
    ),
    (
        "dialect instance, sqlglot.transpile",
        lambda: sqlglot.transpile(_Q, read=_scaled_dialect()(scale=2), write="duckdb")[
            0
        ],
        _SQL_20,
        [2],
    ),
    (
        "dialect instance, written as ASQL and compiled",
        lambda: asql.transpile(
            asql.transpile(_Q, read=_scaled_dialect()(scale=2), write="asql")[0],
            read=_scaled_dialect()(scale=2),
        )[0],
        _SQL_20,
        [2, 2],
    ),
    (
        "dialect instance and more plugins",
        lambda: asql.transpile(_Q, read=_scaled_dialect()(scale=2), plugins=[FISCAL])[
            0
        ],
        _SQL_20,
        [2],
    ),
    (
        "dialect instance and another setting",
        lambda: asql.transpile(_Q, read=_scaled_dialect()(scale=2), auto_spine=False)[
            0
        ],
        _SQL_20,
        [2],
    ),
    (
        "dialect instance, keyword over it",
        lambda: asql.transpile(_Q, read=_scaled_dialect()(scale=2), scale=3)[0],
        "SELECT 30 AS s FROM t",
        [2, 3],
    ),
    (
        "dialect instance, SET over it",
        lambda: asql.transpile(
            f"SET scale = 3;\n{_Q}", read=_scaled_dialect()(scale=2)
        )[0],
        "SELECT 30 AS s FROM t",
        [2, 3],
    ),
    (
        "dialect class",
        lambda: asql.transpile(_Q, read=_scaled_dialect(), scale=2)[0],
        _SQL_20,
        [2],
    ),
    (
        "visual JSON, keyword",
        lambda: asql.transpile(
            _visual_json(), read="visual_asql", plugins=[SCALED], scale=2
        )[0],
        _SQL_20,
        [2],
    ),
    (
        "visual JSON, dialect class",
        lambda: asql.transpile(
            _visual_json(),
            read=asql.VisualASQL.with_plugins([SCALED]),
            scale=2,
        )[0],
        _SQL_20,
        [2],
    ),
    (
        "visual JSON, dialect instance",
        lambda: asql.transpile(
            _visual_json(), read=asql.VisualASQL.with_plugins([SCALED])(scale=2)
        )[0],
        _SQL_20,
        [2],
    ),
    (
        "visual JSON, dialect instance, sqlglot.transpile",
        lambda: sqlglot.transpile(
            _visual_json(),
            read=asql.VisualASQL.with_plugins([SCALED])(scale=2),
            write="duckdb",
        )[0],
        _SQL_20,
        [2],
    ),
    (
        "visual JSON, dialect instance, keyword over it",
        lambda: asql.transpile(
            _visual_json(),
            read=asql.VisualASQL.with_plugins([SCALED])(scale=2),
            scale=3,
        )[0],
        "SELECT 30 AS s FROM t",
        [3],
    ),
    (
        "default, visual JSON, dialect instance",
        lambda: asql.transpile(
            _visual_json(), read=asql.VisualASQL.with_plugins([SCALED])()
        )[0],
        _SQL_1,
        [],
    ),
    # Written as ASQL: the query as it was read (the call, not the value
    # the setting gave it), the setting checked all the same; with settings
    # `write` carries (`equality=double`), in that style.
    (
        "keyword, written as ASQL",
        lambda: asql.transpile(
            _Q + " where s = 1", write="asql", plugins=[SCALED], scale=2
        )[0],
        "from t\nselect scale() AS s\nwhere s = 1",
        [2],
    ),
    (
        "keyword, written as ASQL with settings of its own",
        lambda: asql.transpile(
            _Q + " where s = 1",
            write="asql, equality=double",
            plugins=[SCALED],
            scale=2,
        )[0],
        "from t\nselect scale() AS s\nwhere s == 1",
        [2],
    ),
    # The default is the declaration's own.
    ("default", lambda: asql.transpile(_Q, plugins=[SCALED])[0], _SQL_1, []),
    (
        "default, dialect instance",
        lambda: asql.transpile(_Q, read=_scaled_dialect()())[0],
        _SQL_1,
        [],
    ),
    (
        "default, dialect instance, sqlglot.transpile",
        lambda: sqlglot.transpile(_Q, read=_scaled_dialect()(), write="duckdb")[0],
        _SQL_1,
        [],
    ),
    (
        "default, dialect instance and another setting",
        lambda: asql.transpile(_Q, read=_scaled_dialect()(), auto_spine=False)[0],
        _SQL_1,
        [],
    ),
    (
        "default, visual JSON",
        lambda: asql.transpile(_visual_json(), read="visual_asql", plugins=[SCALED])[0],
        _SQL_1,
        [],
    ),
]


@pytest.mark.parametrize(
    ("call", "sql", "seen"),
    [path[1:] for path in SETTING_PATHS],
    ids=[path[0] for path in SETTING_PATHS],
)
def test_a_value_is_validated_once_on_every_path(call, sql, seen):
    SCALED_SEEN.clear()
    assert call() == sql
    assert seen == SCALED_SEEN


def test_a_value_is_validated_once_through_the_command(tmp_path):
    SCALED_SEEN.clear()
    assert _SQL_20 in _through_the_command(tmp_path)
    # Once when the config is checked, once when the compile applies it;
    # each time it is the value as written.
    assert set(SCALED_SEEN) == {2}


def test_the_callers_dialect_instance_is_left_as_it_was():
    given = _scaled_dialect()(scale=2)
    before = dict(given.settings)
    asql.transpile(f"SET scale = 3;\n{_Q}", read=given, schema={"t": {"a": "int"}})
    assert given.settings == before


def test_check_plugin_shows_the_validator_the_value_as_given():
    from asql.testing.plugins import check_plugin

    SCALED_SEEN.clear()
    check_plugin(SCALED, [_Q], scale=2)
    assert set(SCALED_SEEN) == {2}


def test_a_visual_dialect_takes_the_settings_asql_does():
    assert asql.VisualASQL(auto_spine=False).settings == {"auto_spine": False}
    with pytest.raises(ValueError, match="scale"):
        asql.VisualASQL(scale=2)  # the plugin is not loaded
    with pytest.raises(ValueError, match="auto_spin"):
        asql.VisualASQL(auto_spin=False)
