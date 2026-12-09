"""Unit tests for get_boot_context (SSR web, desktop session auth, and MCP CSRF isolation)."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from mailclient.mail._core.errors import AccountAccessDeniedError


def _install_fake_frappe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_user: str,
    csrf_token: str = "csrf-secret-123",
    teammates: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    commits = {"count": 0}

    fake_frappe: Any = types.ModuleType("frappe")
    fake_apps: Any = types.ModuleType("frappe.apps")

    def get_apps() -> list[dict[str, Any]]:
        return [
            {
                "name": "mailclient",
                "title": "Mail",
                "logo": "/assets/mailclient/frontend/favicon.svg",
                "route": "/mailclient",
            },
            {
                "name": "erpnext",
                "title": "ERPNext",
                "logo": "/assets/erpnext/images/erpnext-logo.svg",
                "route": "/app/home",
            },
        ]

    fake_apps.get_apps = get_apps
    fake_frappe.apps = fake_apps

    class FakeSession:
        user = session_user

    class FakeLocal:
        site = "mailclient.localhost"

    class FakeSessions:
        @staticmethod
        def get_csrf_token() -> str:
            return csrf_token

    class FakeDB:
        @staticmethod
        def commit() -> None:
            commits["count"] += 1

        @staticmethod
        def get_value(doctype: str, filters: Any, fieldname: str) -> Any:
            if doctype == "User" and fieldname == "full_name":
                return "Alice Example"
            if doctype == "User" and fieldname == "user_image":
                return "/files/alice.png"
            if doctype == "DefaultValue":
                return '{"enableSplitInbox": true}'
            return None

        @staticmethod
        def get_single_value(doctype: str, fieldname: str) -> Any:
            if doctype == "Website Settings" and fieldname == "app_name":
                return "Cyberheld"
            if doctype == "Navbar Settings" and fieldname == "app_logo":
                return "/files/logo.svg"
            return ""

    def get_all(doctype: str, **kwargs: Any) -> list[dict[str, Any]]:
        if doctype == "User":
            return teammates if teammates is not None else [
                {"name": "alice@acme.example", "full_name": "Alice Example", "user_image": ""},
                {"name": "bob@acme.example", "full_name": "Bob Example", "user_image": ""},
            ]
        return []

    fake_frappe.session = FakeSession()
    fake_frappe.local = FakeLocal()
    fake_frappe.sessions = FakeSessions()
    fake_frappe.db = FakeDB()
    fake_frappe.get_all = get_all

    monkeypatch.setitem(sys.modules, "frappe", fake_frappe)
    monkeypatch.setitem(sys.modules, "frappe.apps", fake_apps)
    return commits


def test_get_boot_context_returns_full_payload_and_csrf_for_human_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commits = _install_fake_frappe(monkeypatch, session_user="alice@acme.example")
    sys.modules.pop("mailclient.mail._core.boot", None)
    sys.modules.pop("mailclient.mail._core.preferences", None)

    from mailclient.mail._core.boot import get_boot_context

    boot = get_boot_context(include_csrf=True)
    assert boot["user"] == "alice@acme.example"
    assert boot["user_full_name"] == "Alice Example"
    assert boot["brand_name"] == "Cyberheld"
    assert boot["brand_logo"] == "/files/logo.svg"
    assert boot["csrf_token"] == "csrf-secret-123"
    assert boot["sitename"] == "mailclient.localhost"
    assert boot["user_settings"] == {"enableSplitInbox": True}
    assert len(boot["apps"]) == 3
    assert any(app["route"] == "/app" for app in boot["apps"])
    assert len(boot["teammates"]) == 2
    assert commits["count"] == 1


def test_get_boot_context_omits_csrf_when_disabled_for_mcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commits = _install_fake_frappe(monkeypatch, session_user="agent-triage@acme.example")
    sys.modules.pop("mailclient.mail._core.boot", None)
    sys.modules.pop("mailclient.mail._core.preferences", None)

    from mailclient.mail._core.boot import get_boot_context

    boot = get_boot_context(include_csrf=False)
    assert boot["user"] == "agent-triage@acme.example"
    assert boot["csrf_token"] == ""
    assert commits["count"] == 0


def test_get_boot_context_rejects_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_frappe(monkeypatch, session_user="Guest")
    sys.modules.pop("mailclient.mail._core.boot", None)
    sys.modules.pop("mailclient.mail._core.preferences", None)

    from mailclient.mail._core.boot import get_boot_context

    with pytest.raises(AccountAccessDeniedError):
        get_boot_context(include_csrf=True)
