"""The playground backend: what each endpoint compiles, returns and refuses.

First found as audit 2026-11-30, V17-V19: the playground backend.

V17: every endpoint compiled statement `[0]` and dropped the rest.
V18: `/api/settings-schema` was a hand-written copy of the settings registry.
V19: the visual endpoints ignored schema and settings; `except Exception`
turned bugs into "your query is wrong" (with ANSI codes); a stub and a debug
endpoint were served.

The endpoints are called through the ASGI app itself, so routing, JSON bodies
and the error handler are the real ones.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import typing as t
from pathlib import Path

import pytest
import sqlglot
from starlette.routing import Route

import asql
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError
from asql.playground import app as _app_object
from asql.playground.schema import playground_schema

app = _app_object
STATIC = Path(asql.__file__).parent / "playground" / "static"
TEMPLATES = Path(asql.__file__).parent / "playground" / "templates"

TWO = "from users\nselect id;\nfrom orders\nselect id"
BROKEN = "from users where ((("


def call(method: str, path: str, body: t.Any = None) -> tuple[int, t.Any]:
    """One request through the ASGI app: (status, decoded JSON body)."""
    payload = b"" if body is None else json.dumps(body).encode()
    sent: list[dict[str, t.Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("test", 1),
        "server": ("test", 80),
    }

    async def receive() -> dict[str, t.Any]:
        return {"type": "http.request", "body": payload, "more_body": False}

    async def send(message: dict[str, t.Any]) -> None:
        sent.append(message)

    try:
        asyncio.run(app(scope, receive, send))
    except Exception:
        # Starlette answers 500 and then re-raises for the server's log.
        if not sent:
            raise
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    raw = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return status, json.loads(raw)


def post(path: str, body: t.Any) -> t.Any:
    status, data = call("POST", path, body)
    assert status == 200, data
    return data


def get(path: str) -> t.Any:
    status, data = call("GET", path)
    assert status == 200, data
    return data


def paths() -> set[str]:
    return {route.path for route in app.routes if isinstance(route, Route)}


# =============================================================================
# V17: every statement, or a clear error
# =============================================================================


class TestEveryStatement:
    def test_compile_returns_every_statement(self) -> None:
        data = post("/api/compile", {"asql": TWO, "dialect": "duckdb"})
        expected = asql.transpile(
            TWO, write="duckdb", pretty=True, schema=playground_schema()
        )
        assert len(expected) == 2
        assert data["sql"] == ";\n\n".join(expected)
        assert "FROM users" in data["sql"]
        assert "FROM orders" in data["sql"]

    def test_compile_of_one_statement_is_unchanged(self) -> None:
        data = post(
            "/api/compile", {"asql": "from users select id", "dialect": "duckdb"}
        )
        assert data == {"sql": "SELECT\n  id\nFROM users"}

    def test_compile_with_inline_set_is_one_statement(self) -> None:
        data = post(
            "/api/compile",
            {
                "asql": "SET week_start = 'sunday';\nfrom users select id",
                "dialect": "duckdb",
            },
        )
        assert data == {"sql": "SELECT\n  id\nFROM users"}

    def test_reverse_compile_returns_every_statement(self) -> None:
        data = post(
            "/api/reverse-compile",
            {"sql": "SELECT a FROM t; SELECT b FROM u", "source_dialect": "duckdb"},
        )
        assert asql.transpile(data["asql"], write="duckdb") == [
            "SELECT a FROM t",
            "SELECT b FROM u",
        ]

    def test_reverse_compile_keeps_what_a_date_difference_counts(self) -> None:
        # By the source dialect: Redshift counts boundaries, Databricks whole
        # months, and Trino's count is not recorded.
        def convert(dialect: str, call: str) -> dict[str, t.Any]:
            return post(
                "/api/reverse-compile",
                {"sql": f"SELECT {call} FROM t", "source_dialect": dialect},
            )

        assert "DATEDIFF(month(e), month(s), MONTH)" in str(
            convert("redshift", "DATEDIFF(month, s, e)")
        )
        assert "DATEDIFF(e, s, MONTH)" in str(
            convert("databricks", "DATEDIFF(MONTH, s, e)")
        )
        assert (
            "no ASQL spelling" in convert("trino", "date_diff('month', s, e)")["error"]
        )

    def test_reverse_compile_ignores_empty_statements(self) -> None:
        data = post(
            "/api/reverse-compile", {"sql": "SELECT a FROM t;;", "source_dialect": ""}
        )
        assert data == {"asql": "from t\nselect a"}

    def test_normalize_returns_every_statement(self) -> None:
        data = post("/api/normalize", {"asql": TWO})
        assert asql.transpile(data["normalized"], write="duckdb") == [
            "SELECT id FROM users",
            "SELECT id FROM orders",
        ]

    def test_normalize_keeps_an_inline_set(self) -> None:
        query = "SET week_start = 'sunday';\nfrom orders\ngroup by week(created_at) (# as n)"
        data = post("/api/normalize", {"asql": query})
        assert asql.transpile(data["normalized"], write="duckdb") == asql.transpile(
            query, write="duckdb"
        )

    def test_normalize_refuses_set_among_several_queries(self) -> None:
        data = post("/api/normalize", {"asql": "SET week_start = 'sunday';\n" + TWO})
        assert "SET" in data["error"]

    def test_visual_parse_refuses_several_statements(self) -> None:
        data = post("/api/visual/parse", {"asql": TWO})
        assert data["success"] is False
        assert "2 statements" in data["error"]

    def test_visual_parse_takes_set_and_a_query(self) -> None:
        data = post(
            "/api/visual/parse", {"asql": "SET week_start = 'sunday';\nfrom users"}
        )
        assert data["success"] is True, data
        assert data["query"][0]["from"]["table"] == "users"

    def test_visual_parse_sql_refuses_several_statements(self) -> None:
        data = post(
            "/api/visual/parse-sql",
            {"sql": "SELECT a FROM t; SELECT b FROM u", "dialect": "duckdb"},
        )
        assert data["success"] is False
        assert "2 statements" in data["error"]


# =============================================================================
# V18: the settings schema is the registry
# =============================================================================


def _fields() -> dict[str, dict[str, t.Any]]:
    schema = get("/api/settings-schema")
    assert set(schema) == {"compile", "style"}
    found: dict[str, dict[str, t.Any]] = {}
    for group, section in schema.items():
        assert section["title"]
        assert section["description"]
        for field in section["fields"]:
            assert field["name"] not in found
            found[field["name"]] = {**field, "group": group}
    return found


class TestSettingsSchema:
    def test_lists_every_setting_the_modal_can_edit(self) -> None:
        editable = {
            name
            for name, setting in ASQL.REGISTRY.settings.items()
            if setting.boolean or setting.choices
        }
        assert set(_fields()) == editable
        assert {"fanout_protection", "auto_spine", "squash_empty_ctes"} <= editable

    def test_defaults_groups_and_choices_are_the_registrys(self) -> None:
        for name, field in _fields().items():
            setting = ASQL.REGISTRY.settings[name]
            assert field["default"] == setting.default, name
            assert field["group"] == setting.group, name
            if setting.boolean:
                assert field["type"] == "boolean", name
            else:
                assert field["type"] == "select", name
                values = [
                    option["value"] if isinstance(option, dict) else option
                    for option in field["options"]
                ]
                assert values == list(setting.choices), name

    def test_ignore_aliases_default_did_drift(self) -> None:
        assert _fields()["ignore_aliases"]["default"] is False

    def test_every_field_has_a_label_and_a_description(self) -> None:
        for name, field in _fields().items():
            assert field["label"], name
            assert field["description"], name

    def test_page_takes_its_defaults_from_the_endpoint(self) -> None:
        script = (STATIC / "playground.js").read_text()
        # A setting that never existed, from the hand-written copy of defaults.
        assert "invent_join_keys" not in script
        assert "week_start: 'monday'" not in script

    def test_a_default_sent_back_is_accepted(self) -> None:
        defaults = {
            name: field["default"]
            for name, field in _fields().items()
            if field["group"] == "compile"
        }
        data = post(
            "/api/compile",
            {"asql": "from users select id", "dialect": "duckdb", "settings": defaults},
        )
        assert "error" not in data, data


# =============================================================================
# V19: visual endpoints, errors, dead endpoints
# =============================================================================

EXCEPT_QUERY = [
    {
        "from": {"table": "users"},
        "transforms": [{"type": "except", "columns": ["email"]}],
    }
]
WEEK_QUERY = [
    {
        "from": {"table": "orders"},
        "transforms": [{"type": "raw", "asql": "select week(created_at) as w"}],
    }
]


class TestVisualEndpointsUseSchemaAndSettings:
    def test_transpile_compiles_against_the_playground_schema(self) -> None:
        # PostgreSQL has no `* EXCLUDE`: the columns come from the schema.
        data = post(
            "/api/visual/transpile",
            {"query": EXCEPT_QUERY, "target_dialect": "postgres"},
        )
        assert data["success"] is True, data
        assert "email" not in data["sql"]
        assert (
            data["sql"]
            == asql.transpile(
                data["asql"], write="postgres", schema=playground_schema()
            )[0]
        )

    def test_transpile_applies_settings(self) -> None:
        body = {"query": WEEK_QUERY, "target_dialect": "duckdb"}
        monday = post("/api/visual/transpile", body)
        sunday = post(
            "/api/visual/transpile", {**body, "settings": {"week_start": "sunday"}}
        )
        assert monday["success"] and sunday["success"], (monday, sunday)
        assert monday["sql"] != sunday["sql"]
        assert (
            sunday["sql"]
            == asql.transpile(sunday["asql"], write="duckdb", week_start="sunday")[0]
        )

    def test_transpile_reports_an_invalid_setting(self) -> None:
        data = post(
            "/api/visual/transpile",
            {"query": WEEK_QUERY, "settings": {"week_start": "friday"}},
        )
        assert data["success"] is False
        assert "week_start" in data["error"]

    def test_parse_applies_settings(self) -> None:
        body = {"asql": "from orders\n& users"}
        assert post("/api/visual/parse", body)["success"] is False
        data = post(
            "/api/visual/parse", {**body, "settings": {"infer_join_keys": True}}
        )
        assert data["success"] is True, data

    def test_parse_uses_a_given_schema(self) -> None:
        data = post(
            "/api/visual/parse",
            {"asql": "from things", "schema": {"things": {"x": "INT"}}},
        )
        assert data["success"] is True, data
        assert data["query"][0]["from"]["output_columns"] == [
            {"name": "x", "type": "INT", "table": "things"}
        ]

    def test_each_step_has_the_columns_of_the_rows_it_gives(self) -> None:
        """`output_columns` on the source and on every transform: what the
        editor offers in the dropdowns of the step after it."""
        schema = {
            "orders": {"id": "INT", "user_id": "INT", "amount": "DOUBLE"},
            "users": {"id": "INT", "country": "TEXT"},
        }
        query = [
            {
                "from": {"table": "orders"},
                "transforms": [
                    {"type": "where", "condition": "amount > 10"},
                    {
                        "type": "join",
                        "join_type": "inner",
                        "table": "users",
                        "on": "orders.user_id = users.id",
                    },
                    {
                        "type": "group_by",
                        "dimensions": ["users.country"],
                        "aggregates": [{"expression": "sum(amount)", "name": "total"}],
                    },
                    {"type": "select", "columns": ["total"]},
                    {"type": "limit", "count": "5"},
                ],
            }
        ]
        data = post("/api/visual/transpile", {"query": query, "schema": schema})
        assert data["success"] is True, data
        (pipeline,) = data["enriched_query"]

        def names(holder: dict[str, t.Any]) -> list[str]:
            return [column["name"] for column in holder["output_columns"]]

        orders = ["id", "user_id", "amount"]
        assert names(pipeline["from"]) == orders
        assert [names(step) for step in pipeline["transforms"]] == [
            orders,
            [*orders, "id", "country"],
            ["country", "total"],
            ["total"],
            ["total"],
        ]
        # Nothing else of the query comes back changed.
        returned = {
            **pipeline,
            "from": {"table": pipeline["from"]["table"]},
            "transforms": [
                {key: value for key, value in step.items() if key != "output_columns"}
                for step in pipeline["transforms"]
            ],
        }
        assert [returned] == query

    def test_parse_sql_types_columns_from_the_playground_schema(self) -> None:
        data = post(
            "/api/visual/parse-sql",
            {"sql": "SELECT id FROM users", "dialect": "duckdb"},
        )
        assert data["success"] is True, data
        columns = data["query"][0]["from"]["output_columns"]
        assert {"name": "email", "type": "VARCHAR", "table": "users"} in columns


class TestErrors:
    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/compile", {"asql": BROKEN, "dialect": "duckdb"}),
            ("/api/normalize", {"asql": BROKEN}),
            ("/api/reverse-compile", {"sql": "SELECT (((", "source_dialect": "duckdb"}),
            ("/api/visual/parse", {"asql": BROKEN}),
            ("/api/visual/parse-sql", {"sql": "SELECT (((", "dialect": "duckdb"}),
            (
                "/api/visual/transpile",
                {
                    "query": [
                        {
                            "from": {"table": "users"},
                            "transforms": [{"type": "where", "condition": "((("}],
                        }
                    ]
                },
            ),
        ],
    )
    def test_user_errors_carry_no_ansi_codes(self, path: str, body: t.Any) -> None:
        data = post(path, body)
        assert data.get("success") is not True
        assert data["error"]
        assert "\x1b" not in data["error"]
        assert "line" in data["error"].lower()  # the position survives

    def test_asql_errors_are_user_errors(self) -> None:
        data = post(
            "/api/visual/transpile",
            {"query": [{"from": {"table": "users"}, "transforms": [{"type": "nope"}]}]},
        )
        assert data["success"] is False
        assert "nope" in data["error"]

    def test_unknown_dialect_is_a_user_error(self) -> None:
        data = post("/api/compile", {"asql": "from users", "dialect": "nosuchdb"})
        assert "nosuchdb" in data["error"]

    @pytest.mark.parametrize(
        ("path", "body", "patched"),
        [
            ("/api/compile", {"asql": "from users", "dialect": "duckdb"}, "asql"),
            (
                "/api/visual/transpile",
                {"query": [{"from": {"table": "users"}, "transforms": []}]},
                "json_to_asql",
            ),
            (
                "/api/visual/compile",
                {"query": [{"from": {"table": "users"}, "transforms": []}]},
                "json_to_asql",
            ),
        ],
    )
    def test_a_bug_is_a_500_not_a_query_error(
        self, monkeypatch: pytest.MonkeyPatch, path: str, body: t.Any, patched: str
    ) -> None:
        import importlib

        module = importlib.import_module("asql.playground.app")

        def bug(*args: t.Any, **kwargs: t.Any) -> t.NoReturn:
            raise KeyError("a bug in asql")

        if patched == "asql":
            monkeypatch.setattr(module.asql, "transpile", bug)
            monkeypatch.setattr(module.asql, "compile", bug)
        else:
            monkeypatch.setattr(module, patched, bug)
        status, data = call("POST", path, body)
        assert status == 500
        assert data["success"] is False
        assert "KeyError" in data["error"]
        assert "bug" in data["error"].lower()

    def test_a_refused_clause_is_reported_as_such(self) -> None:
        sql = "SELECT * FROM t NATURAL JOIN u"
        data = post("/api/reverse-compile", {"sql": sql, "source_dialect": "duckdb"})
        with pytest.raises(ASQLCompilationError) as error:
            sqlglot.transpile(sql, read="duckdb", write="asql")
        assert str(error.value) in data["error"]


class TestRemovedEndpoints:
    def test_debug_endpoint_is_gone(self) -> None:
        assert "/api/debug/examples-path" not in paths()
        assert not any("debug" in path for path in paths())

    def test_dialect_detection_stub_is_gone(self) -> None:
        assert "/api/detect-dialect" not in paths()
        for name in ("playground.js", "visual-editor-v2/visual-editor.js"):
            assert "detect-dialect" not in (STATIC / name).read_text()

    def test_page_does_not_promise_detection(self) -> None:
        status, _ = call("GET", "/api/schema/tables")
        assert status == 200
        html = (TEMPLATES / "index.html").read_text()
        assert "detected-dialect" not in html
        from asql.playground.app import get_dialect_options

        labels = [option["label"] for option in get_dialect_options("from")]
        assert not any("detect" in label.lower() for label in labels)


# =============================================================================
# Diagnostics: warnings with the SQL, the coded form of an error beside its text
# =============================================================================


class TestDiagnostics:
    def test_compile_returns_warnings_with_the_sql(self) -> None:
        # `mystery` is not in the playground schema, so its column has no type.
        data = post(
            "/api/compile",
            {"asql": "from mystery where seen_at >= 7 days ago", "dialect": "bigquery"},
        )
        assert "CURRENT_TIMESTAMP" in data["sql"]
        (warning,) = data["diagnostics"]
        assert warning["code"] == "WARN-RELATIVE-DATE-TYPE-UNKNOWN"
        assert warning["span"] == {"line": 1, "column": 20}
        assert "relative_date_type" in warning["fix"]

    def test_no_diagnostics_key_without_warnings(self) -> None:
        data = post(
            "/api/compile",
            {
                "asql": "from users where created_at >= 7 days ago",
                "dialect": "bigquery",
            },
        )
        assert "diagnostics" not in data

    def test_a_coded_error_has_its_diagnostic_beside_the_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib

        from .diagnostic_cases.fanout_and_dates import CASES, fanout_schema

        module = importlib.import_module("asql.playground.app")
        monkeypatch.setattr(module, "playground_schema", fanout_schema)
        data = post(
            "/api/compile",
            {"asql": CASES["ERR-FANOUT-UNPROTECTED"]["sql"], "dialect": "duckdb"},
        )
        assert set(data) == {"error", "diagnostic"}
        # Labelled once: the rendered form already says `error[CODE]`.
        assert data["error"].startswith("error[ERR-FANOUT-UNPROTECTED]: ")
        assert "Fix: " in data["error"]
        assert data["diagnostic"]["code"] == "ERR-FANOUT-UNPROTECTED"
        assert data["diagnostic"]["fields"]["many"] == "order_items"

    def test_a_bad_setting_value_has_a_code(self) -> None:
        data = post(
            "/api/compile",
            {"asql": "SET week_start = someday; from users", "dialect": "duckdb"},
        )
        assert set(data) == {"error", "diagnostic"}
        assert data["diagnostic"]["code"] == "ERR-SETTING-VALUE"

    def test_a_syntax_error_has_a_code_and_a_position(self) -> None:
        data = post(
            "/api/compile", {"asql": "from users\nselect (", "dialect": "duckdb"}
        )
        assert data["diagnostic"]["code"] == "ERR-SYNTAX"
        assert data["diagnostic"]["span"]["line"] == 2
        data = post("/api/compile", {"asql": "from users limit", "dialect": "duckdb"})
        assert data["diagnostic"]["code"] == "ERR-MISSING-NUMBER"
        assert data["diagnostic"]["span"] == {"line": 1, "column": 12}


class TestEveryEndpointSendsTheDiagnostic:
    """An error with a code has its `diagnostic` beside `error` from every
    endpoint that answers a query, not from `/api/compile` alone."""

    @pytest.mark.parametrize(
        ("path", "body", "code"),
        [
            ("/api/normalize", {"asql": "from users limit"}, "ERR-MISSING-NUMBER"),
            # No site of ours saw this one: the generic code, with a position.
            ("/api/normalize", {"asql": "from users select ("}, "ERR-SYNTAX"),
            (
                "/api/reverse-compile",
                {"sql": "SELECT * FROM a SEMI JOIN b ON a.id = b.id"},
                "ERR-SQL-JOIN-KIND",
            ),
            ("/api/reverse-compile", {"sql": "SELECT ((("}, "ERR-SYNTAX"),
            (
                "/api/visual/parse",
                {"asql": "from users where"},
                "ERR-MISSING-EXPRESSION",
            ),
            (
                "/api/visual/parse-sql",
                {"sql": "SELECT (((", "dialect": "duckdb"},
                "ERR-SYNTAX",
            ),
            (
                "/api/visual/compile",
                {
                    "query": [
                        {
                            "from": {"table": "users"},
                            "transforms": [{"type": "cohort"}],
                        }
                    ]
                },
                "ERR-JSON-UNKNOWN-TYPE",
            ),
            (
                "/api/visual/transpile",
                {
                    "query": [
                        {
                            "from": {"table": "users"},
                            "transforms": [{"type": "raw", "asql": "limit"}],
                        }
                    ]
                },
                "ERR-MISSING-NUMBER",
            ),
        ],
    )
    def test_error_has_its_diagnostic(self, path: str, body: t.Any, code: str) -> None:
        data = post(path, body)
        assert data["error"]
        assert data["diagnostic"]["code"] == code
        assert data["diagnostic"]["fix"]
        if path.startswith("/api/visual"):
            assert data["success"] is False

    def test_visual_transpile_returns_warnings(self) -> None:
        data = post(
            "/api/visual/transpile",
            {
                "query": [
                    {
                        "from": {"table": "mystery"},
                        "transforms": [
                            {"type": "raw", "asql": "where seen_at >= 7 days ago"}
                        ],
                    }
                ],
                "target_dialect": "bigquery",
            },
        )
        assert data["success"] is True
        (warning,) = data["diagnostics"]
        assert warning["code"] == "WARN-RELATIVE-DATE-TYPE-UNKNOWN"

    def test_visual_transpile_has_no_diagnostics_key_without_warnings(self) -> None:
        data = post("/api/visual/transpile", {"query": [{"from": {"table": "users"}}]})
        assert data["success"] is True
        assert "diagnostics" not in data

    def test_the_banner_shows_the_position(self) -> None:
        script = (STATIC / "playground.js").read_text()
        assert "showError(data.error, data.diagnostic)" in script
        assert "line ${span.line}, column ${span.column}" in script


class TestUnclosedQuoteAndVisualBanner:
    @pytest.mark.parametrize(
        ("path", "body"),
        [
            (
                "/api/compile",
                {"asql": "from users\nwhere name = 'x", "dialect": "duckdb"},
            ),
            ("/api/normalize", {"asql": "from users\nwhere name = 'x"}),
            ("/api/reverse-compile", {"sql": "SELECT *\nFROM t WHERE a = 'x"}),
            ("/api/visual/parse", {"asql": "from users\nwhere name = 'x"}),
            (
                "/api/visual/parse-sql",
                {"sql": "SELECT *\nFROM t WHERE a = 'x", "dialect": "duckdb"},
            ),
        ],
    )
    def test_an_unclosed_quote_has_its_diagnostic(self, path: str, body: t.Any) -> None:
        data = post(path, body)
        assert data["diagnostic"]["code"] == "ERR-UNCLOSED-QUOTE"
        assert data["diagnostic"]["span"]["line"] == 2

    def test_the_visual_editor_shows_what_transpile_returns(self) -> None:
        script = (STATIC / "playground.js").read_text()
        call = script.index("fetch('/api/visual/transpile'")
        handler = script[call : call + 4000]
        assert "showWarnings(data.diagnostics)" in handler
        assert (
            "showGlobalError(data.error || 'Transpile failed', data.diagnostic)"
            in handler
        )
        # One banner helper for both editors, defined where both can reach it.
        assert script.count("function showWarnings(") == 1
        assert "const showWarnings" not in script


class TestJsonSourceMessage:
    @pytest.mark.parametrize(
        ("pipeline", "says"),
        [
            ({"transforms": []}, "it has no `from`"),
            ({"from": "orders"}, 'its `from` is "orders", which names no table'),
            ({"from": {}}, "its `from` is {}, which names no table"),
        ],
    )
    def test_no_source_says_what_from_is(self, pipeline: t.Any, says: str) -> None:
        data = post("/api/visual/compile", {"query": [{**pipeline, "x": 1}]})
        assert data["diagnostic"]["code"] == "ERR-JSON-NO-SOURCE"
        assert says in data["diagnostic"]["message"]


class TestACompileCannotStallTheServer:
    """PR #34 review, finding 4: a few lines of `def` could take minutes, in
    a coroutine, so every other request waited for it."""

    # Seconds. The slowest of these takes about 0.7 s on a laptop;
    # CI runners can be slower; 5 s still proves the fix (vs the 11+ s before).
    QUICK = 5.0

    BOMB = "\n".join(
        [
            "def f0(x) = x + 1",
            *(f"def f{i}(x) = f{i - 1}(x) + f{i - 1}(x)" for i in range(1, 31)),
            "from users select f30(id) as y",
        ]
    )

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/compile", {"asql": BOMB, "dialect": "duckdb"}),
            ("/api/normalize", {"asql": BOMB}),
            ("/api/visual/parse", {"asql": BOMB}),
        ],
    )
    def test_multiplying_definitions_are_a_quick_user_error(
        self, path: str, body: t.Any
    ) -> None:
        start = time.perf_counter()
        status, answer = call("POST", path, body)
        assert time.perf_counter() - start < self.QUICK
        assert status == 200
        assert "max_def_expansion" in answer["error"]

    @pytest.mark.parametrize("path", ["/api/compile", "/api/visual/parse"])
    def test_a_request_cannot_set_the_limit(self, path: str) -> None:
        body = {"asql": "from users", "settings": {"max_def_expansion": 0}}
        _, answer = call("POST", path, body)
        assert "set by the server" in answer["error"]
        assert answer["diagnostic"]["code"] == "ERR-REQUEST-SERVER-SETTING"

    # sqlglot reads settings out of a dialect string ("asql, name=value"), so
    # every parameter that names a dialect, read or written, takes a bare name
    # (PR #34 re-review).
    DIALECT_PARAMETERS = (
        ("/api/compile", {"asql": "from users"}, "dialect"),
        ("/api/reverse-compile", {"sql": "from users"}, "source_dialect"),
        ("/api/visual/parse-sql", {"sql": "from users"}, "dialect"),
        (
            "/api/visual/transpile",
            {"query": [{"from": {"table": "users"}, "transforms": []}]},
            "target_dialect",
        ),
    )

    @pytest.mark.parametrize(("path", "body", "parameter"), DIALECT_PARAMETERS)
    @pytest.mark.parametrize(
        "dialect",
        [
            "asql, max_def_expansion=0",
            "asql,max_def_expansion=1000000000",
            "duckdb, normalization_strategy=case_sensitive",
            "asql, auto_spine=false",
            "asql ",
        ],
    )
    def test_a_dialect_name_carries_no_settings(
        self, path: str, body: dict[str, t.Any], parameter: str, dialect: str
    ) -> None:
        status, answer = call("POST", path, {**body, parameter: dialect})
        assert status == 200
        assert "is not a dialect name" in answer["error"]
        assert answer["diagnostic"]["code"] == "ERR-REQUEST-DIALECT-NAME"

    @pytest.mark.parametrize(("path", "body", "parameter"), DIALECT_PARAMETERS)
    @pytest.mark.parametrize("dialect", ["asql", "duckdb", "tsql", ""])
    def test_a_bare_dialect_name_is_taken(
        self, path: str, body: dict[str, t.Any], parameter: str, dialect: str
    ) -> None:
        status, answer = call("POST", path, {**body, parameter: dialect})
        assert status == 200
        assert "error" not in answer, answer

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/reverse-compile", {"sql": BOMB, "source_dialect": "asql"}),
            ("/api/visual/parse-sql", {"sql": BOMB, "dialect": "asql"}),
        ],
    )
    def test_asql_read_as_sql_has_the_limit_too(self, path: str, body: t.Any) -> None:
        start = time.perf_counter()
        status, answer = call("POST", path, body)
        assert time.perf_counter() - start < self.QUICK
        assert status == 200
        assert "max_def_expansion" in answer["error"]

    def test_the_limit_is_not_in_the_settings_form(self) -> None:
        _, schema = call("GET", "/api/settings-schema")
        assert "max_def_expansion" not in json.dumps(schema)

    def test_compiling_endpoints_run_off_the_event_loop(self) -> None:
        # FastAPI runs a plain function in a worker thread; a coroutine that
        # compiles holds the event loop, and with it every other request.
        compiling = {
            "/api/compile",
            "/api/reverse-compile",
            "/api/normalize",
            "/api/visual/parse",
            "/api/visual/parse-sql",
            "/api/visual/compile",
            "/api/visual/transpile",
        }
        endpoints = {
            route.path: route.endpoint
            for route in app.routes
            if isinstance(route, Route) and route.path in compiling
        }
        assert set(endpoints) == compiling
        for path, endpoint in endpoints.items():
            assert not inspect.iscoroutinefunction(endpoint), path
