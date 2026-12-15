"""HTTP and MCP adapters forward expected_draft_revision for seal_and_send, cancel_send and release_send."""

from __future__ import annotations

import importlib
import sys
import types
from typing import Any

import pytest

from mailclient import mail
from mailclient.mail.http.shapes import CONTRACT_SCHEMA

MALFORMED_FORM = ["0", "-1", "1.5", "abc", "true", " 2", "²", "9" * 4301, 0, -4, True, 2.0, [1]]
MALFORMED_JSON = ["3", "", 0, -1, True, False, 1.5, [3], {"rev": 3}]


class FakeRequest:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    fake_frappe: Any = types.ModuleType("frappe")
    fake_frappe.whitelist = lambda *a, **k: (lambda fn: fn)
    fake_frappe.local = types.SimpleNamespace(request=FakeRequest({}), response={})
    monkeypatch.setitem(sys.modules, "frappe", fake_frappe)
    for name in ("mailclient.mail.http.routes", "mailclient.mail.mcp.server"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    recorded: list[tuple[str, dict[str, Any]]] = []

    def recorder(name: str) -> Any:
        def facade(**kwargs: Any) -> dict[str, Any]:
            recorded.append((name, kwargs))
            return {"facade": name}

        return facade

    monkeypatch.setattr(mail, "cancel_queued_send", recorder("cancel"), raising=False)
    monkeypatch.setattr(mail, "release_sealed_draft", recorder("release"), raising=False)
    monkeypatch.setattr(mail, "seal_and_queue_draft", recorder("seal"), raising=False)
    return recorded


def _routes() -> Any:
    return importlib.import_module("mailclient.mail.http.routes")


def _mcp_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    server = importlib.import_module("mailclient.mail.mcp.server")
    response = server.process_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    result: dict[str, Any] = response["result"]
    return result


def test_contract_declares_optional_positive_revision() -> None:
    ops = {op["name"]: op["input_schema"] for op in CONTRACT_SCHEMA["operations"]}
    for name in ("seal_and_send", "cancel_send", "release_send"):
        assert ops[name]["properties"]["expected_draft_revision"] == {"type": "integer", "minimum": 1}
        assert ops[name]["required"] == ["draft_id"]


def test_http_omitted_revision_forwards_none_for_older_clients(calls: list[tuple[str, dict[str, Any]]]) -> None:
    routes = _routes()
    assert routes.cancel_send(draft_id="DR-1") == {"ok": True, "data": {"facade": "cancel"}}
    assert routes.release_send(draft_id="DR-1", force_immediate="1", expected_draft_revision="") == {
        "ok": True,
        "data": {"facade": "release"},
    }
    assert calls == [
        ("cancel", {"draft_id": "DR-1", "expected_draft_revision": None, "via": "human_ui"}),
        (
            "release",
            {"draft_id": "DR-1", "force_immediate": True, "expected_draft_revision": None, "via": "human_ui"},
        ),
    ]


def test_http_accepts_form_string_and_json_integer(calls: list[tuple[str, dict[str, Any]]]) -> None:
    routes = _routes()
    routes.cancel_send(draft_id="DR-1", expected_draft_revision="4")
    routes.release_send(draft_id="DR-1", expected_draft_revision=12)
    assert [kwargs["expected_draft_revision"] for _, kwargs in calls] == [4, 12]
    assert calls[1][1]["force_immediate"] is False


@pytest.mark.parametrize("value", MALFORMED_FORM)
@pytest.mark.parametrize("route", ["seal_and_send", "cancel_send", "release_send"])
def test_http_rejects_malformed_revision_before_facade(
    calls: list[tuple[str, dict[str, Any]]], route: str, value: Any
) -> None:
    import frappe

    result = getattr(_routes(), route)(draft_id="DR-1", expected_draft_revision=value)
    assert result == {
        "ok": False,
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "expected_draft_revision must be a positive integer.",
            "details": {"field": "expected_draft_revision"},
        },
    }
    assert frappe.local.response["http_status_code"] == 400
    assert calls == []


def test_http_bearer_auth_still_forwards_mcp_via(calls: list[tuple[str, dict[str, Any]]]) -> None:
    import frappe

    frappe.local.request = FakeRequest({"Authorization": "token abc:def", "X-Mailclient-Via": "human_ui"})
    _routes().release_send(draft_id="DR-1", expected_draft_revision="2")
    assert calls == [
        ("release", {"draft_id": "DR-1", "force_immediate": False, "expected_draft_revision": 2, "via": "mcp"})
    ]


def test_mcp_forwards_revision_and_agent_via(calls: list[tuple[str, dict[str, Any]]]) -> None:
    assert _mcp_call("mail.cancel_send", {"draft_id": "DR-1"})["isError"] is False
    assert _mcp_call("mail.release_send", {"draft_id": "DR-1", "expected_draft_revision": 9})["isError"] is False
    assert _mcp_call("mail.cancel_send", {"draft_id": "DR-1", "expected_draft_revision": None})["isError"] is False
    assert calls == [
        ("cancel", {"draft_id": "DR-1", "expected_draft_revision": None, "via": "mcp"}),
        ("release", {"draft_id": "DR-1", "force_immediate": False, "expected_draft_revision": 9, "via": "mcp"}),
        ("cancel", {"draft_id": "DR-1", "expected_draft_revision": None, "via": "mcp"}),
    ]


@pytest.mark.parametrize("value", MALFORMED_JSON)
@pytest.mark.parametrize("tool", ["mail.seal_and_send", "mail.cancel_send", "mail.release_send"])
def test_mcp_rejects_malformed_revision_before_facade(
    calls: list[tuple[str, dict[str, Any]]], tool: str, value: Any
) -> None:
    result = _mcp_call(tool, {"draft_id": "DR-1", "expected_draft_revision": value})
    assert result["isError"] is True
    assert result["structuredContent"] == {
        "code": "VALIDATION_ERROR",
        "message": "expected_draft_revision must be a positive integer.",
        "details": {"field": "expected_draft_revision"},
    }
    assert calls == []


def test_mcp_tools_list_advertises_revision(calls: list[tuple[str, dict[str, Any]]]) -> None:
    server = importlib.import_module("mailclient.mail.mcp.server")
    tools = {tool["name"]: tool["inputSchema"] for tool in server._tool_definitions()}
    assert tools["mail.release_send"]["properties"]["expected_draft_revision"]["minimum"] == 1


def test_seal_forwards_revision_through_http_and_mcp(calls: list[tuple[str, dict[str, Any]]]) -> None:
    routes = _routes()
    routes.seal_and_send(draft_id="DR-1")
    routes.seal_and_send(draft_id="DR-1", expected_payload_sha256="abc", expected_draft_revision="")
    routes.seal_and_send(draft_id="DR-1", expected_draft_revision="3")
    assert _mcp_call("mail.seal_and_send", {"draft_id": "DR-1", "expected_draft_revision": 4})["isError"] is False
    assert _mcp_call("mail.seal_and_send", {"draft_id": "DR-1"})["isError"] is False
    seal = {"draft_id": "DR-1", "undo_window_seconds": 5, "expected_payload_sha256": None}
    assert calls == [
        ("seal", {**seal, "expected_draft_revision": None, "via": "human_ui"}),
        ("seal", {**seal, "expected_payload_sha256": "abc", "expected_draft_revision": None, "via": "human_ui"}),
        ("seal", {**seal, "expected_draft_revision": 3, "via": "human_ui"}),
        ("seal", {**seal, "expected_draft_revision": 4, "via": "mcp"}),
        ("seal", {**seal, "expected_draft_revision": None, "via": "mcp"}),
    ]
