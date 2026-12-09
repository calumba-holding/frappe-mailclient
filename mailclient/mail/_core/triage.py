"""Transactional triage, per-user flags, revision-aware undo, and multiplayer claim fencing."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import frappe

from mailclient.mail._core.accounts import assert_account_access, check_op_policy
from mailclient.mail._core.conversations import get_user_flags, upsert_user_flag
from mailclient.mail._core.errors import CollisionBlockedError, NotFoundError, ValidationError
from mailclient.mail._core.events import next_op_id, record_event
from mailclient.mail._core.imap_sync import enqueue_imap_flag_sync, enqueue_imap_triage_sync
from mailclient.mail._core.triage_policy import (
    ActorVia,
    FlagActionKind,
    FolderState,
    SplitCategory,
    ThreadStateModel,
    TriageActionKind,
    TriageUndoToken,
    apply_due_timer,
    apply_flag_op,
    apply_revision_aware_undo,
    apply_triage_op,
    parse_folder_state,
    parse_split_category,
)
from mailclient.mail._core.write_trace import record_db_write


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _format_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _to_model(doc: Any, flags: dict[str, bool]) -> ThreadStateModel:
    return ThreadStateModel(
        thread_id=str(doc.thread_id),
        email_account=str(doc.email_account),
        folder_state=parse_folder_state(str(doc.folder_state or "inbox")),
        split_category=parse_split_category(str(doc.split_category or "primary")),
        snooze_until=str(doc.snooze_until) if doc.snooze_until else None,
        reply_reminder_at=str(doc.reply_reminder_at) if doc.reply_reminder_at else None,
        reply_reminder_active=bool(doc.reply_reminder_active),
        thread_rev=int(doc.thread_rev or 1),
        inbound_rev=int(doc.inbound_rev or 1),
        last_triage_op_id=str(doc.last_triage_op_id or "") or None,
        seen=flags["seen"],
        starred=flags["starred"],
        pinned=flags["pinned"],
    )


def apply_triage(
    *,
    thread_id: str,
    action: TriageActionKind,
    user: str | None = None,
    via: ActorVia = "human_ui",
    op_id: str | None = None,
    snooze_until: str | None = None,
    reply_reminder_at: str | None = None,
    split_category: SplitCategory | None = None,
    expected_thread_rev: int | None = None,
    rationale: str = "",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")

    doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(doc.email_account)
    policy_mode = check_op_policy(
        user=resolved_user,
        email_account=email_account,
        via=via,
        op_kind=action,
    )

    if policy_mode == "propose":
        from mailclient.mail._core.proposals import ProposalOpKind, create_proposal

        proposal_kind: ProposalOpKind = (
            "snooze" if action == "snooze" else ("trash" if action == "trash" else "archive")
        )
        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=thread_id,
                op_kind=proposal_kind,
                args={
                    "action": action,
                    "snooze_until": snooze_until,
                    "reply_reminder_at": reply_reminder_at,
                    "split_category": split_category,
                },
                rationale=rationale or f"Agent proposed '{action}'",
                user=resolved_user,
                via=via,
            ),
        }

    resolved_op_id = op_id or next_op_id()
    if frappe.db.exists("Mail Event Log", {"op_id": resolved_op_id}):
        return {
            "status": "applied",
            "duplicate": True,
            "op_id": resolved_op_id,
            "thread_id": thread_id,
            "folder_state": str(doc.folder_state),
            "thread_rev": int(doc.thread_rev),
            "inbound_rev": int(doc.inbound_rev),
        }

    flags = get_user_flags([thread_id], resolved_user).get(
        thread_id, {"seen": False, "starred": False, "pinned": False}
    )
    model = _to_model(doc, flags)
    next_model, undo_token = apply_triage_op(
        model,
        op_id=resolved_op_id,
        action=action,
        snooze_until=snooze_until,
        reply_reminder_at=reply_reminder_at,
        split_category=split_category,
        expected_thread_rev=expected_thread_rev,
    )

    doc.folder_state = next_model.folder_state
    doc.split_category = next_model.split_category
    doc.snooze_until = next_model.snooze_until
    doc.reply_reminder_at = next_model.reply_reminder_at
    doc.reply_reminder_active = 1 if next_model.reply_reminder_active else 0
    doc.thread_rev = next_model.thread_rev
    doc.last_triage_op_id = next_model.last_triage_op_id
    doc.save(ignore_permissions=True)

    frappe.db.set_value(
        "Mail Proposal",
        {"thread_id": thread_id, "status": "proposed", "base_thread_rev": ["<", next_model.thread_rev]},
        "status",
        "superseded",
    )

    undo_dict = {
        "op_id": undo_token.op_id,
        "previous_folder_state": undo_token.previous_folder_state,
        "previous_snooze_until": undo_token.previous_snooze_until,
        "previous_reply_reminder_at": undo_token.previous_reply_reminder_at,
        "previous_reply_reminder_active": undo_token.previous_reply_reminder_active,
        "previous_split_category": undo_token.previous_split_category,
        "expected_inbound_rev": undo_token.expected_inbound_rev,
    }

    event = record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="triage_updated",
        actor_user=resolved_user,
        via=via,
        op_id=resolved_op_id,
        payload={
            "action": action,
            "folder_state": next_model.folder_state,
            "split_category": next_model.split_category,
            "snooze_until": next_model.snooze_until,
            "reply_reminder_at": next_model.reply_reminder_at,
            "reply_reminder_active": next_model.reply_reminder_active,
            "thread_rev": next_model.thread_rev,
            "inbound_rev": next_model.inbound_rev,
            "last_triage_op_id": next_model.last_triage_op_id,
        },
        inverse=undo_dict,
    )

    record_db_write(
        golden_path="GP-02",
        action=f"Triage:{action}",
        doctype="Mail Thread State",
        docname=thread_id,
        state_snapshot={
            "folder_state": next_model.folder_state,
            "snooze_until": next_model.snooze_until,
            "reply_reminder_active": next_model.reply_reminder_active,
            "thread_rev": next_model.thread_rev,
            "inbound_rev": next_model.inbound_rev,
            "last_triage_op_id": next_model.last_triage_op_id,
        },
    )

    if action in ("archive", "move_to_inbox", "snooze", "trash", "set_split"):
        enqueue_imap_triage_sync(
            email_account=email_account,
            thread_id=thread_id,
            folder_state=next_model.folder_state,
            split_category=next_model.split_category,
        )

    return {
        "status": "applied",
        "duplicate": False,
        "seq_id": event["seq_id"],
        "op_id": resolved_op_id,
        "thread_id": thread_id,
        "folder_state": next_model.folder_state,
        "split_category": next_model.split_category,
        "snooze_until": next_model.snooze_until,
        "reply_reminder_at": next_model.reply_reminder_at,
        "reply_reminder_active": next_model.reply_reminder_active,
        "thread_rev": next_model.thread_rev,
        "inbound_rev": next_model.inbound_rev,
        "undo_token": undo_dict,
    }


def apply_user_flag(
    *,
    thread_id: str,
    action: FlagActionKind,
    user: str | None = None,
    via: ActorVia = "human_ui",
    op_id: str | None = None,
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    flags = get_user_flags([thread_id], resolved_user).get(
        thread_id, {"seen": False, "starred": False, "pinned": False}
    )
    model = _to_model(doc, flags)
    next_model = apply_flag_op(model, action=action)
    saved = upsert_user_flag(
        thread_id=thread_id,
        user=resolved_user,
        seen=next_model.seen,
        starred=next_model.starred,
        pinned=next_model.pinned,
    )
    event = record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="flag_updated",
        actor_user=resolved_user,
        via=via,
        op_id=op_id,
        payload={"user": resolved_user, "action": action, **saved},
    )
    enqueue_imap_flag_sync(
        email_account=email_account,
        thread_id=thread_id,
        action=action,
    )
    return {"status": "applied", "seq_id": event["seq_id"], "thread_id": thread_id, **saved}


def undo_triage(
    *,
    thread_id: str,
    target_op_id: str,
    user: str | None = None,
    via: ActorVia = "human_ui",
    op_id: str | None = None,
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(doc.email_account)
    policy_mode = check_op_policy(
        user=resolved_user,
        email_account=email_account,
        via=via,
        op_kind="archive",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=thread_id,
                op_kind="archive",
                args={"action": "move_to_inbox", "undo_target_op_id": target_op_id},
                rationale=f"Agent proposed undoing triage operation {target_op_id}.",
                user=resolved_user,
                via=via,
            ),
        }

    event_name = frappe.db.get_value("Mail Event Log", {"op_id": target_op_id}, "name")
    if not event_name:
        raise NotFoundError(f"Operation '{target_op_id}' not found in event log.")
    event_doc = frappe.get_doc("Mail Event Log", event_name)
    raw_inverse = json.loads(str(event_doc.inverse_json or "{}"))
    if not raw_inverse or raw_inverse.get("op_id") != target_op_id:
        raise ValidationError(f"Operation '{target_op_id}' is not undoable.")

    prev_folder: FolderState = raw_inverse["previous_folder_state"]
    prev_split: SplitCategory = raw_inverse["previous_split_category"]
    undo_token = TriageUndoToken(
        op_id=target_op_id,
        previous_folder_state=prev_folder,
        previous_snooze_until=raw_inverse.get("previous_snooze_until"),
        previous_reply_reminder_at=raw_inverse.get("previous_reply_reminder_at"),
        previous_reply_reminder_active=bool(raw_inverse.get("previous_reply_reminder_active")),
        previous_split_category=prev_split,
        expected_inbound_rev=int(raw_inverse["expected_inbound_rev"]),
    )

    flags = get_user_flags([thread_id], resolved_user).get(
        thread_id, {"seen": False, "starred": False, "pinned": False}
    )
    model = _to_model(doc, flags)
    undo_op_id = op_id or next_op_id()
    restored = apply_revision_aware_undo(model, undo=undo_token, undo_op_id=undo_op_id)

    doc.folder_state = restored.folder_state
    doc.snooze_until = restored.snooze_until
    doc.reply_reminder_at = restored.reply_reminder_at
    doc.reply_reminder_active = 1 if restored.reply_reminder_active else 0
    doc.split_category = restored.split_category
    doc.thread_rev = restored.thread_rev
    doc.last_triage_op_id = restored.last_triage_op_id
    doc.save(ignore_permissions=True)

    event = record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="triage_updated",
        actor_user=resolved_user,
        via=via,
        op_id=undo_op_id,
        payload={
            "action": "undo",
            "reverted_op_id": target_op_id,
            "folder_state": restored.folder_state,
            "snooze_until": restored.snooze_until,
            "thread_rev": restored.thread_rev,
            "inbound_rev": restored.inbound_rev,
        },
    )

    record_db_write(
        golden_path="GP-02",
        action="UndoTriage",
        doctype="Mail Thread State",
        docname=thread_id,
        state_snapshot={
            "folder_state": restored.folder_state,
            "thread_rev": restored.thread_rev,
            "inbound_rev": restored.inbound_rev,
            "last_triage_op_id": restored.last_triage_op_id,
        },
    )

    enqueue_imap_triage_sync(
        email_account=email_account,
        thread_id=thread_id,
        folder_state=restored.folder_state,
        split_category=restored.split_category,
    )
    return {
        "status": "undone",
        "seq_id": event["seq_id"],
        "op_id": undo_op_id,
        "thread_id": thread_id,
        "folder_state": restored.folder_state,
        "snooze_until": restored.snooze_until,
        "thread_rev": restored.thread_rev,
        "inbound_rev": restored.inbound_rev,
    }


def acquire_claim(
    *,
    thread_id: str,
    kind: Literal["viewing", "drafting"],
    ttl_seconds: int = 90,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    now = _now_utc()
    now_str = _format_dt(now)
    existing_holder = str(doc.claim_holder or "") or None
    existing_kind = str(doc.claim_kind or "") or None
    existing_expires = str(doc.claim_expires_at or "") or None
    active_foreign_draft = (
        existing_holder is not None
        and existing_holder != resolved_user
        and existing_kind == "drafting"
        and existing_expires is not None
        and existing_expires > now_str
    )

    if active_foreign_draft:
        if kind == "drafting":
            raise CollisionBlockedError(
                f"{existing_holder} already holds the drafting lease on this conversation.",
                details={
                    "claim_holder": existing_holder,
                    "claim_epoch": int(doc.claim_epoch or 0),
                    "claim_expires_at": existing_expires,
                },
            )
        # Never overwrite an active foreign drafting claim with a viewing claim.
        return {
            "thread_id": thread_id,
            "claim_holder": existing_holder,
            "claim_kind": existing_kind,
            "claim_epoch": int(doc.claim_epoch or 0),
            "claim_expires_at": existing_expires,
        }

    new_epoch = int(doc.claim_epoch or 0) + 1
    expires = _format_dt(now + timedelta(seconds=max(10, min(ttl_seconds, 600))))
    doc.claim_holder = resolved_user
    doc.claim_kind = kind
    doc.claim_epoch = new_epoch
    doc.claim_expires_at = expires
    doc.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="claim_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "claim_holder": resolved_user,
            "claim_kind": kind,
            "claim_epoch": new_epoch,
            "claim_expires_at": expires,
        },
    )

    record_db_write(
        golden_path="GP-04",
        action="AcquireClaim",
        doctype="Mail Thread State",
        docname=thread_id,
        state_snapshot={
            "claim_holder": resolved_user,
            "claim_kind": kind,
            "claim_epoch": new_epoch,
        },
    )

    return {
        "thread_id": thread_id,
        "claim_holder": resolved_user,
        "claim_kind": kind,
        "claim_epoch": new_epoch,
        "claim_expires_at": expires,
    }


def release_claim(
    *,
    thread_id: str,
    claim_epoch: int | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    if doc.claim_holder == resolved_user and (claim_epoch is None or int(doc.claim_epoch or 0) == claim_epoch):
        doc.claim_holder = None
        doc.claim_kind = ""
        doc.claim_expires_at = None
        doc.save(ignore_permissions=True)
        record_event(
            email_account=email_account,
            thread_id=thread_id,
            event_type="claim_updated",
            actor_user=resolved_user,
            via=via,
            payload={"claim_holder": None, "claim_kind": None, "claim_epoch": int(doc.claim_epoch or 0)},
        )
    return {"thread_id": thread_id, "released": True}


def process_due_timers(*, now_iso: str | None = None) -> dict[str, int]:
    cutoff = now_iso or _format_dt(_now_utc())
    due_rows = frappe.get_all(
        "Mail Thread State",
        filters={"folder_state": "snoozed", "snooze_until": ["<=", cutoff]},
        pluck="name",
        ignore_permissions=True,
    )
    reminder_rows = frappe.get_all(
        "Mail Thread State",
        filters={"reply_reminder_active": 1, "reply_reminder_at": ["<=", cutoff]},
        pluck="name",
        ignore_permissions=True,
    )
    all_ids = sorted({str(n) for n in due_rows} | {str(n) for n in reminder_rows})
    woken = 0
    for tid in all_ids:
        doc = frappe.get_doc("Mail Thread State", tid)
        model = _to_model(doc, {"seen": True, "starred": False, "pinned": False})
        op_id = next_op_id()
        next_model, changed = apply_due_timer(model, now_iso=cutoff, op_id=op_id)
        if not changed:
            continue
        doc.folder_state = next_model.folder_state
        doc.snooze_until = next_model.snooze_until
        doc.reply_reminder_active = 1 if next_model.reply_reminder_active else 0
        doc.reply_reminder_at = next_model.reply_reminder_at
        doc.thread_rev = next_model.thread_rev
        doc.last_triage_op_id = next_model.last_triage_op_id
        doc.save(ignore_permissions=True)
        frappe.db.set_value("Mail User Thread Flag", {"thread_id": tid}, "seen", 0)
        record_event(
            email_account=str(doc.email_account),
            thread_id=tid,
            event_type="triage_updated",
            actor_user="Administrator",
            via="system",
            op_id=op_id,
            payload={
                "action": "timer_wake",
                "folder_state": next_model.folder_state,
                "thread_rev": next_model.thread_rev,
            },
        )
        enqueue_imap_triage_sync(
            email_account=str(doc.email_account),
            thread_id=tid,
            folder_state=next_model.folder_state,
            split_category=next_model.split_category,
        )
        enqueue_imap_flag_sync(
            email_account=str(doc.email_account),
            thread_id=tid,
            action="mark_unread",
        )
        woken += 1
    return {"processed": len(all_ids), "woken": woken}
