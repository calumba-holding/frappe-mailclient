"""Transactional Mail Event Log writer and realtime delta publisher."""

from __future__ import annotations

import json
import uuid
from typing import Any

import frappe

from mailclient.mail._core.accounts import get_allowed_account_names
from mailclient.mail._core.errors import parse_int_arg
from mailclient.mail._core.triage_policy import ActorVia


def next_op_id() -> str:
    return f"op_{uuid.uuid4().hex}"


def _resync_event_sequence() -> None:
    """Advance existing sequence above max(seq_id) without executing DDL inside a request transaction."""
    max_row = frappe.db.sql("SELECT COALESCE(MAX(seq_id), 0) FROM `tabMail Event Log`")
    max_seq = int(max_row[0][0]) if max_row and max_row[0] else 0
    if max_seq > 0:
        frappe.db.set_next_sequence_val("Mail Event Log", max_seq + 1, is_val_used=False)


def ensure_event_sequence() -> None:
    """Ensure the lock-free database sequence for Mail Event Log exists (call on migrate/seed)."""
    frappe.db.create_sequence("Mail Event Log", check_not_exists=True)
    _resync_event_sequence()


def _allocate_next_seq() -> int:
    return int(frappe.db.get_next_sequence_val("Mail Event Log"))


def record_event(
    *,
    email_account: str,
    thread_id: str,
    event_type: str,
    actor_user: str,
    via: ActorVia,
    payload: dict[str, Any],
    op_id: str | None = None,
    inverse: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved_op_id = op_id or next_op_id()
    existing_name = frappe.db.get_value("Mail Event Log", {"op_id": resolved_op_id}, "name")
    if existing_name:
        existing = frappe.get_doc("Mail Event Log", existing_name)
        return {
            "seq_id": int(existing.seq_id),
            "op_id": str(existing.op_id),
            "email_account": str(existing.email_account),
            "thread_id": str(existing.thread_id or ""),
            "event_type": str(existing.event_type),
            "actor_user": str(existing.actor_user),
            "via": str(existing.via),
            "payload": json.loads(str(existing.payload_json or "{}")),
            "duplicate": True,
        }

    doc = None
    next_seq = 0
    for _attempt in range(10):
        next_seq = _allocate_next_seq()
        candidate = frappe.get_doc(
            {
                "doctype": "Mail Event Log",
                "seq_id": next_seq,
                "op_id": resolved_op_id,
                "email_account": email_account,
                "thread_id": thread_id,
                "event_type": event_type,
                "actor_user": actor_user,
                "via": via,
                "payload_json": json.dumps(payload, sort_keys=True),
                "inverse_json": json.dumps(inverse or {}, sort_keys=True),
            }
        )
        try:
            candidate.insert(ignore_permissions=True)
            doc = candidate
            break
        except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            _resync_event_sequence()
    if doc is None:
        raise RuntimeError("Failed to allocate unique seq_id for Mail Event Log.")

    event_payload = {
        "seq_id": next_seq,
        "op_id": resolved_op_id,
        "email_account": email_account,
        "thread_id": thread_id,
        "event_type": event_type,
        "actor_user": actor_user,
        "via": via,
        "payload": payload,
        "duplicate": False,
    }
    frappe.publish_realtime(
        event="mailclient:delta",
        message=event_payload,
        room=f"mailclient_account:{email_account}",
        after_commit=True,
    )
    if thread_id:
        frappe.publish_realtime(
            event="mailclient:thread_update",
            message=event_payload,
            room=f"mailclient_thread:{thread_id}",
            after_commit=True,
        )
    return event_payload


DELTA_OVERLAP_WINDOW = 64
DELTA_MIN_LIMIT = 100
DELTA_MAX_LIMIT = 500


def get_deltas_since(
    *,
    since_seq: Any,
    user: str | None = None,
    limit: Any = 200,
    seen_op_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Page events above since_seq, re-reading DELTA_OVERLAP_WINDOW sequence numbers below it.

    Sequence numbers are allocated before commit, so an event can commit after a higher one was
    already served. Only lateness within the overlap window is replayed here; anything older is
    recovered by the client's periodic full list_sync_threads walk, never by this cursor.
    """
    since = parse_int_arg(since_seq, name="since_seq", default=0, minimum=0)
    # The floor stays above the overlap window so every full page advances past since_seq.
    page_size = min(max(parse_int_arg(limit, name="limit", default=200), DELTA_MIN_LIMIT), DELTA_MAX_LIMIT)
    allowed = get_allowed_account_names(user)
    if not allowed:
        return {"latest_seq": since, "events": [], "has_more": False}
    query_floor = max(0, since - DELTA_OVERLAP_WINDOW)
    seen_set = set(seen_op_ids or [])
    rows = frappe.get_all(
        "Mail Event Log",
        filters={
            "seq_id": [">", query_floor],
            "email_account": ["in", allowed],
        },
        fields=[
            "seq_id",
            "op_id",
            "email_account",
            "thread_id",
            "event_type",
            "actor_user",
            "via",
            "payload_json",
        ],
        order_by="seq_id asc",
        limit_page_length=page_size + 1,
        ignore_permissions=True,
    )
    has_more = len(rows) > page_size
    rows = rows[:page_size]
    events: list[dict[str, Any]] = []
    latest_seq = since
    emitted_ops: set[str] = set()
    for row in rows:
        seq = int(row["seq_id"])
        op = str(row["op_id"])
        latest_seq = max(latest_seq, seq)
        if op in seen_set or op in emitted_ops:
            continue
        emitted_ops.add(op)
        events.append(
            {
                "seq_id": seq,
                "op_id": op,
                "email_account": str(row["email_account"]),
                "thread_id": str(row.get("thread_id") or ""),
                "event_type": str(row["event_type"]),
                "actor_user": str(row["actor_user"]),
                "via": str(row["via"]),
                "payload": json.loads(str(row.get("payload_json") or "{}")),
            }
        )
    return {"latest_seq": latest_seq, "events": events, "has_more": has_more}
