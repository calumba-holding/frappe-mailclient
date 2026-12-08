"""Scheduled background jobs for snooze wake-up, reply reminders, and sealed send release."""

from __future__ import annotations

from datetime import UTC, datetime

import frappe

from mailclient.mail import process_due_timers, release_sealed_draft


def process_due_snoozes_and_reminders() -> dict[str, int]:
    timer_result = process_due_timers()
    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    due_drafts = frappe.get_all(
        "Mail Draft",
        filters={"draft_state": "queued_undo", "send_after": ["<=", now_str]},
        pluck="name",
        ignore_permissions=True,
    )
    released = 0
    for idx, draft_id in enumerate(due_drafts):
        sp = f"mailclient_release_{idx}"
        frappe.db.savepoint(sp)
        try:
            outcome = release_sealed_draft(draft_id=str(draft_id), via="system")
            if outcome.get("status") == "sent":
                released += 1
        except Exception:
            frappe.db.rollback(save_point=sp)
            frappe.log_error(title="Mailclient sealed draft release failed")
    return {"woken": timer_result["woken"], "released_drafts": released}
