"""Recovery of IMAP Sent copies from delivered Mailclient queue entries."""

from __future__ import annotations

import contextlib
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from email.message import Message
from email.parser import BytesHeaderParser, BytesParser
from email.policy import SMTP
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

import frappe
from frappe.email.doctype.email_queue.email_queue import SendMailContext
from frappe.utils.synchronization import filelock

from mailclient.mail._core.imap_protocol import (
    ImapFolderState,
    ImapWritebackError,
    fetch_literals,
    imap_examine,
    normalize_message_id,
    quote_imap_mailbox,
)
from mailclient.mail._core.imap_sync import _list_folder_entries, _server_mailbox

_HEADERS = "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE FROM TO SUBJECT)])"


def _addresses(header: str) -> tuple[str, ...]:
    return tuple(sorted(addr.casefold() for _, addr in getaddresses([header], strict=False) if addr))


@dataclass(frozen=True)
class _Envelope:
    date: datetime
    sender: tuple[str, ...]
    recipients: tuple[str, ...]
    subject: str


def _date(message: Message) -> datetime | None:
    try:
        return parsedate_to_datetime(str(message.get("Date", "")))
    except ValueError, OverflowError, TypeError, IndexError:
        return None


def _envelope(message: Message, date: datetime) -> _Envelope:
    return _Envelope(
        date,
        _addresses(str(message.get("From", ""))),
        _addresses(str(message.get("To", ""))),
        " ".join(str(message.get("Subject", "")).split()),
    )


@dataclass(frozen=True)
class _Candidate:
    name: str
    attachments: str | None
    mid: str
    envelope: _Envelope
    digest: str


def _sent_index(
    imap: Any, folder: str, candidates: list[_Candidate]
) -> tuple[ImapFolderState, set[str], set[_Envelope]]:
    wanted_ids = {c.mid for c in candidates}
    wanted_dates = {c.envelope.date for c in candidates}
    state = imap_examine(imap, folder)
    if not state or not state.uidvalidity or not state.uidnext:
        raise ImapWritebackError("Could not establish Sent mailbox identity.")
    mids: set[str] = set()
    envelopes: set[_Envelope] = set()
    previous_uid = 0
    for first in range(1, state.exists + 1, 200):
        last = min(first + 199, state.exists)
        status, data = imap.fetch(f"{first}:{last}", _HEADERS)
        rows = fetch_literals(data)
        if status != "OK" or len(rows) != last - first + 1:
            raise ImapWritebackError("Incomplete Sent header scan.")
        for uid, raw in sorted(rows):
            if uid <= previous_uid or not raw.strip():
                raise ImapWritebackError("Unreliable Sent header scan.")
            previous_uid = uid
            # Most Sent rows predate the eligible deliveries. Decode addresses and encoded subjects
            # only for plausible legacy matches, and retain only relevant keys.
            message = BytesHeaderParser().parsebytes(raw)
            mid = normalize_message_id(message.get("Message-ID"))
            if mid in wanted_ids:
                mids.add(mid)
            date = _date(message)
            if date and date in wanted_dates:
                envelopes.add(_envelope(BytesHeaderParser(policy=SMTP).parsebytes(raw), date))
    if imap_examine(imap, folder) != state:
        raise ImapWritebackError("Sent changed during the scan. Run again.")
    return state, mids, envelopes


def _deliveries(email_account: str, sealed_by: str | None) -> list[dict[str, Any]]:
    # Draft state alone only proves enqueue. A missing or purged queue row cannot prove delivery.
    rows: list[dict[str, Any]] = frappe.db.sql(
        """
        SELECT d.sent_communication AS comm, COUNT(q.name) AS matches, MIN(q.name) AS queue_name,
               MIN(d.attachment_files_json) AS attachments
        FROM `tabMail Draft` d
        LEFT JOIN `tabCommunication` c ON c.name = d.sent_communication
          AND c.email_account = d.email_account AND c.communication_medium = 'Email'
          AND c.sent_or_received = 'Sent'
        LEFT JOIN `tabEmail Queue` q ON q.communication = c.name
          AND q.email_account = d.email_account AND q.status = 'Sent'
        WHERE d.email_account = %s AND d.draft_state = 'sent' AND (%s IS NULL OR d.sealed_by = %s)
        GROUP BY d.sent_communication
        ORDER BY MIN(d.creation), d.sent_communication
        """,
        (email_account, sealed_by, sealed_by),
        as_dict=True,
    )
    return rows


def _rebuild(queue: Any, sender: str, attachments: str | None) -> tuple[str, _Envelope, bytes]:
    if queue.redact_message_after_send or not queue.message:
        raise ValueError("Missing or redacted MIME.")
    files = json.loads(attachments or "[]")
    if queue.attachments_list != [{"fid": f} for f in files]:
        raise ValueError("Unsupported attachment source.")
    # Construct only. Entering the context would mark the queue as Sending.
    raw = SendMailContext(queue).build_message(queue.recipients[-1].recipient)
    message = BytesParser(policy=SMTP).parsebytes(raw)
    date = _date(message)
    if not date or not date.tzinfo:
        raise ValueError("Missing or incomplete delivery date.")
    envelope = _envelope(message, date)
    if envelope.sender != (sender.casefold(),):
        raise ValueError("Sender mismatch.")
    if message.get_all("Bcc") or len(message.get_all("Message-ID", [])) > 1:
        raise ValueError("Unexpected outgoing headers.")
    visible = set(envelope.recipients) | set(_addresses(str(message.get("Cc", ""))))
    if not visible or not visible <= {r.recipient.casefold() for r in queue.recipients}:
        raise ValueError("Recipient mismatch.")
    if sum(1 for _ in message.iter_attachments()) != len(files):
        raise ValueError("Incomplete attachments.")
    mid = normalize_message_id(message.get("Message-ID"))
    if not mid:
        # Frappe stripped angle-bracketed IDs from legacy drafts. Never mutate the source queue.
        identity = f"{frappe.local.site}:{queue.email_account}:{queue.communication}"
        mid = f"mailclient-{hashlib.sha256(identity.encode()).hexdigest()}@frappe.local"
        del message["Message-ID"]
        message["Message-ID"] = f"<{mid}>"
        raw = message.as_bytes()
    return mid, envelope, raw


def _candidates(rows: list[dict[str, Any]], account: Any) -> tuple[dict[str, int], list[_Candidate]]:
    stats = dict.fromkeys(("unconfirmed", "ambiguous", "unavailable", "present", "missing", "verified"), 0)
    stats["drafts"] = len(rows)
    candidates: list[_Candidate] = []
    for row in rows:
        if row["matches"] != 1:
            stats["unconfirmed" if not row["matches"] else "ambiguous"] += 1
            continue
        queue = frappe.get_doc("Email Queue", row["queue_name"])
        if (
            queue.status != "Sent"
            or queue.email_account != account.name
            or queue.communication != row["comm"]
            or not queue.recipients
            or any(r.status != "Sent" for r in queue.recipients)
        ):
            stats["unconfirmed"] += 1
            continue
        try:
            mid, envelope, raw = _rebuild(queue, account.email_id, row["attachments"])
        except Exception:
            stats["unavailable"] += 1
            continue
        candidates.append(
            _Candidate(queue.name, row["attachments"], mid, envelope, hashlib.sha256(raw).hexdigest())
        )
    return stats, candidates


def _restore(
    account: Any,
    imap: Any,
    candidates: list[_Candidate],
    stats: dict[str, int],
    sealed_by: str | None,
    dry_run: bool,
    expected_digest: str | None,
) -> dict[str, int | str]:
    folder = _server_mailbox(account, _list_folder_entries(imap), "sent_folder")
    if not folder or folder.casefold() == "inbox":
        raise ImapWritebackError("No accessible IMAP Sent folder.")
    state, mids, envelopes = _sent_index(imap, folder, candidates)
    planned: dict[str, str] = {}
    for item in candidates:
        if item.mid in mids:
            stats["present"] += 1
        elif item.envelope in envelopes:
            stats["ambiguous"] += 1
        else:
            planned[item.name] = item.digest
            mids.add(item.mid)
            envelopes.add(item.envelope)
    stats["missing"] = len(planned)
    scope = [
        account.name,
        account.email_server,
        account.email_id,
        getattr(account, "login_id", None),
        sealed_by,
        folder,
        state.uidvalidity,
    ]
    digest = hashlib.sha256(json.dumps([scope, planned], sort_keys=True).encode()).hexdigest()
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("The missing deliveries have changed. Preview again.")
    if not dry_run and planned:
        if imap_examine(imap, folder) != state:
            raise ImapWritebackError("Sent changed before recovery.")
        # Rebuild one message at a time rather than keeping every attachment in memory.
        appended: set[str] = set()
        for item in candidates:
            if item.name not in planned:
                continue
            queue = frappe.get_doc("Email Queue", item.name)
            mid, envelope, raw = _rebuild(queue, account.email_id, item.attachments)
            if hashlib.sha256(raw).hexdigest() != item.digest:
                raise ImapWritebackError("A delivery changed before recovery.")
            status, _ = imap.append(quote_imap_mailbox(folder), "\\Seen", envelope.date, raw)
            if status != "OK":
                raise ImapWritebackError("Sent APPEND refused. Recheck with a dry run.")
            appended.add(mid)
        final, confirmed, _ = _sent_index(imap, folder, candidates)
        if state.uidvalidity != final.uidvalidity or not appended <= confirmed:
            raise ImapWritebackError("Could not verify every Sent copy. Recheck with a dry run.")
        stats["verified"] = len(appended)
    return {**stats, "digest": digest}


def backfill_sent(
    email_account: str,
    dry_run: bool = True,
    sealed_by: str | None = None,
    expected_digest: str | None = None,
) -> dict[str, int | str]:
    """Recover one account via bench execute. UI callers supply the session user and approved digest."""
    if not isinstance(dry_run, bool) or not email_account or sealed_by == "":
        raise ValueError("Provide one account, a boolean dry_run and an optional sealer.")
    lock_name = "mailclient-sent-" + hashlib.sha256(email_account.encode()).hexdigest()
    with filelock(lock_name, timeout=0):
        account = frappe.get_doc("Email Account", email_account)
        if not (account.enable_incoming and account.use_imap and account.email_server):
            raise ValueError("Incoming IMAP is not enabled.")
        stats, candidates = _candidates(_deliveries(email_account, sealed_by), account)
        if not candidates:
            if expected_digest:
                raise ValueError("No matching deliveries remain.")
            return {**stats, "digest": ""}
        account.flags.validate_imap_pop_connection = True
        imap = account.get_incoming_server(in_receive=True).imap
        try:
            return _restore(account, imap, candidates, stats, sealed_by, dry_run, expected_digest)
        finally:
            with contextlib.suppress(Exception):
                imap.logout()
