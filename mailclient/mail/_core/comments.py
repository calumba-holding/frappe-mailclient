"""Internal team comments and mentions stored natively on Frappe Comment."""

from __future__ import annotations

from typing import Any

import frappe

from mailclient.mail._core.accounts import assert_account_access
from mailclient.mail._core.errors import NotFoundError, ValidationError
from mailclient.mail._core.events import record_event
from mailclient.mail._core.sanitize import sanitize_email_html
from mailclient.mail._core.triage_policy import ActorVia
from mailclient.mail._core.write_trace import record_db_write


def add_internal_comment(
    *,
    thread_id: str,
    content: str,
    mentions: list[str] | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    thread_doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(thread_doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    safe_html = sanitize_email_html(content).strip()
    if not safe_html:
        raise ValidationError("Internal comment cannot be empty.")

    comment = frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Comment",
            "reference_doctype": "Communication",
            "reference_name": str(thread_doc.root_communication),
            "comment_email": resolved_user,
            "comment_by": resolved_user,
            "content": safe_html,
        }
    )
    comment.insert(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="comment_added",
        actor_user=resolved_user,
        via=via,
        payload={
            "comment_name": str(comment.name),
            "author": resolved_user,
            "content": safe_html,
            "mentions": mentions or [],
        },
    )

    record_db_write(
        golden_path="GP-04",
        action="AddInternalComment",
        doctype="Comment",
        docname=str(comment.name),
        state_snapshot={
            "thread_id": thread_id,
            "author": resolved_user,
            "internal_only": True,
        },
    )

    return {
        "name": str(comment.name),
        "thread_id": thread_id,
        "author": resolved_user,
        "content": safe_html,
        "creation": str(comment.creation or ""),
    }
