"""Whose fault a misbehaving hook is.

The rule: a hook of a plugin somebody else wrote that raises, or returns
the wrong thing, is that plugin's mistake (`ERR-PLUGIN-HOOK-RAISED`,
`ERR-PLUGIN-HOOK-RESULT`). A hook of ASQL's own (`asql.passes`,
`asql.pipeline`, ...: the standard library is registered through the same
hooks) is a fault in ASQL: the exception leaves `asql.compile` as it is, and
the command line reports an internal error (exit 70, with where to report
it), not a mistake in the query or in a plugin.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import Plugin
from asql.cli import ISSUES_URL, main
from asql.core.checked import Hook
from asql.errors import ASQLCompilationError, ASQLError

RAISED = "ERR-PLUGIN-HOOK-RAISED"
RESULT = "ERR-PLUGIN-HOOK-RESULT"

OWN = ["asql", "asql.passes", "asql.pipeline", "asql.functions", "asql.dialect"]
THEIRS = ["acme", "asqlx", "my.asql.passes", "(not registered)"]
KINDS = ["function", "step", "operator", "pass", "spelling", "setting", "syntax"]


def _boom(*args: t.Any, **kwargs: t.Any) -> t.Any:
    raise KeyError("a bug")


def _fail_while_handling(hook: Hook, error: Exception) -> None:
    try:
        raise error
    except Exception as caught:  # noqa: BLE001 (`fail` raises)
        hook.fail(caught)


# -- every way a hook is called, by whose it is -------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("plugin", OWN)
class TestAHookOfAsqlsOwn:
    def test_what_it_raises_is_raised_as_it_is(self, plugin: str, kind: str) -> None:
        with pytest.raises(KeyError, match="a bug"):
            Hook(plugin, kind, "x").call(_boom)

    def test_what_it_raised_is_raised_again_as_it_is(
        self, plugin: str, kind: str
    ) -> None:
        error = KeyError("a bug")
        with pytest.raises(KeyError) as raised:
            _fail_while_handling(Hook(plugin, kind, "x"), error)
        assert raised.value is error
        assert raised.value.__cause__ is None

    @pytest.mark.parametrize("check", ["expression", "query", "text"])
    def test_a_wrong_result_is_not_an_error_about_the_query(
        self, plugin: str, kind: str, check: str
    ) -> None:
        with pytest.raises(TypeError, match="returned an int") as raised:
            getattr(Hook(plugin, kind, "x"), check)(3)
        assert not isinstance(raised.value, ASQLError)
        assert plugin in str(raised.value)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("plugin", THEIRS)
class TestAHookOfSomebodyElses:
    def test_what_it_raises_is_the_plugins_mistake(
        self, plugin: str, kind: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            Hook(plugin, kind, "x").call(_boom)
        assert raised.value.code == RAISED
        assert isinstance(raised.value.__cause__, KeyError)

    def test_what_it_raised_is_the_plugins_mistake(
        self, plugin: str, kind: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            _fail_while_handling(Hook(plugin, kind, "x"), KeyError("a bug"))
        assert raised.value.code == RAISED
        assert isinstance(raised.value.__cause__, KeyError)

    @pytest.mark.parametrize("check", ["expression", "query", "text"])
    def test_a_wrong_result_is_the_plugins_mistake(
        self, plugin: str, kind: str, check: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            getattr(Hook(plugin, kind, "x"), check)(3)
        assert raised.value.code == RESULT


# -- a real hook of the standard library, broken, through the command line ----


def _break_a_pass(monkeypatch: pytest.MonkeyPatch) -> str:
    from asql.stdlib.targets import row_number_helper

    monkeypatch.setattr(row_number_helper, "list_columns_beside_row_number", _boom)
    return "from users"


def _break_a_step(monkeypatch: pytest.MonkeyPatch) -> str:
    from asql.dialect.parser import ASQLParser

    monkeypatch.setattr(ASQLParser, "parse_step_projections", _boom)
    return "from users select id"


def _break_a_word_operator(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(exp, "DayOfWeek", _boom)
    return "from users select day of week created_at as d"


def _break_a_function(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(exp, "DayOfWeek", _boom)
    return "from users select day_of_week(created_at) as d"


def _break_a_setting(monkeypatch: pytest.MonkeyPatch) -> str:
    from asql.stdlib import REGISTRY

    setting = REGISTRY.settings["week_start"]
    monkeypatch.setattr(type(setting), "normalize", _boom)
    return "SET week_start = 'sunday';\nfrom users"


BROKEN: dict[str, t.Callable[[pytest.MonkeyPatch], str]] = {
    "pass": _break_a_pass,
    "step": _break_a_step,
    "word operator": _break_a_word_operator,
    "function": _break_a_function,
    "setting": _break_a_setting,
}


@pytest.mark.parametrize("hook", BROKEN)
class TestABrokenHookOfTheStandardLibrary:
    def test_the_command_line_reports_an_internal_error(
        self,
        hook: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: t.Any,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "query.asql"
        path.write_text(BROKEN[hook](monkeypatch))
        assert main(["compile", str(path), "--to", "postgres"]) == 70
        err = capsys.readouterr().err
        assert "internal error (KeyError" in err
        assert ISSUES_URL in err
        assert "ERR-PLUGIN-HOOK" not in err
        assert "plugin" not in err

    def test_as_json_too(
        self,
        hook: str,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: t.Any,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "query.asql"
        path.write_text(BROKEN[hook](monkeypatch))
        assert main(["compile", str(path), "--to", "postgres", "--json"]) == 70
        out = capsys.readouterr().out
        assert "ERR-PLUGIN-HOOK" not in out
        assert json.loads(out)["ok"] is False

    def test_compile_raises_the_exception_itself(
        self, hook: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        query = BROKEN[hook](monkeypatch)
        with pytest.raises(KeyError, match="a bug"):
            asql.compile(query, write="postgres")


# -- the same faults in somebody else's plugin: still the plugin's ------------


def _theirs() -> Plugin:
    plugin = Plugin("acme")
    plugin.rewrite("boom_pass", stage="compile")(_boom)
    plugin.step("boom_step", writes=())(_boom)
    plugin.function("boom_fn")(_boom)
    return plugin


@pytest.mark.parametrize(
    "query", ["from users boom_step", "from users select boom_fn(id) as x"]
)
def test_a_plugins_hook_that_raises_is_still_the_plugins(query: str) -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        asql.compile(query, plugins=[_theirs()])
    assert raised.value.code == RAISED
    assert "`acme`" in str(raised.value)


def test_a_plugins_pass_that_raises_is_still_the_plugins() -> None:
    plugin = Plugin("acme")
    plugin.rewrite("boom_pass", stage="compile")(_boom)
    with pytest.raises(ASQLCompilationError) as raised:
        asql.compile("from users", plugins=[plugin])
    assert raised.value.code == RAISED
    assert "pass `boom_pass` of the plugin `acme`" in str(raised.value)


# -- the hooks that write a step back, and the one asked where it starts ------


def _where_step(**hooks: t.Any) -> Plugin:
    plugin = Plugin("acme")

    @plugin.step("recent", writes=("where",), **hooks)
    def recent(lowering: t.Any, query: exp.Select, operands: None) -> exp.Select:
        return query.where(exp.column("fresh"), copy=False)

    return plugin


class TestHooksThatWriteAStepBack:
    """`recognise`, `to_json` and `starts_with` are called through the same
    check as `parse`: each of these fails if its call is made bare.

    `recognise` is asked of a query that has no record of its steps (SQL
    here): one read from ASQL is written from the record."""

    SQL = "SELECT * FROM orders WHERE fresh"

    def test_recognise_that_raises_when_asql_is_written(self) -> None:
        plugin = _where_step(
            slot="where", recognise=_boom, print=lambda stage, node, w: "recent"
        )
        with pytest.raises(ASQLCompilationError) as raised:
            sqlglot.transpile(
                self.SQL, read="duckdb", write=asql.ASQL.with_plugins([plugin])
            )
        assert raised.value.code == RAISED
        assert "`recognise` hook of the step `recent`" in str(raised.value)
        assert isinstance(raised.value.__cause__, KeyError)

    def test_recognise_that_raises_when_the_json_is_written(self) -> None:
        plugin = _where_step(
            slot="where", recognise=_boom, print=lambda stage, node, w: "recent"
        )
        with pytest.raises(ASQLCompilationError) as raised:
            sqlglot.transpile(
                self.SQL, read="duckdb", write=asql.VisualASQL.with_plugins([plugin])
            )
        assert raised.value.code == RAISED
        assert "`recognise` hook" in str(raised.value)

    def test_recognise_is_not_asked_of_a_query_read_from_asql(self) -> None:
        plugin = _where_step(
            slot="where", recognise=_boom, print=lambda stage, node, w: "recent"
        )
        query = "from orders recent"
        assert asql.transpile(query, write="asql", plugins=[plugin]) == [query]

    def test_to_json_that_raises(self) -> None:
        plugin = _where_step(
            recognise=lambda stage, node: stage.written_as("where", "recent"),
            print=lambda stage, node, w: "recent",
            json="recent",
            to_json=_boom,
            from_json=lambda transform, r: "recent",
        )
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile("from orders recent", write="visual_asql", plugins=[plugin])
        assert raised.value.code == RAISED
        assert "`to_json` hook of the step `recent`" in str(raised.value)
        assert isinstance(raised.value.__cause__, KeyError)

    def test_starts_with_that_raises(self) -> None:
        plugin = Plugin("acme")
        plugin.step(
            "tail",
            parse=lambda p: p._parse_number(),
            starts_with=_boom,
            writes=("limit",),
        )(lambda lowering, query, n: query.limit(n, copy=False))
        with pytest.raises(ASQLCompilationError) as raised:
            # After a function word, `tail` is its column unless the check
            # says the step starts there.
            asql.transpile("from orders select sum tail 3", plugins=[plugin])
        assert raised.value.code == RAISED
        assert "`starts_with` check of the step `tail`" in str(raised.value)
        assert isinstance(raised.value.__cause__, KeyError)


# -- a setting's validator, called when a config file is checked --------------


def test_a_plugins_validator_that_raises_while_a_config_is_checked(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asql.config import ASQLConfig

    (tmp_path / "acme_settings_plugin.py").write_text(
        "from asql import Plugin\n"
        "plugin = Plugin('acme')\n"
        "def check(value):\n"
        "    return {'a': 1}[value]\n"
        "plugin.setting('acme_mode', 'a', validate=check)\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    config = tmp_path / "asql.yml"
    config.write_text(
        "plugins:\n  - acme_settings_plugin:plugin\ncompile:\n  acme_mode: b\n"
    )
    with pytest.raises(ASQLCompilationError) as raised:
        ASQLConfig.load(config).validate()
    assert raised.value.code == RAISED
    assert "`validate` hook of the setting `acme_mode`" in str(raised.value)
    assert isinstance(raised.value.__cause__, KeyError)
