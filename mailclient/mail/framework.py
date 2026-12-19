"""Frappe document hook adapters (ADR-0001)."""

from __future__ import annotations

from typing import Any

import frappe

from mailclient.mail import (
    TransactionLostError,
    ensure_event_sequence,
    record_event,
    sync_communication_to_thread,
)


def on_after_migrate() -> None:
    from mailclient.mail import ensure_desktop_icon

    ensure_event_sequence()
    ensure_desktop_icon()


def on_communication_after_insert(doc: Any, method: str | None = None) -> None:
    _ = method
    try:
        sync_communication_to_thread(doc, is_new=True)
    except TransactionLostError:
        raise
    except Exception:
        frappe.log_error(title="Mailclient communication after_insert sync failed")


def on_communication_on_update(doc: Any, method: str | None = None) -> None:
    _ = method
    if getattr(doc, "communication_medium", None) != "Email":
        return
    email_account = str(getattr(doc, "email_account", "") or "")
    if not email_account:
        return
    try:
        sync_communication_to_thread(doc, is_new=False)
    except TransactionLostError:
        raise
    except Exception:
        frappe.log_error(title="Mailclient communication on_update sync failed")


def on_communication_on_trash(doc: Any, method: str | None = None) -> None:
    _ = method
    email_account = str(getattr(doc, "email_account", "") or "")
    if not email_account:
        return
    try:
        record_event(
            email_account=email_account,
            thread_id="",
            event_type="triage_updated",
            actor_user=str(frappe.session.user or "Administrator"),
            via="system",
            payload={"action": "communication_trashed", "communication": str(doc.name)},
        )
    except Exception:
        frappe.log_error(title="Mailclient communication on_trash sync failed")


def on_todo_changed(doc: Any, method: str | None = None) -> None:
    _ = method
    todo_name = str(getattr(doc, "name", "") or "")
    if not todo_name or not frappe.db.exists("Mail Handoff", todo_name):
        return
    from mailclient.mail import sync_handoff_from_todo

    try:
        sync_handoff_from_todo(todo_name, doc)
    except Exception:
        frappe.log_error(title="Mailclient ToDo hook sync failed")


class MailclientEmailQueue:
    """Use Frappe's single post-delivery append callback with the final MIME, including attachments."""

    message_id: str | None
    communication: str | None

    def get_email_account(self, raise_error: bool = False) -> Any:
        from copy import copy
        from functools import partial

        from mailclient.mail import append_sent_copy

        parent: Any = super()
        account = parent.get_email_account(raise_error=raise_error)
        if not (
            account
            and account.enable_incoming
            and account.use_imap
            and self.communication
            and (self.message_id or "").strip("<>").startswith("mailclient-")
            and frappe.db.exists("Mail Draft", {"sent_communication": self.communication, "email_account": account.name})
        ):
            return account

        # The account is cached and shared with unrelated Frappe mail. Override only this send's copy.
        scoped = copy(account)
        scoped.flags = copy(account.flags)
        scoped.append_emails_to_sent_folder = 1
        scoped.append_email_to_sent_folder = partial(append_sent_copy, scoped)
        return scoped
