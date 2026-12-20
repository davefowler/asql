"""The `asql` command, called through its entry function."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest
import sqlglot

from asql.cli import main

SCHEMA_YAML = """\
tables:
  orders:
    columns: [order_id, customer_id, shipping_cost]
  order_items:
    columns: [order_id, item_id, quantity]
relationships:
  - from: order_items.order_id
    to: orders.order_id
"""
_JOIN = "from orders & order_items on orders.order_id = order_items.order_id "
FANOUT_ERROR = (
    _JOIN + "where order_items.quantity > 1 "
    "group by orders.customer_id (sum(orders.shipping_cost) as s)"
)
FANOUT_WARNING = (
    _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s, # as n)"
)


@pytest.fixture
def schema_file(tmp_path):
    path = tmp_path / "schema.yml"
    path.write_text(SCHEMA_YAML)
    return str(path)


def _query(tmp_path, text):
    path = tmp_path / "query.asql"
    path.write_text(text)
    return str(path)


def _same_sql(left, right, dialect):
    return sqlglot.parse_one(left, read=dialect) == sqlglot.parse_one(
        right, read=dialect
    )


class TestCompile:
    def test_prints_sql_for_a_file(self, tmp_path, capsys):
        path = _query(tmp_path, "from users where active")
        assert main(["compile", path, "--to", "postgres"]) == 0
        out, err = capsys.readouterr()
        assert _same_sql(out, "SELECT * FROM users WHERE active", "postgres")
        assert err == ""

    @pytest.mark.parametrize("argv", [["compile", "-"], ["compile"]])
    def test_reads_stdin(self, argv, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", io.StringIO("from users limit 3"))
        assert main(argv) == 0
        assert _same_sql(
            capsys.readouterr().out, "SELECT * FROM users LIMIT 3", "duckdb"
        )

    def test_target_dialect_changes_the_sql(self, tmp_path, capsys):
        path = _query(tmp_path, "from users where days_since(created_at) > 3")
        main(["compile", path, "--to", "bigquery"])
        bigquery = capsys.readouterr().out
        main(["compile", path, "--to", "postgres"])
        assert bigquery != capsys.readouterr().out

    def test_error_goes_to_stderr_with_exit_1(self, tmp_path, capsys):
        assert main(["compile", _query(tmp_path, "from orders where")]) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "error[ERR-MISSING-EXPRESSION]" in err
        assert "\x1b[" not in err, (
            "no terminal underlining for a reader that is not one"
        )

    @pytest.mark.parametrize("command", ["compile", "check"])
    @pytest.mark.parametrize("query", ["from orders where", "from orders filter x"])
    def test_an_error_ends_by_naming_the_language_guide(
        self, command, query, tmp_path, capsys
    ):
        assert main([command, _query(tmp_path, query)]) == 1
        *_, last = capsys.readouterr().err.splitlines()
        assert last == "  Guide: `asql skill` prints the language on one page"

    def test_a_query_that_compiles_does_not_name_it(self, tmp_path, capsys):
        assert main(["compile", _query(tmp_path, "from orders")]) == 0
        assert "asql skill" not in capsys.readouterr().err

    def test_coded_error_is_rendered(self, tmp_path, schema_file, capsys):
        path = _query(tmp_path, FANOUT_ERROR)
        assert main(["compile", path, "--schema", schema_file]) == 1
        err = capsys.readouterr().err
        assert err.startswith("error[ERR-FANOUT-UNPROTECTED]: ")
        assert "\n  Fix: " in err

    def test_warning_goes_to_stderr_and_sql_to_stdout(
        self, tmp_path, schema_file, capsys
    ):
        path = _query(tmp_path, FANOUT_WARNING)
        assert main(["compile", path, "--schema", schema_file]) == 0
        out, err = capsys.readouterr()
        assert out.lstrip().upper().startswith(("SELECT", "WITH", "/*"))
        assert err.startswith("warning[WARN-FANOUT-COUNT-STAR]: ")

    def test_json_schema_file(self, tmp_path, capsys):
        schema = tmp_path / "schema.json"
        schema.write_text(
            json.dumps(
                {
                    "tables": {
                        "orders": {"columns": ["id", "customer_id"]},
                        "customers": {"columns": ["id", "name"]},
                    },
                    "relationships": [
                        {
                            "from_table": "orders",
                            "from_column": "customer_id",
                            "to_table": "customers",
                            "to_column": "id",
                        }
                    ],
                }
            )
        )
        path = _query(tmp_path, "from orders & customers")
        assert main(["compile", path, "--schema", str(schema)]) == 0
        assert "customer_id" in capsys.readouterr().out

    def test_plugin(self, tmp_path, capsys):
        definitions = tmp_path / "macros.asql"
        definitions.write_text("def ratio_of(a, b) = a / nullif(b, 0)\n")
        path = _query(tmp_path, "from t select ratio_of(x, y) as r")
        assert main(["compile", path, "--plugin", str(definitions)]) == 0
        assert "NULLIF" in capsys.readouterr().out

    def test_pretty_indents_the_sql(self, tmp_path, capsys):
        path = _query(tmp_path, "from users where active select id, name")
        assert main(["compile", path]) == 0
        plain = capsys.readouterr().out
        assert main(["compile", path, "--pretty"]) == 0
        pretty = capsys.readouterr().out
        assert len(plain.strip().splitlines()) == 1
        assert len(pretty.strip().splitlines()) > 2
        assert _same_sql(plain, pretty, "duckdb")

    def test_a_bad_setting_in_the_query_is_a_query_error(self, tmp_path, capsys):
        path = _query(tmp_path, "SET week_start = 'bogus';\nfrom users")
        assert main(["compile", path]) == 1
        assert "week_start" in capsys.readouterr().err

    def test_a_bug_in_the_compiler_is_not_reported_as_a_query_error(
        self, tmp_path, monkeypatch, capsys
    ):
        import asql

        def broken(*args, **kwargs):
            raise ValueError("a bug inside a pass")

        monkeypatch.setattr(asql, "compile", broken)
        assert main(["compile", _query(tmp_path, "from users")]) == 70
        err = capsys.readouterr().err
        assert "internal error (ValueError: a bug inside a pass)" in err
        assert "Traceback" not in err


def _bad_schema(tmp_path, name, content):
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
    return str(path)


# Each is (what it is, argv after the command and the query file, a word the
# message has). None of them is about the query, so none exits 1.
USAGE_ERRORS = [
    (
        "missing schema",
        lambda t: ["--schema", _bad_schema(t, "no.yml", None)],
        "no.yml",
    ),
    (
        "malformed YAML schema",
        lambda t: ["--schema", _bad_schema(t, "bad.yml", b"tables: [")],
        "bad.yml",
    ),
    (
        "YAML schema of the wrong shape",
        lambda t: ["--schema", _bad_schema(t, "list.yml", b"- a\n- b\n")],
        "list.yml",
    ),
    (
        "malformed JSON schema",
        lambda t: ["--schema", _bad_schema(t, "bad.json", b"{")],
        "bad.json",
    ),
    (
        "schema that is not text",
        lambda t: ["--schema", _bad_schema(t, "bin.yml", b"\xff\xfe")],
        "bin.yml",
    ),
    ("unknown plugin", lambda t: ["--plugin", "no_such_plugin"], "no_such_plugin"),
    (
        "missing plugin file",
        lambda t: ["--plugin", str(t / "gone.asql")],
        "gone.asql",
    ),
    ("unknown dialect", lambda t: ["--to", "nodialect"], "nodialect"),
]


class TestUsageErrors:
    """Exit status 2, one line on stderr, or one JSON object with --json:
    never a traceback."""

    @pytest.mark.parametrize("command", ["compile", "check"])
    @pytest.mark.parametrize(
        ("arguments", "word"),
        [(arguments, word) for _, arguments, word in USAGE_ERRORS],
        ids=[what for what, _, _ in USAGE_ERRORS],
    )
    def test_text(self, command, arguments, word, tmp_path, capsys):
        argv = [command, _query(tmp_path, "from users"), *arguments(tmp_path)]
        assert main(argv) == 2
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith("asql: error: ")
        assert word in err
        assert "Traceback" not in err
        assert len(err.strip().splitlines()) == 1

    @pytest.mark.parametrize("command", ["compile", "check"])
    @pytest.mark.parametrize(
        ("arguments", "word"),
        [(arguments, word) for _, arguments, word in USAGE_ERRORS],
        ids=[what for what, _, _ in USAGE_ERRORS],
    )
    def test_json(self, command, arguments, word, tmp_path, capsys):
        query = _query(tmp_path, "from users")
        assert main([command, query, *arguments(tmp_path), "--json"]) == 2
        out, err = capsys.readouterr()
        assert err == ""
        result = json.loads(out)
        expected = {"ok": False, "diagnostics": [], "error": result["error"]}
        if command == "compile":
            expected["sql"] = []
        assert result == expected
        assert word in result["error"]

    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_missing_query_file(self, json_flag, tmp_path, capsys):
        assert main(["compile", str(tmp_path / "nope.asql"), *json_flag]) == 2
        out, err = capsys.readouterr()
        assert "nope.asql" in (out if json_flag else err)
        if json_flag:
            assert json.loads(out)["ok"] is False

    @pytest.mark.parametrize("json_flag", [[], ["--json"]])
    def test_query_file_that_is_not_text(self, json_flag, tmp_path, capsys):
        path = tmp_path / "bin.asql"
        path.write_bytes(b"\xff\xfe")
        assert main(["compile", str(path), *json_flag]) == 2
        out, err = capsys.readouterr()
        assert "bin.asql" in (out if json_flag else err)
        assert "UTF-8" in (out if json_flag else err)
        if json_flag:
            assert json.loads(out)["ok"] is False

    def test_check_does_not_take_pretty(self, tmp_path, capsys):
        assert main(["check", _query(tmp_path, "from users"), "--pretty"]) == 2
        assert "--pretty" in capsys.readouterr().err

    def test_a_query_error_still_exits_1(self, tmp_path, capsys):
        assert main(["check", _query(tmp_path, "from orders where"), "--json"]) == 1
        assert json.loads(capsys.readouterr().out)["ok"] is False


class TestJson:
    def test_success(self, tmp_path, schema_file, capsys):
        path = _query(tmp_path, FANOUT_WARNING)
        assert main(["compile", path, "--schema", schema_file, "--json"]) == 0
        out, err = capsys.readouterr()
        assert err == ""
        result = json.loads(out)
        assert result["ok"] is True
        assert len(result["sql"]) == 1
        (warning,) = result["diagnostics"]
        assert warning["code"] == "WARN-FANOUT-COUNT-STAR"
        assert warning["fix"]
        assert "error" not in result

    def test_coded_error(self, tmp_path, schema_file, capsys):
        path = _query(tmp_path, FANOUT_ERROR)
        assert main(["compile", path, "--schema", schema_file, "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["ok"] is False
        assert result["sql"] == []
        assert result["diagnostic"]["code"] == "ERR-FANOUT-UNPROTECTED"
        assert result["error"] == result["diagnostic"]["message"]

    def test_syntax_error_has_a_code_and_a_position(self, tmp_path, capsys):
        path = _query(tmp_path, "from orders where")
        assert main(["compile", path, "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["diagnostic"]["code"] == "ERR-MISSING-EXPRESSION"
        assert result["diagnostic"]["span"]["line"] == 1
        assert result["error"] == result["diagnostic"]["message"]

    def test_a_bad_setting_value_has_a_code(self, tmp_path, capsys):
        path = _query(tmp_path, "SET week_start = someday; from users")
        assert main(["compile", path, "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert "week_start" in result["error"]
        assert result["diagnostic"]["code"] == "ERR-SETTING-VALUE"

    def test_a_mistyped_option_is_answered_in_json_too(self, tmp_path, capsys):
        path = _query(tmp_path, "from users")
        assert main(["compile", path, "--json", "--bogus"]) == 2
        out, err = capsys.readouterr()
        assert err == ""
        assert json.loads(out) == {
            "ok": False,
            "sql": [],
            "diagnostics": [],
            "error": "unrecognized arguments: --bogus",
        }


class TestCheck:
    def test_ok_prints_no_sql(self, tmp_path, capsys):
        assert main(["check", _query(tmp_path, "from users where active")]) == 0
        out, err = capsys.readouterr()
        assert out == "ok\n"
        assert err == ""

    def test_error(self, tmp_path, capsys):
        assert main(["check", _query(tmp_path, "from orders where")]) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "error[ERR-MISSING-EXPRESSION]" in err

    def test_json_has_no_sql(self, tmp_path, schema_file, capsys):
        path = _query(tmp_path, FANOUT_WARNING)
        assert main(["check", path, "--schema", schema_file, "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert "sql" not in result
        assert result["ok"] is True
        assert [d["code"] for d in result["diagnostics"]] == ["WARN-FANOUT-COUNT-STAR"]


def test_no_command_prints_help(capsys):
    assert main([]) == 2
    assert "compile" in capsys.readouterr().err


def test_python_dash_m():
    done = subprocess.run(
        [sys.executable, "-m", "asql", "compile", "-", "--to", "postgres"],
        input="from users where active",
        capture_output=True,
        text=True,
        check=True,
    )
    assert _same_sql(done.stdout, "SELECT * FROM users WHERE active", "postgres")


class TestRoundFour:
    @pytest.mark.parametrize("text", ["", "-- later", "SET week_start = 'sunday';"])
    def test_an_empty_query_has_a_code_and_a_fix(self, tmp_path, capsys, text):
        assert main(["check", _query(tmp_path, text), "--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["diagnostic"]["code"] == "ERR-EMPTY-QUERY"
        assert "from" in result["diagnostic"]["fix"]

    def test_a_fault_while_registering_a_plugin_is_not_blamed_on_it(
        self, tmp_path, capsys, monkeypatch
    ):
        from asql.dialect import ASQL

        def broken(plugins):
            raise KeyError("a bug in the def parser")

        monkeypatch.setattr(ASQL, "with_plugins", broken)
        plugin = tmp_path / "p.asql"
        plugin.write_text("def f(x) = x + 1")
        path = _query(tmp_path, "from users")
        assert main(["check", path, "--plugin", str(plugin)]) == 70
        assert "internal error (KeyError" in capsys.readouterr().err


class TestConfigFile:
    """The command reads `asql.config.yaml` as a program does with
    `ASQLConfig.load()`: found in the working directory or above it."""

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        (tmp_path / "macros.asql").write_text("def ratio_of(a, b) = a / nullif(b, 0)\n")
        (tmp_path / "asql.config.yaml").write_text(
            "dialect: postgres\n"
            "plugins:\n  - macros.asql\n"
            "compile:\n  week_start: sunday\n"
        )
        work = tmp_path / "queries"
        work.mkdir()
        monkeypatch.chdir(work)
        return tmp_path

    def test_its_plugins_are_loaded(self, project, capsys):
        path = _query(project, "from t select ratio_of(x, y) as r")
        assert main(["compile", path]) == 0
        out = capsys.readouterr().out
        assert "NULLIF" in out and "RATIO_OF" not in out.upper()

    def test_without_the_file_the_call_is_unknown(self, project, capsys):
        path = _query(project, "from t select ratio_of(x, y) as r")
        assert main(["compile", path, "--no-config"]) == 0
        assert "RATIO_OF(x, y)" in capsys.readouterr().out

    def test_its_dialect_is_the_default_target(self, project, capsys):
        import asql

        query = "from t per a first by -b select a, b"
        path = _query(project, query)
        assert main(["compile", path]) == 0
        assert (
            capsys.readouterr().out.strip()
            == (asql.transpile(query, write="postgres")[0])
        )
        assert main(["compile", path, "--to", "duckdb"]) == 0
        assert "QUALIFY" in capsys.readouterr().out

    def test_its_compile_settings_apply(self, project, capsys):
        import asql

        query = "from t select week(d) as w"
        path = _query(project, query)
        assert main(["compile", path, "--to", "duckdb"]) == 0
        sunday = capsys.readouterr().out.strip()
        assert sunday == asql.transpile(query, week_start="sunday")[0]
        assert sunday != asql.transpile(query)[0]

    def test_plugin_option_adds_to_the_file_s(self, project, capsys):
        more = project / "more.asql"
        more.write_text("def twice(a) = a * 2\n")
        path = _query(project, "from t select twice(ratio_of(x, y)) as r")
        assert main(["compile", path, "--plugin", str(more)]) == 0
        out = capsys.readouterr().out
        assert "NULLIF" in out and "* 2" in out

    def test_config_option_names_a_file(self, project, tmp_path, capsys, monkeypatch):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        other = project / "other.yaml"
        other.write_text("dialect: mysql\nplugins: macros.asql\n")
        path = _query(project, "from t select ratio_of(x, y) as r")
        assert main(["compile", path, "--config", str(other)]) == 0
        assert "NULLIF" in capsys.readouterr().out

    def test_the_skill_shows_its_plugins(self, project, capsys):
        assert main(["skill"]) == 0
        assert "ratio_of" in capsys.readouterr().out
        assert main(["skill", "--no-config"]) == 0
        assert "ratio_of" not in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("text", "word"),
        [
            ("compile:\n  week_strat: sunday\n", "week_strat"),
            ("compile:\n  week_start: tuesday\n", "week_start"),
            ("plugins: gone.asql\n", "gone.asql"),
            ("dialect: [\n", "asql.config.yaml"),
            ("dialect: nodialect\n", "nodialect"),
        ],
    )
    def test_a_config_that_is_wrong_is_a_usage_error(self, project, capsys, text, word):
        (project / "asql.config.yaml").write_text(text)
        assert main(["check", _query(project, "from t")]) == 2
        out, err = capsys.readouterr()
        assert out == ""
        assert err.startswith("asql: error: ") and word in err
        assert "Traceback" not in err
        assert main(["check", _query(project, "from t"), "--no-config"]) == 0

    def test_a_missing_config_option_file(self, project, capsys):
        assert main(["check", _query(project, "from t"), "--config", "gone.yaml"]) == 2
        assert "gone.yaml" in capsys.readouterr().err
