"""Collaborative drafts, block-level patches, cryptographic human Send Seal, and outbound delivery."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from functools import partial
from typing import Any

import frappe

from mailclient.mail._core.accounts import assert_account_access, check_op_policy, is_agent_user
from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    CollisionBlockedError,
    HumanSealRequiredError,
    MailClientError,
    NotFoundError,
    PolicyDeniedError,
    SealMismatchError,
    StaleRevisionError,
    TransactionLostError,
    ValidationError,
)
from mailclient.mail._core.events import record_event
from mailclient.mail._core.sanitize import (
    normalize_email_list,
    sanitize_email_html,
    validate_no_header_injection,
)
from mailclient.mail._core.triage_policy import (
    DRAFT_STATES_INVALIDATED_BY_INBOUND,
    ActorVia,
    DraftBlock,
    DraftEvent,
    DraftState,
    apply_block_patch,
    compute_draft_payload_sha256,
    draft_keeps_seal,
    make_draft_block,
    transition_draft,
    validate_send_seal,
)
from mailclient.mail._core.write_trace import record_db_write


def _new_message_id() -> str:
    # Frappe strips angle-bracketed IDs from Data and Small Text fields. Only MIME needs brackets.
    return f"mailclient-{uuid.uuid4().hex}@frappe.local"


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _format_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _lock_draft(draft_id: str) -> Any:
    """Locking read: every writer checks the latest committed row, never its transaction snapshot."""
    if not frappe.db.sql("SELECT name FROM `tabMail Draft` WHERE name = %s FOR UPDATE", (draft_id,)):
        raise NotFoundError(f"Draft '{draft_id}' not found.")
    return frappe.get_doc("Mail Draft", draft_id, for_update=True)


def lock_thread_state(thread_id: str) -> Any | None:
    """Lock order is conversation before draft for inbound invalidation and release, so they cannot deadlock."""
    if not frappe.db.sql("SELECT name FROM `tabMail Thread State` WHERE name = %s FOR UPDATE", (thread_id,)):
        return None
    return frappe.get_doc("Mail Thread State", thread_id, for_update=True)


def _apply_transition(doc: Any, event: DraftEvent) -> DraftState:
    """Every committed transition bumps draft_revision, so a reseal of identical content is a new revision."""
    target = transition_draft(doc.draft_state, event)
    doc.draft_state = target
    # Once another writer acts on this draft, delayed creates must never edit it.
    doc.client_draft_revision = 0
    doc.draft_revision = int(doc.draft_revision or 1) + 1
    if not draft_keeps_seal(target):
        doc.sealed_by = None
        doc.sealed_at = None
        doc.sealed_sha256 = None
        doc.send_after = None
    return target


def _assert_expected_revision(doc: Any, expected: object) -> None:
    """Optional fence for delayed Undo Send and Send now commands; None keeps legacy ID-only semantics.

    Release bumps the revision exactly once, so a sent row accepts only the seal revision that sent it.
    """
    if expected is None:
        return
    if type(expected) is not int or expected < 1:
        raise ValidationError("expected_draft_revision must be a positive integer.")
    actual = int(doc.draft_revision or 1)
    if expected != (actual - 1 if str(doc.draft_state) == "sent" else actual):
        raise StaleRevisionError(
            "The draft changed since this command was issued; reload it before retrying.",
            details={"expected_draft_revision": expected, "actual_draft_revision": actual},
        )


def _thread_send_context(doc: Any, thread_doc: Any | None) -> tuple[int, str | None, str | None]:
    """Current inbound_rev, root Communication and foreign-claim holder of the draft's conversation."""
    if thread_doc is None:
        return int(doc.base_inbound_rev or 1), None, None
    active_holder: str | None = None
    if (
        thread_doc.claim_holder
        and thread_doc.claim_kind == "drafting"
        and thread_doc.claim_expires_at
        and str(thread_doc.claim_expires_at) > _format_dt(_now_utc())
    ):
        active_holder = str(thread_doc.claim_holder)
    return int(thread_doc.inbound_rev or 1), str(thread_doc.root_communication), active_holder


def _record_blocked(doc: Any, *, sealer: str, error: MailClientError) -> None:
    """Best effort: a failed notice is undone to its savepoint and logged, never undoing the saved block.

    A failure that also took the savepoint (a deadlock rolls back the whole transaction) lost the block
    with it, so it is raised for the caller to fail and retry.
    """
    frappe.db.savepoint("mailclient_blocked_notice")
    try:
        _write_blocked_notice(doc, sealer=sealer, error=error)
    except Exception:
        try:
            frappe.db.rollback(save_point="mailclient_blocked_notice")
        except Exception as exc:
            raise TransactionLostError("The blocked draft notice lost its transaction.") from exc
        frappe.log_error(title="Mailclient blocked draft notification failed")


def _write_blocked_notice(doc: Any, *, sealer: str, error: MailClientError) -> None:
    record_event(
        email_account=str(doc.email_account),
        thread_id=str(doc.thread_id or ""),
        event_type="draft_updated",
        actor_user=sealer or "Administrator",
        via="system",
        payload={
            "draft_id": str(doc.name),
            "draft_state": str(doc.draft_state),
            "blocked_reason": error.code,
            "message": error.message,
        },
    )
    record_db_write(
        golden_path="GP-03",
        action="BlockSealedDraft",
        doctype="Mail Draft",
        docname=str(doc.name),
        state_snapshot={"draft_state": str(doc.draft_state), "sealed_by": None, "blocked_reason": error.code},
    )


def invalidate_thread_drafts(*, thread_id: str) -> None:
    """An inbound reply makes the thread's open drafts stale and supersedes its open proposals.

    The caller holds the conversation lock; drafts are locked before proposals, the same order proposal
    acceptance uses. Every row is saved before any blocked notification, and a failing notification is
    contained, so it neither leaves a draft sendable nor aborts the caller's inbound routing.
    """
    placeholders = ", ".join(["%s"] * len(DRAFT_STATES_INVALIDATED_BY_INBOUND))
    rows = frappe.db.sql(
        "SELECT name FROM `tabMail Draft` WHERE thread_id = %s "
        f"AND draft_state IN ({placeholders}) ORDER BY name FOR UPDATE",
        (thread_id, *DRAFT_STATES_INVALIDATED_BY_INBOUND),
    )
    blocked: list[tuple[Any, str]] = []
    for (name,) in rows:
        doc = frappe.get_doc("Mail Draft", str(name), for_update=True)
        if str(doc.draft_state) == "queued_undo":
            blocked.append((doc, str(doc.sealed_by or "")))
        _apply_transition(doc, "inbound")
        doc.save(ignore_permissions=True)
    frappe.db.set_value("Mail Proposal", {"thread_id": thread_id, "status": "proposed"}, "status", "superseded")
    for doc, sealer in blocked:
        _record_blocked(
            doc,
            sealer=sealer,
            error=CollisionBlockedError("A new reply arrived after sealing; review and seal again."),
        )


def _serialize_blocks(blocks: tuple[DraftBlock, ...]) -> tuple[str, str]:
    blocks_payload = [
        {"block_id": b.block_id, "html": b.html, "sha256": b.sha256}
        for b in blocks
    ]
    rendered = "\n".join(b.html for b in blocks)
    return json.dumps(blocks_payload), rendered


def _parse_blocks(raw_json: str) -> tuple[DraftBlock, ...]:
    parsed = json.loads(raw_json or "[]")
    blocks: list[DraftBlock] = []
    for item in parsed:
        blocks.append(make_draft_block(str(item["block_id"]), sanitize_email_html(str(item["html"]))))
    return tuple(blocks)


def _recompute_payload_hash(doc: Any) -> str:
    return compute_draft_payload_sha256(
        draft_id=str(doc.name),
        email_account=str(doc.email_account),
        recipients=json.loads(str(doc.recipients_json or "[]")),
        cc=json.loads(str(doc.cc_json or "[]")),
        bcc=json.loads(str(doc.bcc_json or "[]")),
        subject=str(doc.subject or ""),
        body_html=str(doc.body_html or ""),
        attachment_hashes=json.loads(str(doc.attachment_files_json or "[]")),
        base_inbound_rev=int(doc.base_inbound_rev or 1),
    )


def _validate_attachment_files(files: list[str], user: str) -> list[str]:
    """Accept only File docs attached to a Communication on an account the user can read."""
    clean = sorted({str(f).strip() for f in files if str(f).strip()})
    if len(clean) > 50:
        raise ValidationError("Too many attachments.")
    for file_name in clean:
        row = frappe.db.get_value(
            "File", file_name, ["attached_to_doctype", "attached_to_name"], as_dict=True
        )
        if not row or row.get("attached_to_doctype") != "Communication" or not row.get("attached_to_name"):
            raise ValidationError(f"Attachment '{file_name}' is not a mail attachment.")
        comm_account = frappe.db.get_value("Communication", row["attached_to_name"], "email_account")
        if not comm_account:
            raise ValidationError(f"Attachment '{file_name}' is not a mail attachment.")
        assert_account_access(str(comm_account), user=user)
    return clean


def _serialize_attachments(doc: Any) -> list[dict[str, str]]:
    names = json.loads(str(doc.attachment_files_json or "[]"))
    if not names:
        return []
    rows = frappe.get_all(
        "File",
        filters={"name": ["in", names]},
        fields=["name", "file_name"],
        ignore_permissions=True,
    )
    return [{"name": str(r["name"]), "file_name": str(r["file_name"] or r["name"])} for r in rows]


def _serialize_draft(doc: Any) -> dict[str, Any]:
    return {
        "name": str(doc.name),
        "thread_id": str(doc.thread_id) if doc.thread_id else None,
        "email_account": str(doc.email_account),
        "owner_user": str(doc.owner_user),
        "actor_kind": str(doc.actor_kind),
        "draft_state": str(doc.draft_state),
        "base_thread_rev": int(doc.base_thread_rev or 1),
        "base_inbound_rev": int(doc.base_inbound_rev or 1),
        "draft_revision": int(doc.draft_revision or 1),
        "recipients": json.loads(str(doc.recipients_json or "[]")),
        "cc": json.loads(str(doc.cc_json or "[]")),
        "bcc": json.loads(str(doc.bcc_json or "[]")),
        "subject": str(doc.subject or ""),
        "blocks": json.loads(str(doc.blocks_json or "[]")),
        "body_html": str(doc.body_html or ""),
        "cited_entities": json.loads(str(doc.cited_entities_json or "[]")),
        "attachments": _serialize_attachments(doc),
        "rationale": str(doc.rationale or ""),
        "payload_sha256": str(doc.payload_sha256 or ""),
        "sealed_by": str(doc.sealed_by) if doc.sealed_by else None,
        "sealed_sha256": str(doc.sealed_sha256) if doc.sealed_sha256 else None,
        "send_after": str(doc.send_after) if doc.send_after else None,
        "sent_communication": str(doc.sent_communication) if doc.sent_communication else None,
        "message_id_header": str(doc.message_id_header or ""),
        "supports_send_revision": True,
    }


def _insert_draft(doc: Any) -> str | None:
    """Insert once or return the draft ID from a previous save of this composer."""
    if not doc.client_draft_key:
        doc.insert(ignore_permissions=True)
        return None

    filters = {"client_draft_key": doc.client_draft_key}
    existing = frappe.db.get_value("Mail Draft", filters, "name")
    if existing:
        return str(existing)

    # A missing row cannot serialize two first saves. The unique index arbitrates them.
    frappe.db.savepoint("insert_client_draft")
    try:
        doc.insert(ignore_permissions=True)
    except frappe.UniqueValidationError as exc:
        frappe.db.rollback(save_point="insert_client_draft")
        # With InnoDB snapshot isolation the winner is invisible until the next request.
        raise StaleRevisionError("A concurrent request created this draft. Save again.") from exc
    return None


def create_or_update_draft(
    *,
    email_account: str,
    recipients: list[str],
    subject: str,
    body_html: str,
    thread_id: str | None = None,
    draft_id: str | None = None,
    client_draft_id: str | None = None,
    client_draft_revision: int | None = None,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    blocks: list[dict[str, str]] | None = None,
    cited_entities: list[dict[str, str]] | None = None,
    rationale: str = "",
    attachment_files: list[str] | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    assert_account_access(email_account, user=resolved_user)
    clean_attachments = (
        None if attachment_files is None else _validate_attachment_files(attachment_files, resolved_user)
    )

    clean_subject = validate_no_header_injection("subject", subject)
    clean_recipients = normalize_email_list(recipients)
    clean_cc = normalize_email_list(cc or [])
    clean_bcc = normalize_email_list(bcc or [])
    if not clean_recipients:
        raise ValidationError("At least one valid recipient email address is required.")

    if blocks:
        block_models = tuple(
            make_draft_block(str(b["block_id"]), sanitize_email_html(str(b["html"])))
            for b in blocks
        )
    else:
        block_models = (make_draft_block("b1", sanitize_email_html(body_html)),)
    blocks_json, rendered_html = _serialize_blocks(block_models)

    base_thread_rev = 1
    base_inbound_rev = 1
    if thread_id:
        if not frappe.db.exists("Mail Thread State", thread_id):
            raise NotFoundError(f"Conversation '{thread_id}' not found.")
        thread_doc = frappe.get_doc("Mail Thread State", thread_id)
        if str(thread_doc.email_account) != email_account:
            raise ValidationError("Draft email_account does not match conversation email_account.")
        base_thread_rev = int(thread_doc.thread_rev or 1)
        base_inbound_rev = int(thread_doc.inbound_rev or 1)

    agent_actor = is_agent_user(resolved_user) or via != "human_ui"
    actor_kind = "mcp_agent" if via == "mcp" else ("webmcp_agent" if via == "webmcp" else "human")
    save_event: DraftEvent = "agent_save" if agent_actor else "human_save"

    client_key = None
    if client_draft_id is not None or client_draft_revision is not None:
        if draft_id or agent_actor:
            raise ValidationError("Only a new human draft can have a client draft ID.")
        if type(client_draft_revision) is not int or not 1 <= client_draft_revision <= 2_147_483_647:
            raise ValidationError("client_draft_revision must be a positive integer.")
        try:
            client_id = uuid.UUID(str(client_draft_id)).hex
        except ValueError as exc:
            raise ValidationError("client_draft_id must be a UUID.") from exc
        scope = [resolved_user, email_account, thread_id, client_id]
        client_key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()

    content = {
        "recipients_json": json.dumps(clean_recipients),
        "cc_json": json.dumps(clean_cc),
        "bcc_json": json.dumps(clean_bcc),
        "subject": clean_subject,
        "blocks_json": blocks_json,
        "body_html": rendered_html,
        "cited_entities_json": json.dumps(cited_entities or []),
        "rationale": rationale,
    }
    if not draft_id or clean_attachments is not None:
        content["attachment_files_json"] = json.dumps(clean_attachments or [])

    if not draft_id:
        if agent_actor:
            check_op_policy(
                user=resolved_user,
                email_account=email_account,
                via=via,
                op_kind="draft_reply",
            )
        doc = frappe.get_doc(
            {
                "doctype": "Mail Draft",
                "thread_id": thread_id,
                "email_account": email_account,
                "owner_user": resolved_user,
                "actor_kind": actor_kind,
                "draft_state": "proposed" if agent_actor else "editing",
                "base_thread_rev": base_thread_rev,
                "base_inbound_rev": base_inbound_rev,
                "draft_revision": 1,
                "client_draft_key": client_key,
                "client_draft_revision": client_draft_revision or 0,
                "message_id_header": _new_message_id(),
                **content,
            }
        )
        draft_id = _insert_draft(doc)

    if draft_id:
        doc = _lock_draft(draft_id)
        doc_account = str(doc.email_account)
        transition_draft(doc.draft_state, save_event)
        if agent_actor:
            policy_mode = check_op_policy(
                user=resolved_user,
                email_account=doc_account,
                via=via,
                op_kind="draft_patch",
            )
            must_propose = policy_mode == "propose" or str(doc.owner_user or "") != resolved_user
            if must_propose:
                draft_thread = str(doc.thread_id or thread_id or "")
                if not draft_thread:
                    raise PolicyDeniedError(
                        "Agents cannot directly overwrite a standalone human draft without a thread proposal."
                    )
                from mailclient.mail._core.proposals import create_proposal

                return {
                    "status": "proposed",
                    "proposal": create_proposal(
                        thread_id=draft_thread,
                        op_kind="draft_reply",
                        target_draft=draft_id,
                        args={
                            "recipients": clean_recipients,
                            "cc": clean_cc,
                            "bcc": clean_bcc,
                            "subject": clean_subject,
                            "body_html": rendered_html,
                        },
                        rationale=rationale or "Agent proposed update to existing draft.",
                        user=resolved_user,
                        via=via,
                    ),
                }
        else:
            assert_account_access(doc_account, user=resolved_user)
        if client_key and client_draft_revision:
            previous = int(doc.client_draft_revision or 0)
            if not previous or doc.draft_state != "editing" or doc.client_draft_key != client_key:
                raise StaleRevisionError("This draft has changed. Reopen it before saving.")
            if all((getattr(doc, field) or "") == value for field, value in content.items()):
                if client_draft_revision > previous:
                    frappe.db.set_value(
                        "Mail Draft", draft_id, "client_draft_revision", client_draft_revision, update_modified=False
                    )
                return _serialize_draft(doc)
            if client_draft_revision <= previous:
                raise StaleRevisionError("A newer edit of this draft has already been saved.")
        doc.update(content)
        doc.base_thread_rev = base_thread_rev
        doc.base_inbound_rev = base_inbound_rev
        _apply_transition(doc, save_event)
        doc.client_draft_revision = client_draft_revision or 0

    doc.payload_sha256 = _recompute_payload_hash(doc)
    doc.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id or "",
        event_type="draft_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "draft_id": str(doc.name),
            "draft_state": str(doc.draft_state),
            "draft_revision": int(doc.draft_revision),
            "payload_sha256": str(doc.payload_sha256),
        },
    )

    record_db_write(
        golden_path="GP-03",
        action="UpsertDraft",
        doctype="Mail Draft",
        docname=str(doc.name),
        state_snapshot={
            "draft_state": str(doc.draft_state),
            "draft_revision": int(doc.draft_revision),
            "sealed_by": None,
            "payload_sha256": str(doc.payload_sha256),
        },
    )
    return _serialize_draft(doc)


def patch_draft_block(
    *,
    draft_id: str,
    target_block_id: str,
    new_html: str,
    expected_block_sha256: str | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    doc = _lock_draft(draft_id)
    email_account = str(doc.email_account)
    policy_mode = check_op_policy(
        user=resolved_user,
        email_account=email_account,
        via=via,
        op_kind="draft_patch",
    )
    patch_event: DraftEvent = (
        "agent_propose"
        if policy_mode == "propose"
        else ("agent_patch" if is_agent_user(resolved_user) or via != "human_ui" else "human_patch")
    )
    transition_draft(doc.draft_state, patch_event)
    if policy_mode == "propose":
        draft_thread = str(doc.thread_id or "")
        if not draft_thread:
            raise PolicyDeniedError(
                "Agents cannot patch a standalone draft without a linked conversation thread."
            )
        from mailclient.mail._core.proposals import create_proposal

        proposal = create_proposal(
            thread_id=draft_thread,
            op_kind="draft_patch",
            target_draft=draft_id,
            target_block_id=target_block_id,
            target_block_sha256=expected_block_sha256,
            args={"draft_id": draft_id, "target_block_id": target_block_id, "new_html": new_html},
            rationale="Agent proposed draft block patch.",
            user=resolved_user,
            via=via,
        )
        return {"status": "proposed", "proposal": proposal}

    current_blocks = _parse_blocks(str(doc.blocks_json or "[]"))
    outcome = apply_block_patch(
        current_blocks,
        draft_revision=int(doc.draft_revision or 1),
        target_block_id=target_block_id,
        expected_block_sha256=expected_block_sha256,
        new_html=sanitize_email_html(new_html),
    )
    if outcome.status == "conflict":
        return {
            "status": "conflict",
            "conflict_reason": outcome.conflict_reason,
            "draft": _serialize_draft(doc),
        }

    blocks_json, rendered_html = _serialize_blocks(outcome.blocks)
    doc.blocks_json = blocks_json
    doc.body_html = rendered_html
    _apply_transition(doc, patch_event)
    doc.payload_sha256 = _recompute_payload_hash(doc)
    doc.save(ignore_permissions=True)

    record_event(
        email_account=str(doc.email_account),
        thread_id=str(doc.thread_id or ""),
        event_type="draft_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "draft_id": str(doc.name),
            "target_block_id": target_block_id,
            "draft_revision": int(doc.draft_revision),
            "payload_sha256": str(doc.payload_sha256),
        },
    )
    return {"status": "applied", "draft": _serialize_draft(doc)}


def seal_and_queue_draft(
    *,
    draft_id: str,
    undo_window_seconds: int = 5,
    expected_payload_sha256: str | None = None,
    expected_draft_revision: int | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if via != "human_ui" or is_agent_user(resolved_user):
        raise HumanSealRequiredError("Only an authenticated human user in the UI may seal and send a draft.")
    doc = _lock_draft(draft_id)
    email_account = str(doc.email_account)
    assert_account_access(email_account, user=resolved_user, require_outgoing=True)
    _assert_expected_revision(doc, expected_draft_revision)
    transition_draft(doc.draft_state, "seal")
    thread_doc = (
        frappe.get_doc("Mail Thread State", doc.thread_id)
        if doc.thread_id and frappe.db.exists("Mail Thread State", doc.thread_id)
        else None
    )
    current_inbound_rev, _root, active_holder = _thread_send_context(doc, thread_doc)

    fresh_sha = _recompute_payload_hash(doc)
    if expected_payload_sha256 and expected_payload_sha256 != fresh_sha:
        raise SealMismatchError(
            "Draft payload changed between save and seal; review changes before sending.",
            details={"expected_payload_sha256": expected_payload_sha256, "actual_payload_sha256": fresh_sha},
        )
    doc.payload_sha256 = fresh_sha

    validate_send_seal(
        payload_sha256=fresh_sha,
        sealed_sha256=fresh_sha,
        sealed_by=resolved_user,
        sealer_is_agent=False,
        base_inbound_rev=int(doc.base_inbound_rev or 1),
        current_inbound_rev=current_inbound_rev,
        active_draft_claim_holder=active_holder,
        sender_user=resolved_user,
    )

    now = _now_utc()
    send_after = _format_dt(now + timedelta(seconds=max(0, min(undo_window_seconds, 60))))
    doc.sealed_by = resolved_user
    doc.sealed_at = _format_dt(now)
    doc.sealed_sha256 = fresh_sha
    doc.send_after = send_after
    _apply_transition(doc, "seal")
    doc.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=str(doc.thread_id or ""),
        event_type="draft_sealed",
        actor_user=resolved_user,
        via=via,
        payload={
            "draft_id": str(doc.name),
            "sealed_by": resolved_user,
            "sealed_sha256": fresh_sha,
            "send_after": send_after,
        },
    )

    record_db_write(
        golden_path="GP-03",
        action="SealDraft",
        doctype="Mail Draft",
        docname=str(doc.name),
        state_snapshot={
            "draft_state": "queued_undo",
            "sealed_by": resolved_user,
            "sealed_sha256": fresh_sha,
            "payload_sha256": fresh_sha,
        },
    )
    return _serialize_draft(doc)


def cancel_queued_send(
    *,
    draft_id: str,
    expected_draft_revision: int | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if via != "human_ui" or is_agent_user(resolved_user):
        raise HumanSealRequiredError("Only the sealing human user in the UI may cancel a queued send.")
    doc = _lock_draft(draft_id)
    assert_account_access(str(doc.email_account), user=resolved_user)
    if doc.sealed_by and str(doc.sealed_by) != resolved_user:
        raise HumanSealRequiredError("Only the human user who sealed this draft may cancel its queued send.")
    _assert_expected_revision(doc, expected_draft_revision)
    _apply_transition(doc, "cancel")
    doc.save(ignore_permissions=True)

    record_db_write(
        golden_path="GP-03",
        action="CancelQueuedSend",
        doctype="Mail Draft",
        docname=str(doc.name),
        state_snapshot={"draft_state": "editing", "sealed_by": None, "sent_communication": None},
    )
    return _serialize_draft(doc)


def release_sealed_draft(
    *,
    draft_id: str,
    force_immediate: bool = False,
    expected_draft_revision: int | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if via != "system" and (via != "human_ui" or is_agent_user(resolved_user)):
        raise HumanSealRequiredError("Only the sealing human user or system scheduler may release a sealed draft.")
    outcome, notify_blocked = _release_sealed_draft(
        draft_id=draft_id,
        thread_hint=str(frappe.db.get_value("Mail Draft", draft_id, "thread_id") or ""),
        force_immediate=force_immediate,
        expected_draft_revision=expected_draft_revision,
        resolved_user=resolved_user,
        via=via,
    )
    if notify_blocked:
        notify_blocked()
    return outcome



def _release_sealed_draft(
    *,
    draft_id: str,
    thread_hint: str,
    force_immediate: bool,
    expected_draft_revision: int | None,
    resolved_user: str,
    via: ActorVia,
) -> tuple[dict[str, Any], Callable[[], None] | None]:
    """Locks the conversation, then the draft.

    The scheduler calls this as the first statement of a fresh transaction, so its plain reads after the
    locks (grants, roles) take a snapshot no older than the locks. A block returns its notice unsent, so
    the scheduler can commit the block first.
    """
    thread_doc = lock_thread_state(thread_hint) if thread_hint else None
    doc = _lock_draft(draft_id)
    if str(doc.thread_id or "") != thread_hint:
        raise StaleRevisionError("The draft's conversation was read from an older snapshot; retry the release.")
    email_account = str(doc.email_account or "")
    if via != "system":
        assert_account_access(email_account, user=resolved_user, require_outgoing=True)
    _assert_expected_revision(doc, expected_draft_revision)
    if str(doc.draft_state) == "sent":
        return {
            "status": "already_sent",
            "communication": str(doc.sent_communication or ""),
            "draft": _serialize_draft(doc),
        }, None
    transition_draft(doc.draft_state, "release")

    sealer = str(doc.sealed_by or "")
    if via != "system" and sealer != resolved_user:
        raise HumanSealRequiredError("Only the human user who sealed this draft may release it early.")
    if not force_immediate and doc.send_after and str(doc.send_after) > _format_dt(_now_utc()):
        return {"status": "waiting_undo_window", "draft": _serialize_draft(doc)}, None

    current_inbound_rev, root_comm, active_holder = _thread_send_context(doc, thread_doc)
    fresh_sha = _recompute_payload_hash(doc)
    try:
        if not doc.send_after:
            raise HumanSealRequiredError("A sealed draft needs a send deadline; seal it again.")
        validate_send_seal(
            payload_sha256=fresh_sha,
            sealed_sha256=str(doc.sealed_sha256 or "") or None,
            sealed_by=sealer or None,
            sealer_is_agent=is_agent_user(sealer) if sealer else True,
            base_inbound_rev=int(doc.base_inbound_rev or 1),
            current_inbound_rev=current_inbound_rev,
            active_draft_claim_holder=None,
            sender_user=sealer,
        )
        acct_info = assert_account_access(email_account, user=sealer, require_outgoing=True)
    except (AccountAccessDeniedError, HumanSealRequiredError, SealMismatchError, CollisionBlockedError) as exc:
        if via != "system":
            raise
        _apply_transition(doc, "block")
        doc.save(ignore_permissions=True)
        blocked = {"status": "blocked", "reason": exc.code, "draft": _serialize_draft(doc)}
        return blocked, partial(_record_blocked, doc, sealer=sealer, error=exc)
    if active_holder and active_holder != sealer:
        raise CollisionBlockedError(
            f"{active_holder} is currently drafting a reply in this conversation.",
            details={"claim_holder": active_holder},
        )

    recipients = json.loads(str(doc.recipients_json or "[]"))
    cc = json.loads(str(doc.cc_json or "[]"))
    bcc = json.loads(str(doc.bcc_json or "[]"))
    attachment_files = json.loads(str(doc.attachment_files_json or "[]"))
    signature = str(acct_info.get("signature") or "")
    full_body = str(doc.body_html or "")
    if signature:
        full_body = f"{full_body}<br><div class=\"mailclient-signature\">{sanitize_email_html(signature)}</div>"

    message_id = str(doc.message_id_header or "").strip().strip("<>") or _new_message_id()
    doc.message_id_header = message_id
    comm = frappe.get_doc(
        {
            "doctype": "Communication",
            "communication_type": "Communication",
            "communication_medium": "Email",
            "sent_or_received": "Sent",
            "status": "Linked",
            "email_account": email_account,
            "sender": acct_info["email_id"],
            "recipients": ", ".join(recipients),
            "cc": ", ".join(cc),
            "bcc": ", ".join(bcc),
            "subject": str(doc.subject or ""),
            "content": full_body,
            "in_reply_to": root_comm,
            "message_id": message_id,
            "user": sealer,
            "seen": 1,
            "has_attachment": 1 if attachment_files else 0,
        }
    )
    comm.insert(ignore_permissions=True)
    if attachment_files:
        from frappe.core.doctype.communication.email import add_attachments

        add_attachments(str(comm.name), attachment_files)

    # Enqueue one idempotent Frappe Email Queue entry with RFC 5322 UTF-8 MIME and all recipients.
    existing_queue = frappe.db.get_value(
        "Email Queue",
        {"communication": str(comm.name)},
        "name",
    )
    email_queue_name: str
    if existing_queue:
        email_queue_name = str(existing_queue)
    else:
        mime_msg = EmailMessage()
        mime_msg["From"] = acct_info["email_id"]
        mime_msg["To"] = ", ".join(recipients)
        if cc:
            mime_msg["Cc"] = ", ".join(cc)
        mime_msg["Date"] = format_datetime(_now_utc())
        mime_msg["Subject"] = str(doc.subject or "")
        mime_msg["Message-ID"] = f"<{message_id}>"
        if root_comm:
            parent_msg_id = str(frappe.db.get_value("Communication", root_comm, "message_id") or "").strip()
            if parent_msg_id:
                formatted_parent = (
                    parent_msg_id
                    if parent_msg_id.startswith("<") and parent_msg_id.endswith(">")
                    else f"<{parent_msg_id}>"
                )
                mime_msg["In-Reply-To"] = formatted_parent
                mime_msg["References"] = formatted_parent
        mime_msg.set_content(full_body, subtype="html", charset="utf-8")
        if attachment_files:
            # Frappe's Email Queue attaches fid files at send time and needs a multipart root.
            mime_msg.make_mixed()
        all_envelope_recipients = list(dict.fromkeys([*recipients, *cc, *bcc]))

        eq = frappe.get_doc(
            {
                "doctype": "Email Queue",
                "sender": acct_info["email_id"],
                "email_account": email_account,
                "message_id": message_id,
                "communication": str(comm.name),
                "reference_doctype": "Communication",
                "reference_name": str(comm.name),
                "add_unsubscribe_link": 0,
                "status": "Not Sent",
                "message": mime_msg.as_string(),
                "attachments": json.dumps([{"fid": f} for f in attachment_files]),
                "recipients": [{"recipient": r, "status": "Not Sent"} for r in all_envelope_recipients],
            }
        )
        eq.insert(ignore_permissions=True)
        email_queue_name = str(eq.name)

    _apply_transition(doc, "release")
    doc.sent_communication = str(comm.name)
    doc.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=str(doc.thread_id or ""),
        event_type="draft_sent",
        actor_user=sealer,
        via=via,
        payload={
            "draft_id": str(doc.name),
            "communication": str(comm.name),
            "email_queue": email_queue_name,
            "sealed_by": sealer,
            "sealed_sha256": str(doc.sealed_sha256),
        },
    )

    record_db_write(
        golden_path="GP-03",
        action="ReleaseSealedDraft",
        doctype="Communication",
        docname=str(comm.name),
        state_snapshot={
            "draft_id": str(doc.name),
            "draft_state": "sent",
            "sealed_by": sealer,
            "sealed_sha256": str(doc.sealed_sha256),
            "payload_sha256": fresh_sha,
            "sent_communication": str(comm.name),
            "email_queue": email_queue_name,
        },
    )

    return {
        "status": "sent",
        "communication": str(comm.name),
        "email_queue": email_queue_name,
        "draft": _serialize_draft(doc),
    }, None


def process_due_sealed_drafts() -> int:
    """Release queued_undo drafts whose Undo Send window has elapsed, isolating each draft transaction.

    A queued row without a deadline is listed too, so release blocks it to stale instead of stranding it.
    """
    now_str = _format_dt(_now_utc())
    due_drafts = frappe.get_all(
        "Mail Draft",
        filters={"draft_state": "queued_undo"},
        or_filters=[["send_after", "<=", now_str], ["send_after", "is", "not set"]],
        fields=["name", "thread_id"],
        ignore_permissions=True,
    )
    # Ends the scan snapshot and keeps the job's earlier timer work out of a per-draft rollback.
    frappe.db.commit()
    released = 0
    for row in due_drafts:
        try:
            outcome, notify_blocked = _release_sealed_draft(
                draft_id=str(row["name"]),
                thread_hint=str(row["thread_id"] or ""),
                force_immediate=False,
                expected_draft_revision=None,
                resolved_user="Administrator",
                via="system",
            )
            frappe.db.commit()
            if notify_blocked:
                notify_blocked()
                frappe.db.commit()
            if outcome.get("status") == "sent":
                released += 1
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="Mailclient sealed draft release failed")
            frappe.db.commit()
    return released
