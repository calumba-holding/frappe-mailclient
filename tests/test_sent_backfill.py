"""IMAP-only repair from confirmed deliveries, including pre-Message-ID drafts."""

from __future__ import annotations

import importlib
import sqlite3
import sys
import types
from contextlib import nullcontext
from datetime import UTC, datetime
from email.parser import BytesParser
from email.policy import SMTP
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mailclient.mail._core.imap_protocol import ImapWritebackError

RAW = (
    b"Date: Wed, 16 Dec 2026 10:11:12 +0100\r\nFrom: Office <me@example.com>\r\n"
    b"To: to@example.com\r\nSubject: Test\r\nMessage-ID: \r\n\r\nBody"
)


class Sent:
    def __init__(self) -> None:
        self.messages: list[bytes] = []
        self.appends: list[bytes] = []
        self.logout = Mock()

    def list(self, *_: str) -> tuple[str, list[bytes]]:
        return "OK", [rb'(\Sent) "/" "Sent Items"']

    def select(self, folder: str, readonly: bool) -> tuple[str, list[bytes]]:
        assert readonly and folder == '"Sent Items"'
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code: str) -> tuple[str, list[bytes]]:
        return code, [b"45" if code == "UIDVALIDITY" else str(len(self.messages) + 1).encode()]

    def fetch(self, seq: str, fields: str) -> tuple[str, list[Any]]:
        assert "BODY.PEEK" in fields
        first, last = map(int, seq.split(":"))
        assert last - first < 200
        return "OK", [(f"{n} (UID {n} BODY[".encode(), self.messages[n - 1]) for n in range(first, last + 1)]

    def append(self, target: str, flags: str, date: datetime, raw: bytes) -> tuple[str, list[bytes]]:
        assert target == '"Sent Items"'
        assert flags == "\\Seen"
        assert date == datetime(2026, 12, 16, 9, 11, 12, tzinfo=UTC)
        self.messages.append(raw)
        self.appends.append(raw)
        return "OK", []


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    imap = Sent()
    account = SimpleNamespace(
        name="Support",
        email_id="me@example.com",
        enable_incoming=True,
        use_imap=True,
        email_server="imap.example.com",
        flags=SimpleNamespace(),
        get_incoming_server=Mock(return_value=SimpleNamespace(imap=imap)),
    )
    queue = SimpleNamespace(
        name="Q",
        communication="C",
        email_account="Support",
        status="Sent",
        message=RAW,
        recipients=[SimpleNamespace(status="Sent", recipient="to@example.com")],
        attachments_list=[],
        redact_message_after_send=False,
    )
    rows = [{"comm": "C", "queue_name": "Q", "matches": 1, "attachments": "[]"}]
    frappe: Any = types.ModuleType("frappe")
    frappe.db = SimpleNamespace(sql=Mock(return_value=rows))
    frappe.local = SimpleNamespace(site="example.com")
    frappe.get_doc = lambda doctype, name: {
        ("Email Account", "Support"): account,
        ("Email Queue", "Q"): queue,
    }[doctype, name]
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(
        sys.modules, "frappe.utils.synchronization", SimpleNamespace(filelock=lambda *a, **k: nullcontext())
    )

    def context(doc: Any) -> Any:
        return SimpleNamespace(build_message=lambda _: doc.message)

    monkeypatch.setitem(
        sys.modules, "frappe.email.doctype.email_queue.email_queue", SimpleNamespace(SendMailContext=context)
    )
    monkeypatch.delitem(sys.modules, "mailclient.mail._core.sent_backfill", raising=False)
    mod = importlib.import_module("mailclient.mail._core.sent_backfill")
    return SimpleNamespace(mod=mod, run=mod.backfill_sent, imap=imap, account=account, queue=queue, rows=rows)


def test_recover_legacy_sent_once_without_mutating_queue(env: Any) -> None:
    report = env.run("Support", sealed_by="Alice")
    assert report["missing"] == 1 and not env.imap.appends
    result = env.run("Support", sealed_by="Alice", dry_run=False, expected_digest=report["digest"])
    assert result["verified"] == 1
    assert env.queue.message == RAW and env.queue.status == "Sent"
    message = BytesParser(policy=SMTP).parsebytes(env.imap.appends[0])
    assert message["Message-ID"].startswith("<mailclient-")
    assert message.get_content() == "Body"
    assert env.run("Support", dry_run=False)["present"] == 1
    assert len(env.imap.appends) == 1 and env.imap.logout.call_count == 3


def test_preview_is_bound_to_sender_mailbox_and_mime(env: Any) -> None:
    digest = env.run("Support", sealed_by="Alice")["digest"]
    with pytest.raises(ValueError):
        env.run("Support", dry_run=False, sealed_by="Bob", expected_digest=digest)
    env.account.email_server = "changed"
    with pytest.raises(ValueError):
        env.run("Support", dry_run=False, sealed_by="Alice", expected_digest=digest)
    env.account.email_server = "imap.example.com"
    env.queue.message = RAW + b" altered"
    with pytest.raises(ValueError):
        env.run("Support", dry_run=False, sealed_by="Alice", expected_digest=digest)
    assert not env.imap.appends


def test_duplicate_checks_all_pages_including_legacy_envelopes(env: Any) -> None:
    env.imap.messages = [RAW.replace(b"Test", b"Other")] * 200 + [RAW]
    assert env.run("Support", dry_run=False)["ambiguous"] == 1
    env.queue.message = RAW.replace(b"Message-ID: ", b"Message-ID: <existing@example.com>")
    env.imap.messages[-1] = env.queue.message.replace(b"Test", b"Different subject")
    assert env.run("Support", dry_run=False)["present"] == 1
    assert not env.imap.appends


def test_unconfirmed_or_incomplete_delivery_never_restored(env: Any) -> None:
    env.rows[0]["matches"] = 0
    assert env.run("Support", dry_run=False)["unconfirmed"] == 1
    env.account.get_incoming_server.assert_not_called()
    env.rows[0]["matches"] = 1
    env.queue.recipients[0].status = "Not Sent"
    assert env.run("Support", dry_run=False)["unconfirmed"] == 1
    env.queue.recipients[0].status = "Sent"
    env.queue.recipients[0].recipient = "elsewhere@example.com"
    assert env.run("Support", dry_run=False)["unavailable"] == 1
    env.queue.recipients[0].recipient = "to@example.com"
    env.rows[0]["attachments"] = '["missing"]'
    assert env.run("Support", dry_run=False)["unavailable"] == 1
    env.queue.attachments_list = [{"fid": "missing"}]
    assert env.run("Support", dry_run=False)["unavailable"] == 1
    assert not env.imap.appends


def test_partial_fetch_stops_before_writes_and_append_must_be_verified(env: Any) -> None:
    env.imap.messages = [RAW]
    env.imap.fetch = Mock(return_value=("OK", []))
    with pytest.raises(ImapWritebackError, match="Incomplete Sent"):
        env.run("Support", dry_run=False)
    assert not env.imap.appends
    env.imap.messages = []
    env.imap.append = Mock(return_value=("OK", []))
    with pytest.raises(ImapWritebackError, match="verify"):
        env.run("Support", dry_run=False)
    env.imap.append.assert_called_once()
    assert env.imap.logout.call_count == 2


def test_delivery_query_scopes_draft_communication_queue_and_human(env: Any) -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE 'tabMail Draft' (email_account, draft_state, sealed_by, sent_communication, creation, attachment_files_json);
        CREATE TABLE tabCommunication (name, email_account, communication_medium, sent_or_received);
        CREATE TABLE 'tabEmail Queue' (name, communication, email_account, status);
        INSERT INTO 'tabMail Draft' VALUES
            ('Support', 'sent', 'Alice', 'C', 1, '[]'),
            ('Support', 'sent', 'Bob', 'B', 2, '[]'),
            ('Support', 'sent', 'Alice', 'X', 3, '[]'),
            ('Other', 'sent', 'Alice', 'D', 4, '[]'),
            ('Support', 'sent', 'Alice', 'Y', 5, '[]');
        INSERT INTO tabCommunication VALUES
            ('C','Support','Email','Sent'), ('X','Other','Email','Sent'), ('Y','Support','Email','Sent');
        INSERT INTO 'tabEmail Queue' VALUES
            ('Q','C','Support','Sent'), ('X1','X','Support','Sent'),
            ('Y1','Y','Support','Not Sent'), ('Y2','Y','Other','Sent');
    """)
    env.mod.frappe.db.sql.side_effect = lambda sql, values, **_: db.execute(
        sql.replace("%s", "?"), values
    ).fetchall()
    result = env.run("Support", sealed_by="Alice")
    assert (result["drafts"], result["unconfirmed"], result["missing"]) == (3, 2, 1)
    db.close()
