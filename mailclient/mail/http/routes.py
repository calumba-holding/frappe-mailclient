"""HTTP/RPC transport endpoints calling only mailclient.mail public facades (ADR-0001)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import frappe

from mailclient import mail
from mailclient.mail.http.shapes import parse_expected_draft_revision


def _parse_json_arg(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return json.loads(value)
    return value


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes")


def _via_header() -> Any:
    request = getattr(frappe.local, "request", None)
    if request is not None:
        # API key / Bearer token auth is always treated as server MCP/API, never human_ui.
        auth = str(request.headers.get("Authorization", "")).strip()
        if auth:
            return "mcp"
        raw = str(request.headers.get("X-Mailclient-Via", "human_ui")).strip().lower()
        if raw in ("human_ui", "webmcp", "mcp"):
            return raw
    return "human_ui"


def _run_facade(fn: Callable[[], Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "data": fn()}
    except mail.MailClientError as exc:
        frappe.local.response["http_status_code"] = exc.http_status
        return {
            "ok": False,
            "error": {"code": exc.code, "message": exc.message, "details": exc.details},
        }


@frappe.whitelist()
def get_boot_context() -> dict[str, Any]:
    via = _via_header()
    return _run_facade(lambda: mail.get_boot_context(include_csrf=via != "mcp"))


@frappe.whitelist()
def list_accounts() -> dict[str, Any]:
    return _run_facade(lambda: mail.list_user_accounts())


@frappe.whitelist()
def set_account_enabled(email_account: str, enabled: Any = True) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.set_account_enabled_for_mailclient(
            email_account=email_account,
            enabled=_parse_bool(enabled, True),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def save_user_settings(settings: Any = None) -> dict[str, Any]:
    parsed = _parse_json_arg(settings, {})
    return _run_facade(
        lambda: mail.save_user_settings(
            settings=parsed if isinstance(parsed, dict) else {},
            via=_via_header(),
        )
    )


@frappe.whitelist()
def list_imap_sync_configs() -> dict[str, Any]:
    return _run_facade(lambda: mail.list_imap_sync_configs())


@frappe.whitelist()
def save_imap_sync_config(email_account: str, config: Any = None) -> dict[str, Any]:
    parsed = _parse_json_arg(config, {})
    return _run_facade(
        lambda: mail.save_imap_sync_config(
            email_account=email_account,
            config=parsed if isinstance(parsed, dict) else {},
            via=_via_header(),
        )
    )


@frappe.whitelist(methods=["POST"])
def restore_sent(email_account: str, action: str = "preview", digest: str = "") -> dict[str, Any]:
    return _run_facade(
        lambda: mail.restore_sent(email_account=email_account, action=action, digest=digest, via=_via_header())
    )


@frappe.whitelist()
def read_imap_folder(
    email_account: str, folder: str, before: int = 0, uid: int = 0, uidvalidity: str = "", mailbox: str = ""
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.read_imap_folder(
            email_account=email_account, folder=folder, before=before, uid=uid,
            uidvalidity=uidvalidity, mailbox=mailbox, via=_via_header(),
        )
    )


@frappe.whitelist()
def discover_imap_folders(email_account: str) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.discover_imap_folders(
            email_account=email_account,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def list_conversations(
    email_account: str | None = None,
    folder: str = "inbox",
    split_category: str | None = None,
    query: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    folder_val: Any = folder if folder in ("inbox", "archived", "snoozed", "trashed", "all", "starred", "pinned") else "inbox"
    split_val: Any = split_category if split_category in ("primary", "updates", "forums", "promotions") else None
    return _run_facade(
        lambda: mail.list_conversations(
            email_account=email_account or None,
            folder=folder_val,
            split_category=split_val,
            query=query,
            limit=int(limit),
            offset=int(offset),
        )
    )


@frappe.whitelist()
def get_conversation(thread_id: str, include_linked_context: Any = True) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.get_conversation_detail(
            thread_id=thread_id,
            include_linked_context=_parse_bool(include_linked_context, True),
        )
    )


@frappe.whitelist()
def list_sync_threads(after_thread_id: str = "", limit: Any = None) -> dict[str, Any]:
    return _run_facade(lambda: mail.list_sync_threads(after_thread_id=str(after_thread_id or ""), limit=limit))


@frappe.whitelist()
def get_conversations_batch(thread_ids: Any = None, include_linked_context: Any = False) -> dict[str, Any]:
    def run() -> Any:
        try:
            parsed_ids = _parse_json_arg(thread_ids, None)
        except ValueError as exc:
            raise mail.ValidationError("thread_ids must be a JSON array of thread IDs.") from exc
        return mail.get_conversations_batch(
            thread_ids=parsed_ids,
            include_linked_context=_parse_bool(include_linked_context, False),
        )

    return _run_facade(run)


@frappe.whitelist()
def get_deltas(since_seq: Any = None, seen_op_ids: Any = None, limit: Any = None) -> dict[str, Any]:
    def run() -> Any:
        try:
            parsed_seen = _parse_json_arg(seen_op_ids, None)
        except ValueError as exc:
            raise mail.ValidationError("seen_op_ids must be a JSON array of op IDs.") from exc
        if parsed_seen is not None and not isinstance(parsed_seen, list):
            raise mail.ValidationError("seen_op_ids must be a JSON array of op IDs.")
        return mail.get_deltas_since(
            since_seq=since_seq,
            seen_op_ids=[str(item) for item in parsed_seen] if parsed_seen else None,
            limit=limit,
        )

    return _run_facade(run)


@frappe.whitelist()
def triage(
    thread_id: str,
    action: str,
    op_id: str | None = None,
    snooze_until: str | None = None,
    reply_reminder_at: str | None = None,
    split_category: str | None = None,
    expected_thread_rev: int | str | None = None,
    rationale: str = "",
) -> dict[str, Any]:
    action_val: Any = action
    split_val: Any = split_category if split_category in ("primary", "updates", "forums", "promotions") else None
    expected_rev = int(expected_thread_rev) if expected_thread_rev is not None and expected_thread_rev != "" else None
    return _run_facade(
        lambda: mail.apply_triage(
            thread_id=thread_id,
            action=action_val,
            via=_via_header(),
            op_id=op_id or None,
            snooze_until=snooze_until or None,
            reply_reminder_at=reply_reminder_at or None,
            split_category=split_val,
            expected_thread_rev=expected_rev,
            rationale=rationale,
        )
    )


@frappe.whitelist()
def undo_triage(thread_id: str, target_op_id: str, op_id: str | None = None) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.undo_triage(
            thread_id=thread_id,
            target_op_id=target_op_id,
            via=_via_header(),
            op_id=op_id or None,
        )
    )


@frappe.whitelist()
def toggle_flag(thread_id: str, action: str, op_id: str | None = None) -> dict[str, Any]:
    action_val: Any = action
    return _run_facade(
        lambda: mail.apply_user_flag(
            thread_id=thread_id,
            action=action_val,
            via=_via_header(),
            op_id=op_id or None,
        )
    )


@frappe.whitelist()
def acquire_claim(thread_id: str, kind: str = "viewing", ttl_seconds: int = 90) -> dict[str, Any]:
    kind_val: Any = "drafting" if kind == "drafting" else "viewing"
    return _run_facade(
        lambda: mail.acquire_claim(
            thread_id=thread_id,
            kind=kind_val,
            ttl_seconds=int(ttl_seconds),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def release_claim(thread_id: str, claim_epoch: int | str | None = None) -> dict[str, Any]:
    epoch_val = int(claim_epoch) if claim_epoch is not None and claim_epoch != "" else None
    return _run_facade(
        lambda: mail.release_claim(thread_id=thread_id, claim_epoch=epoch_val, via=_via_header())
    )


@frappe.whitelist()
def upsert_draft(
    email_account: str,
    recipients: Any,
    subject: str,
    body_html: str,
    thread_id: str | None = None,
    draft_id: str | None = None,
    cc: Any = None,
    bcc: Any = None,
    blocks: Any = None,
    cited_entities: Any = None,
    rationale: str = "",
    attachment_files: Any = None,
    client_draft_id: str | None = None,
    client_draft_revision: int | None = None,
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.create_or_update_draft(
            email_account=email_account,
            recipients=list(_parse_json_arg(recipients, [])),
            subject=subject,
            body_html=body_html,
            thread_id=thread_id or None,
            draft_id=draft_id or None,
            client_draft_id=client_draft_id,
            client_draft_revision=client_draft_revision,
            cc=list(_parse_json_arg(cc, [])),
            bcc=list(_parse_json_arg(bcc, [])),
            blocks=_parse_json_arg(blocks, None),
            cited_entities=_parse_json_arg(cited_entities, None),
            rationale=rationale,
            attachment_files=(
                None if attachment_files is None else list(_parse_json_arg(attachment_files, []))
            ),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def patch_draft_block(
    draft_id: str,
    target_block_id: str,
    new_html: str,
    expected_block_sha256: str | None = None,
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.patch_draft_block(
            draft_id=draft_id,
            target_block_id=target_block_id,
            new_html=new_html,
            expected_block_sha256=expected_block_sha256 or None,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def seal_and_send(
    draft_id: str,
    undo_window_seconds: int = 5,
    expected_payload_sha256: str | None = None,
    expected_draft_revision: Any = None,
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.seal_and_queue_draft(
            draft_id=draft_id,
            undo_window_seconds=int(undo_window_seconds),
            expected_payload_sha256=expected_payload_sha256 or None,
            expected_draft_revision=parse_expected_draft_revision(expected_draft_revision, form_encoded=True),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def cancel_send(draft_id: str, expected_draft_revision: Any = None) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.cancel_queued_send(
            draft_id=draft_id,
            expected_draft_revision=parse_expected_draft_revision(expected_draft_revision, form_encoded=True),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def release_send(
    draft_id: str,
    force_immediate: Any = False,
    expected_draft_revision: Any = None,
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.release_sealed_draft(
            draft_id=draft_id,
            force_immediate=_parse_bool(force_immediate, False),
            expected_draft_revision=parse_expected_draft_revision(expected_draft_revision, form_encoded=True),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def list_proposals(status: str = "proposed", thread_id: str | None = None) -> dict[str, Any]:
    status_val: Any = status if status in ("proposed", "applied", "rejected", "superseded", "all") else "proposed"
    return _run_facade(lambda: mail.list_proposals(status=status_val, thread_id=thread_id or None))


@frappe.whitelist()
def create_proposal(
    thread_id: str,
    op_kind: str,
    args: Any,
    rationale: str = "",
    target_draft: str | None = None,
    target_block_id: str | None = None,
    target_block_sha256: str | None = None,
) -> dict[str, Any]:
    op_val: Any = op_kind
    return _run_facade(
        lambda: mail.create_proposal(
            thread_id=thread_id,
            op_kind=op_val,
            args=dict(_parse_json_arg(args, {})),
            rationale=rationale,
            target_draft=target_draft or None,
            target_block_id=target_block_id or None,
            target_block_sha256=target_block_sha256 or None,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def decide_proposal(proposal_id: str, decision: str, note: str = "") -> dict[str, Any]:
    dec_val: Any = "accept" if decision == "accept" else "reject"
    return _run_facade(
        lambda: mail.decide_proposal(
            proposal_id=proposal_id,
            decision=dec_val,
            note=note,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def link_doctype(thread_id: str, link_doctype: str, link_name: str) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.link_doctype_to_thread(
            thread_id=thread_id,
            link_doctype=link_doctype,
            link_name=link_name,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def unlink_doctype(thread_id: str, link_doctype: str, link_name: str) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.unlink_doctype_from_thread(
            thread_id=thread_id,
            link_doctype=link_doctype,
            link_name=link_name,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def search_doctypes(query: str = "", doctype: str | None = None, limit: int = 12) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.search_linkable_records(
            query=query,
            doctype=doctype or None,
            limit=int(limit),
        )
    )


@frappe.whitelist()
def list_doctype_verbs(doctype: str, docname: str) -> dict[str, Any]:
    return _run_facade(lambda: mail.list_doctype_verbs(doctype=doctype, docname=docname))


@frappe.whitelist()
def execute_doctype_verb(
    thread_id: str,
    doctype: str,
    docname: str,
    verb: str,
    expected_modified: str | None = None,
    params: Any = None,
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.execute_doctype_verb(
            thread_id=thread_id,
            doctype=doctype,
            docname=docname,
            verb=verb,
            expected_modified=expected_modified or None,
            params=dict(_parse_json_arg(params, {})),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def create_todo(
    thread_id: str,
    allocated_to: str,
    description: str,
    priority: str = "Medium",
    due_date: str | None = None,
) -> dict[str, Any]:
    prio_val: Any = priority if priority in ("High", "Medium", "Low") else "Medium"
    return _run_facade(
        lambda: mail.create_thread_todo(
            thread_id=thread_id,
            allocated_to=allocated_to,
            description=description,
            priority=prio_val,
            due_date=due_date or None,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def list_todos(
    scope: str = "assigned_to_me",
    thread_id: str | None = None,
    include_closed: Any = False,
) -> dict[str, Any]:
    scope_val: Any = scope if scope in ("assigned_to_me", "team", "thread") else "assigned_to_me"
    return _run_facade(
        lambda: mail.list_todos(
            scope=scope_val,
            thread_id=thread_id or None,
            include_closed=_parse_bool(include_closed, False),
        )
    )


@frappe.whitelist()
def update_todo(
    todo_name: str,
    status: str | None = None,
    allocated_to: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    status_val: Any = status if status in ("Open", "Closed", "Cancelled") else None
    prio_val: Any = priority if priority in ("High", "Medium", "Low") else None
    return _run_facade(
        lambda: mail.update_todo_status(
            todo_name=todo_name,
            status=status_val,
            allocated_to=allocated_to or None,
            priority=prio_val,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def claim_handoff(todo_name: str, ttl_seconds: int = 300) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.claim_handoff(
            todo_name=todo_name,
            ttl_seconds=int(ttl_seconds),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def hand_back_handoff(
    todo_name: str,
    lease_generation: int,
    hand_back_to: str | None = None,
    summary_note: str = "",
) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.hand_back_handoff(
            todo_name=todo_name,
            lease_generation=int(lease_generation),
            hand_back_to=hand_back_to or None,
            summary_note=summary_note,
            via=_via_header(),
        )
    )


@frappe.whitelist()
def add_comment(thread_id: str, content: str, mentions: Any = None) -> dict[str, Any]:
    return _run_facade(
        lambda: mail.add_internal_comment(
            thread_id=thread_id,
            content=content,
            mentions=list(_parse_json_arg(mentions, [])),
            via=_via_header(),
        )
    )


@frappe.whitelist()
def check_realtime_permission(email_account: str | None = None, thread_id: str | None = None) -> dict[str, Any]:
    def _check() -> dict[str, Any]:
        if thread_id:
            detail = mail.get_conversation_detail(thread_id=thread_id, include_linked_context=False)
            return {"allowed": True, "email_account": detail["thread"]["email_account"], "thread_id": thread_id}
        if email_account:
            mail.assert_account_access(email_account)
            return {"allowed": True, "email_account": email_account}
        return {"allowed": False}

    return _run_facade(_check)
