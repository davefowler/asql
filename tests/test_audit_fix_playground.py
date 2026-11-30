"""Audit 2026-11-30, V17-V19: the playground backend.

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
import json
import typing as t
from pathlib import Path

from starlette.routing import Route

import asql
from asql.dialect import ASQL
from asql.playground import app as _app_object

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
