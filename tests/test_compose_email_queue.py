"""Unit tests ensuring 1:1 replies enqueue Frappe Email Queue with add_unsubscribe_link=0."""

from __future__ import annotations

import email
import json
import sys
import types
from typing import Any

import pytest


class _FakeDoc:
    def __init__(self, data: dict[str, Any]) -> None:
        self.__dict__.update(data)

    def insert(self, *, ignore_permissions: bool = False) -> _FakeDoc:
        _ = ignore_permissions
        return self

    def save(self, *, ignore_permissions: bool = False) -> _FakeDoc:
        _ = ignore_permissions
        return self


@pytest.mark.parametrize("stored_id", ["", "mailclient-ab@frappe.local", "<reply-0001@cyberheld.at>"])
def test_release_sealed_draft_enqueues_email_queue_without_unsubscribe_link(
    stored_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserted_docs: list[dict[str, Any]] = []

    fake_frappe: Any = types.ModuleType("frappe")

    class FakeSession:
        user = "alice@acme.example"

    draft_data: dict[str, Any] = {
        "name": "DRAFT-0001",
        "doctype": "Mail Draft",
        "email_account": "Cyberheld Office",
        "thread_id": "THREAD-0001",
        "recipients_json": json.dumps(["pascal.ott@me.com"]),
        "cc_json": json.dumps([]),
        "bcc_json": json.dumps([]),
        "subject": "Re: TestClient",
        "body_html": "<p>Hallo Pascal, hier meine Antwort.</p>",
        "blocks_json": json.dumps([{"block_id": "b1", "kind": "body", "html": "<p>Hallo Pascal, hier meine Antwort.</p>"}]),
        "cited_entities_json": json.dumps([]),
        "attachment_files_json": json.dumps([]),
        "rationale": "",
        "owner_user": "alice@acme.example",
        "actor_kind": "human",
        "base_thread_rev": 1,
        "base_inbound_rev": 1,
        "draft_revision": 1,
        "draft_state": "queued_undo",
        "sealed_by": "alice@acme.example",
        "sealed_at": "2026-12-09 16:09:00",
        "send_after": "2026-12-09 16:09:05",
        "message_id_header": stored_id,
        "sent_communication": None,
        "created_by_user": "alice@acme.example",
        "modified_by_user": "alice@acme.example",
        "created_via": "human_ui",
    }

    thread_doc = _FakeDoc(
        {
            "name": "THREAD-0001",
            "inbound_rev": 1,
            "root_communication": "COMM-ROOT-1",
            "claim_holder": None,
            "claim_kind": None,
            "claim_expires_at": None,
        }
    )

    draft_doc = _FakeDoc(draft_data)

    class FakeDB:
        @staticmethod
        def exists(doctype: str, name: str) -> bool:
            return (doctype == "Mail Draft" and name == "DRAFT-0001") or (
                doctype == "Mail Thread State" and name == "THREAD-0001"
            )

        @staticmethod
        def sql(query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
            assert "FOR UPDATE" in query
            return [params]

        @staticmethod
        def get_value(doctype: str, filters: Any, fieldname: str) -> Any:
            if doctype == "Email Queue" and fieldname == "name":
                return None
            if doctype == "Mail Draft" and fieldname == "thread_id":
                return "THREAD-0001"
            if doctype == "Communication" and filters == "COMM-ROOT-1" and fieldname == "message_id":
                return "root-msg-0001@me.com"
            return None

    def get_doc(arg: Any, name: str | None = None, *, for_update: bool = False) -> _FakeDoc:
        if isinstance(arg, dict):
            payload = dict(arg)
            if payload.get("doctype") == "Communication":
                payload["name"] = "COMM-SENT-1"
            elif payload.get("doctype") == "Email Queue":
                payload["name"] = "EQ-SENT-1"
            inserted_docs.append(payload)
            return _FakeDoc(payload)
        if arg == "Mail Draft" and name == "DRAFT-0001":
            return draft_doc
        if arg == "Mail Thread State" and name == "THREAD-0001":
            return thread_doc
        raise AssertionError(f"Unexpected get_doc({arg!r}, {name!r})")

    fake_frappe.session = FakeSession()
    fake_frappe.db = FakeDB()
    fake_frappe.get_doc = get_doc

    monkeypatch.setitem(sys.modules, "frappe", fake_frappe)
    sys.modules.pop("mailclient.mail._core.compose", None)

    import mailclient.mail._core.compose as compose_mod

    # Compute the exact payload hash that matches the sealed draft
    sealed_sha = compose_mod._recompute_payload_hash(draft_doc)
    draft_doc.payload_sha256 = sealed_sha
    draft_doc.sealed_sha256 = sealed_sha

    monkeypatch.setattr(compose_mod, "is_agent_user", lambda _user: False)
    monkeypatch.setattr(
        compose_mod,
        "assert_account_access",
        lambda _acct, **_kw: {"email_id": "office@cyberheld.at", "signature": ""},
    )
    monkeypatch.setattr(compose_mod, "record_event", lambda **_kw: None)
    monkeypatch.setattr(compose_mod, "record_db_write", lambda **_kw: None)

    result = compose_mod.release_sealed_draft(
        draft_id="DRAFT-0001",
        force_immediate=True,
        user="alice@acme.example",
        via="human_ui",
    )

    assert result["status"] == "sent"
    assert result["email_queue"] == "EQ-SENT-1"

    eq_payloads = [doc for doc in inserted_docs if doc.get("doctype") == "Email Queue"]
    assert len(eq_payloads) == 1
    eq_payload = eq_payloads[0]

    # Core regression assertion: 1:1 personal emails must explicitly disable Frappe's unsubscribe link
    assert eq_payload["add_unsubscribe_link"] == 0
    assert "unsubscribe_method" not in eq_payload
    assert "unsubscribe_params" not in eq_payload
    assert eq_payload["status"] == "Not Sent"
    assert eq_payload["recipients"] == [{"recipient": "pascal.ott@me.com", "status": "Not Sent"}]

    raw_mime = str(eq_payload["message"])
    parsed = email.message_from_string(raw_mime)
    assert parsed["In-Reply-To"] == "<root-msg-0001@me.com>"
    assert parsed["References"] == "<root-msg-0001@me.com>"
    message_id = eq_payload["message_id"]
    assert message_id and "<" not in message_id and ">" not in message_id
    assert message_id == draft_doc.message_id_header
    assert message_id == next(doc["message_id"] for doc in inserted_docs if doc["doctype"] == "Communication")
    assert parsed["Message-ID"] == f"<{message_id}>"
    if stored_id:
        assert message_id == stored_id.strip("<>")
