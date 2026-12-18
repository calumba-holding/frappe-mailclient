"""Restoring historical Sent copies requires a human and an account-specific preview."""

from __future__ import annotations

import importlib
import sys
import types
from typing import Any
from unittest.mock import Mock

import pytest

from mailclient import mail


@pytest.fixture
def restore(monkeypatch: pytest.MonkeyPatch) -> Any:
    frappe: Any = types.ModuleType("frappe")
    frappe.whitelist = lambda **kw: lambda func: func
    frappe.local = types.SimpleNamespace(request=types.SimpleNamespace(headers={}), response={})
    frappe.session = types.SimpleNamespace(user="Alice")
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    worker = Mock(return_value={"missing": 2, "digest": "a" * 64})
    monkeypatch.setitem(sys.modules, "mailclient.mail._core.sent_backfill", types.SimpleNamespace(backfill_sent=worker))
    for module in ("mailclient.mail.http.routes", "mailclient.mail.mcp.server", "mailclient.mail._core.imap_sync"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    sync = importlib.import_module("mailclient.mail._core.imap_sync")
    monkeypatch.setattr(sync, "is_agent_user", lambda user: user == "Agent")
    grant = Mock(return_value={"enable_incoming": True, "enabled_in_mailclient": True})
    monkeypatch.setattr(sync, "assert_account_access", grant)
    monkeypatch.setitem(mail.__dict__, "restore_sent", sync.restore_sent)
    return types.SimpleNamespace(
        http=importlib.import_module("mailclient.mail.http.routes").restore_sent,
        mcp=importlib.import_module("mailclient.mail.mcp.server")._dispatch_tool,
        frappe=frappe, worker=worker, grant=grant,
    )


def test_restore_scoped_to_session_sealer_and_preview(restore: Any) -> None:
    report = restore.http("Support")["data"]
    restore.grant.assert_called_once_with("Support", user="Alice", require_outgoing=True)
    restore.worker.assert_called_once_with(
        email_account="Support", sealed_by="Alice", dry_run=True, expected_digest=None,
    )
    assert restore.http("Support", action="restore", digest=report["digest"])["ok"]
    restore.worker.assert_called_with(
        email_account="Support", sealed_by="Alice", dry_run=False, expected_digest=report["digest"],
    )


def test_restore_denies_automation_and_ungranted_accounts(restore: Any) -> None:
    with pytest.raises(mail.PolicyDeniedError):
        restore.mcp("mail.restore_sent", {"email_account": "Support"})
    for headers in ({"X-Mailclient-Via": "webmcp"}, {"Authorization": "Bearer token"}):
        restore.frappe.local.request.headers = headers
        assert restore.http("Support")["error"]["code"] == "AGENT_POLICY_DENIED"
    restore.frappe.local.request.headers = {}
    restore.frappe.session.user = "Agent"
    assert restore.http("Support")["error"]["code"] == "AGENT_POLICY_DENIED"
    restore.frappe.session.user = "Alice"
    restore.grant.return_value["enable_incoming"] = False
    assert not restore.http("Support")["ok"]
    restore.grant.side_effect = mail.AccountAccessDeniedError("Denied")
    assert restore.http("Other")["error"]["code"] == "ACCOUNT_ACCESS_DENIED"
    restore.worker.assert_not_called()


def test_restore_requires_explicit_confirmation_and_hides_provider_errors(restore: Any) -> None:
    for action in ("restore", "false", "true", ""):
        assert not restore.http("Support", action=action)["ok"]
    restore.worker.assert_not_called()
    restore.worker.side_effect = OSError("private diagnostics")
    failure = restore.http("Support", action="restore", digest="b" * 64)
    assert not failure["ok"] and "private diagnostics" not in str(failure)
