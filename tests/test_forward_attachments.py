"""Forwarded attachments: trust-boundary validation and Email Queue fid wiring."""

from __future__ import annotations

import email
import json
import sys
import types
from typing import Any

import pytest

FILES: dict[str, dict[str, Any]] = {
    "FILE-OWN": {"attached_to_doctype": "Communication", "attached_to_name": "COMM-OWN"},
    "FILE-FOREIGN": {"attached_to_doctype": "Communication", "attached_to_name": "COMM-FOREIGN"},
    "FILE-NOTMAIL": {"attached_to_doctype": "Sales Invoice", "attached_to_name": "SINV-1"},
}
COMM_ACCOUNTS = {"COMM-OWN": "Alice Inbox", "COMM-FOREIGN": "Bob Inbox"}


class _FakeDoc:
    def __init__(self, data: dict[str, Any]) -> None:
        self.__dict__.update(data)

    def insert(self, *, ignore_permissions: bool = False) -> _FakeDoc:
        _ = ignore_permissions
        return self

    def save(self, *, ignore_permissions: bool = False) -> _FakeDoc:
        _ = ignore_permissions
        return self


class _AccessDenied(Exception):
    pass


def _load_compose(monkeypatch: pytest.MonkeyPatch, fake_frappe: Any) -> Any:
    monkeypatch.setitem(sys.modules, "frappe", fake_frappe)
    sys.modules.pop("mailclient.mail._core.compose", None)
    import mailclient.mail._core.compose as compose_mod

    def access(acct: str, **_kw: Any) -> dict[str, Any]:
        if acct == "Bob Inbox":
            raise _AccessDenied(acct)
        return {"email_id": "alice@acme.example", "signature": ""}

    monkeypatch.setattr(compose_mod, "assert_account_access", access)
    monkeypatch.setattr(compose_mod, "is_agent_user", lambda _user: False)
    monkeypatch.setattr(compose_mod, "record_event", lambda **_kw: None)
    monkeypatch.setattr(compose_mod, "record_db_write", lambda **_kw: None)
    return compose_mod


def _fake_frappe() -> Any:
    fake: Any = types.ModuleType("frappe")

    class FakeDB:
        @staticmethod
        def get_value(doctype: str, name: Any, fieldname: Any, as_dict: bool = False) -> Any:
            _ = as_dict
            if doctype == "File":
                return FILES.get(name)
            if doctype == "Communication" and fieldname == "email_account":
                return COMM_ACCOUNTS.get(name)
            return None

    fake.db = FakeDB()
    return fake


def test_attachment_validation_rejects_foreign_and_non_mail_files(monkeypatch: pytest.MonkeyPatch) -> None:
    compose_mod = _load_compose(monkeypatch, _fake_frappe())
    validate = compose_mod._validate_attachment_files

    assert validate(["FILE-OWN", "FILE-OWN", " "], "alice@acme.example") == ["FILE-OWN"]
    with pytest.raises(_AccessDenied):
        validate(["FILE-OWN", "FILE-FOREIGN"], "alice@acme.example")
    with pytest.raises(compose_mod.ValidationError):
        validate(["FILE-NOTMAIL"], "alice@acme.example")
    with pytest.raises(compose_mod.ValidationError):
        validate(["FILE-MISSING"], "alice@acme.example")


def test_release_attaches_forwarded_files_to_email_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_frappe()
    inserted: list[dict[str, Any]] = []
    copied: list[tuple[str, list[str]]] = []

    draft_doc = _FakeDoc(
        {
            "name": "DRAFT-FWD",
            "email_account": "Alice Inbox",
            "thread_id": None,
            "recipients_json": json.dumps(["colleague@acme.example"]),
            "cc_json": "[]",
            "bcc_json": "[]",
            "subject": "Fwd: Quarterly PO",
            "body_html": "<p>FYI</p>",
            "blocks_json": "[]",
            "cited_entities_json": "[]",
            "attachment_files_json": json.dumps(["FILE-OWN"]),
            "rationale": "",
            "owner_user": "alice@acme.example",
            "actor_kind": "human",
            "base_thread_rev": 1,
            "base_inbound_rev": 1,
            "draft_revision": 1,
            "draft_state": "queued_undo",
            "sealed_by": "alice@acme.example",
            "send_after": "2026-12-09 16:09:05",
            "message_id_header": "<fwd-0001@frappe.local>",
            "sent_communication": None,
        }
    )

    def exists(doctype: str, name: str) -> bool:
        return doctype == "Mail Draft" and name == "DRAFT-FWD"

    def sql(query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        _ = (query, params)
        return [("queued_undo", "Alice Inbox", "", "alice@acme.example")]

    fake.db.exists = exists
    fake.db.sql = sql

    def get_doc(arg: Any, name: str | None = None, *, for_update: bool = False) -> _FakeDoc:
        if isinstance(arg, dict):
            payload = dict(arg)
            payload["name"] = "COMM-SENT" if payload["doctype"] == "Communication" else "EQ-SENT"
            inserted.append(payload)
            return _FakeDoc(payload)
        assert (arg, name) == ("Mail Draft", "DRAFT-FWD")
        return draft_doc

    fake.get_doc = get_doc
    fake.get_all = lambda *_a, **_kw: [{"name": "FILE-OWN", "file_name": "po.pdf"}]
    email_mod: Any = types.ModuleType("frappe.core.doctype.communication.email")
    email_mod.add_attachments = lambda name, files: copied.append((name, list(files)))
    monkeypatch.setitem(sys.modules, "frappe.core.doctype.communication.email", email_mod)

    compose_mod = _load_compose(monkeypatch, fake)
    sealed = compose_mod._recompute_payload_hash(draft_doc)
    draft_doc.sealed_sha256 = sealed
    draft_doc.payload_sha256 = sealed

    result = compose_mod.release_sealed_draft(
        draft_id="DRAFT-FWD", force_immediate=True, user="alice@acme.example", via="human_ui"
    )

    assert result["status"] == "sent"
    assert result["draft"]["attachments"] == [{"name": "FILE-OWN", "file_name": "po.pdf"}]
    assert copied == [("COMM-SENT", ["FILE-OWN"])]
    comm = next(d for d in inserted if d["doctype"] == "Communication")
    assert comm["has_attachment"] == 1
    assert comm["in_reply_to"] is None
    eq = next(d for d in inserted if d["doctype"] == "Email Queue")
    assert json.loads(eq["attachments"]) == [{"fid": "FILE-OWN"}]
    parsed = email.message_from_string(eq["message"])
    assert parsed.is_multipart()
    assert parsed["In-Reply-To"] is None
