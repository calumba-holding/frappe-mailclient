from __future__ import annotations

import sys
import types
from typing import Any

import pytest


class Flags(dict[str, Any]):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class Comm:
    def __init__(self) -> None:
        self.flags = Flags()
        self.name = "comm-1"
        self.communication_medium = "Email"
        self.email_account = "acct"
        self.in_reply_to = None
        self.message_id = "<m@x>"
        self.subject = "Hi"
        self.sender = "a@x"
        self.content = "<p>body</p>"
        self.text_content = "body"
        self.communication_date = "2025-01-01 10:00:00"
        self.sent_or_received = "Received"
        self.imap_folder = "INBOX"
        self.owner = "Administrator"
        self.uid = 7
        self.seen = 0


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[Any]]:
    calls: list[Any] = []
    fake: Any = types.ModuleType("frappe")
    fake.log_error = lambda **kw: calls.append(("error", kw["title"]))
    monkeypatch.setitem(sys.modules, "frappe", fake)
    import mailclient.mail.framework as mod

    monkeypatch.setattr(mod, "frappe", fake)
    return mod, calls


def recorder(calls: list[Any], fail_new: bool = False) -> Any:
    def sync(doc: Any, *, is_new: bool) -> dict[str, Any]:
        calls.append(("sync", is_new, doc.content, doc.in_reply_to))
        if fail_new and is_new:
            raise RuntimeError("thread state locked")
        return {"thread_id": "t"}

    return sync


def insert(mod: Any, doc: Any, between: Any = None) -> None:
    doc.flags.in_insert = True
    mod.on_communication_after_insert(doc)
    if between:
        between(doc)
    mod.on_communication_on_update(doc)
    doc.flags.in_insert = False


def test_insert_syncs_once_and_receive_save_still_syncs(hooks: tuple[Any, list[Any]], monkeypatch: Any) -> None:
    mod, calls = hooks
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls))
    doc = Comm()
    insert(mod, doc)
    doc.content = '<p>body <img src="/files/inline.png"></p>'
    mod.on_communication_on_update(doc)
    assert calls == [
        ("sync", True, "<p>body</p>", None),
        ("sync", False, '<p>body <img src="/files/inline.png"></p>', None),
    ]


def test_failed_insert_sync_is_retried_by_in_insert_update(hooks: tuple[Any, list[Any]], monkeypatch: Any) -> None:
    mod, calls = hooks
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls, fail_new=True))
    insert(mod, Comm())
    assert calls == [
        ("sync", True, "<p>body</p>", None),
        ("error", "Mailclient communication after_insert sync failed"),
        ("sync", False, "<p>body</p>", None),
    ]


def test_change_by_another_after_insert_hook_is_synced(hooks: tuple[Any, list[Any]], monkeypatch: Any) -> None:
    mod, calls = hooks
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls))
    insert(mod, Comm(), between=lambda d: setattr(d, "in_reply_to", "parent-comm"))
    assert calls == [
        ("sync", True, "<p>body</p>", None),
        ("sync", False, "<p>body</p>", "parent-comm"),
    ]


def test_retried_insert_does_not_reuse_an_earlier_success(hooks: tuple[Any, list[Any]], monkeypatch: Any) -> None:
    mod, calls = hooks
    doc = Comm()
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls))
    insert(mod, doc)
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls, fail_new=True))
    insert(mod, doc)
    assert calls == [
        ("sync", True, "<p>body</p>", None),
        ("sync", True, "<p>body</p>", None),
        ("error", "Mailclient communication after_insert sync failed"),
        ("sync", False, "<p>body</p>", None),
    ]


def test_unchanged_save_outside_insert_still_syncs(hooks: tuple[Any, list[Any]], monkeypatch: Any) -> None:
    mod, calls = hooks
    monkeypatch.setattr(mod, "sync_communication_to_thread", recorder(calls))
    doc = Comm()
    insert(mod, doc)
    mod.on_communication_on_update(doc)
    assert calls == [("sync", True, "<p>body</p>", None), ("sync", False, "<p>body</p>", None)]
