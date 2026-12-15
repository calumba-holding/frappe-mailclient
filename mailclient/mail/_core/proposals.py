"""Agent Proposal Lane (g p): reviewable diffs for triage, drafts, links, and ToDos."""

from __future__ import annotations

import json
from typing import Any, Literal

import frappe

from mailclient.mail._core.accounts import (
    assert_account_access,
    get_active_account_names,
    get_allowed_account_names,
    is_agent_user,
)
from mailclient.mail._core.errors import NotFoundError, PolicyDeniedError, StaleRevisionError, ValidationError
from mailclient.mail._core.events import record_event
from mailclient.mail._core.triage_policy import ActorVia
from mailclient.mail._core.write_trace import record_db_write

ProposalOpKind = Literal[
    "archive",
    "snooze",
    "trash",
    "link_doctype",
    "assign_todo",
    "comment",
    "draft_patch",
    "draft_reply",
    "workflow_action",
]


def _serialize_proposal(doc: Any) -> dict[str, Any]:
    return {
        "name": str(doc.name),
        "thread_id": str(doc.thread_id),
        "email_account": str(doc.email_account),
        "proposer_user": str(doc.proposer_user),
        "via": str(doc.via),
        "op_kind": str(doc.op_kind),
        "status": str(doc.status),
        "base_thread_rev": int(doc.base_thread_rev or 1),
        "target_draft": str(doc.target_draft) if doc.target_draft else None,
        "target_block_id": str(doc.target_block_id) if doc.target_block_id else None,
        "target_block_sha256": str(doc.target_block_sha256) if doc.target_block_sha256 else None,
        "args": json.loads(str(doc.args_json or "{}")),
        "rationale": str(doc.rationale or ""),
        "decided_by": str(doc.decided_by) if doc.decided_by else None,
        "decision_note": str(doc.decision_note or ""),
        "creation": str(doc.creation or ""),
    }


def create_proposal(
    *,
    thread_id: str,
    op_kind: ProposalOpKind,
    args: dict[str, Any],
    rationale: str = "",
    target_draft: str | None = None,
    target_block_id: str | None = None,
    target_block_sha256: str | None = None,
    user: str | None = None,
    via: ActorVia = "mcp",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    thread_doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(thread_doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    doc = frappe.get_doc(
        {
            "doctype": "Mail Proposal",
            "thread_id": thread_id,
            "email_account": email_account,
            "proposer_user": resolved_user,
            "via": via if via in ("human_ui", "mcp", "webmcp") else "mcp",
            "op_kind": op_kind,
            "status": "proposed",
            "base_thread_rev": int(thread_doc.thread_rev or 1),
            "target_draft": target_draft,
            "target_block_id": target_block_id,
            "target_block_sha256": target_block_sha256,
            "args_json": json.dumps(args, sort_keys=True),
            "rationale": rationale,
        }
    )
    doc.insert(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="proposal_created",
        actor_user=resolved_user,
        via=via,
        payload={
            "proposal_id": str(doc.name),
            "op_kind": op_kind,
            "base_thread_rev": int(doc.base_thread_rev),
        },
    )

    record_db_write(
        golden_path="GP-07",
        action="CreateProposal",
        doctype="Mail Proposal",
        docname=str(doc.name),
        state_snapshot={
            "status": "proposed",
            "op_kind": op_kind,
            "base_thread_rev": int(doc.base_thread_rev),
        },
    )
    return _serialize_proposal(doc)


def list_proposals(
    *,
    user: str | None = None,
    status: Literal["proposed", "applied", "rejected", "superseded", "all"] = "proposed",
    thread_id: str | None = None,
) -> list[dict[str, Any]]:
    resolved_user = user or frappe.session.user
    allowed = get_allowed_account_names(resolved_user) if thread_id else get_active_account_names(resolved_user)
    if not allowed:
        return []
    filters: dict[str, Any] = {"email_account": ["in", allowed]}
    if status != "all":
        filters["status"] = status
    if thread_id:
        filters["thread_id"] = thread_id

    rows = frappe.get_all(
        "Mail Proposal",
        filters=filters,
        fields=[
            "name",
            "thread_id",
            "email_account",
            "proposer_user",
            "via",
            "op_kind",
            "status",
            "base_thread_rev",
            "target_draft",
            "target_block_id",
            "target_block_sha256",
            "args_json",
            "rationale",
            "decided_by",
            "decision_note",
            "creation",
        ],
        order_by="creation desc",
        limit_page_length=200,
        ignore_permissions=True,
    )
    result: list[dict[str, Any]] = []
    for r in rows:
        result.append(
            {
                "name": str(r["name"]),
                "thread_id": str(r["thread_id"]),
                "email_account": str(r["email_account"]),
                "proposer_user": str(r["proposer_user"]),
                "via": str(r["via"]),
                "op_kind": str(r["op_kind"]),
                "status": str(r["status"]),
                "base_thread_rev": int(r["base_thread_rev"] or 1),
                "target_draft": str(r["target_draft"]) if r.get("target_draft") else None,
                "target_block_id": str(r["target_block_id"]) if r.get("target_block_id") else None,
                "target_block_sha256": (
                    str(r["target_block_sha256"]) if r.get("target_block_sha256") else None
                ),
                "args": json.loads(str(r.get("args_json") or "{}")),
                "rationale": str(r.get("rationale") or ""),
                "decided_by": str(r["decided_by"]) if r.get("decided_by") else None,
                "decision_note": str(r.get("decision_note") or ""),
                "creation": str(r.get("creation") or ""),
            }
        )
    return result


def _target_draft(doc: Any) -> str | None:
    """The draft an accepted proposal writes; a draft patch falls back to its args' draft_id."""
    if doc.target_draft:
        return str(doc.target_draft)
    if str(doc.op_kind) == "draft_patch":
        return str(json.loads(str(doc.args_json or "{}")).get("draft_id") or "") or None
    return None


def decide_proposal(
    *,
    proposal_id: str,
    decision: Literal["accept", "reject"],
    note: str = "",
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if via != "human_ui" or is_agent_user(resolved_user):
        raise PolicyDeniedError("Only an authenticated human user in the UI may accept or reject proposals.")
    if not frappe.db.exists("Mail Proposal", proposal_id):
        raise NotFoundError(f"Proposal '{proposal_id}' not found.")
    from mailclient.mail._core.compose import _lock_draft, lock_thread_state

    unlocked = frappe.get_doc("Mail Proposal", proposal_id)
    thread_id = str(unlocked.thread_id)
    # Inbound invalidation's lock order: conversation, then drafts, then proposals.
    thread_doc = lock_thread_state(thread_id)
    if thread_doc is None:
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    target_draft = _target_draft(unlocked) if decision == "accept" else None
    if target_draft:
        _lock_draft(target_draft)
    doc = frappe.get_doc("Mail Proposal", proposal_id, for_update=True)
    if str(doc.thread_id) != thread_id or (decision == "accept" and _target_draft(doc) != target_draft):
        raise StaleRevisionError(
            "Proposal changed while it was being decided; retry.", details={"proposal_id": proposal_id}
        )
    email_account = str(doc.email_account)
    assert_account_access(email_account, user=resolved_user)

    if str(doc.status) != "proposed":
        raise ValidationError(f"Proposal '{proposal_id}' is already '{doc.status}'.")

    if decision == "accept" and int(thread_doc.thread_rev or 1) > int(doc.base_thread_rev or 1):
        doc.status = "superseded"
        doc.decided_by = resolved_user
        doc.decision_note = "Automatically superseded because conversation changed."
        doc.save(ignore_permissions=True)
        raise StaleRevisionError(
            "Proposal became stale because conversation changed after it was proposed.",
            details={
                "proposal_id": proposal_id,
                "base_thread_rev": int(doc.base_thread_rev),
                "current_thread_rev": int(thread_doc.thread_rev),
            },
        )

    applied_result: dict[str, Any] | None = None
    if decision == "accept":
        args = json.loads(str(doc.args_json or "{}"))
        op_kind = str(doc.op_kind)
        if op_kind in ("archive", "snooze", "trash"):
            if op_kind == "archive" and args.get("undo_target_op_id"):
                from mailclient.mail._core.triage import undo_triage

                applied_result = undo_triage(
                    thread_id=thread_id,
                    target_op_id=str(args["undo_target_op_id"]),
                    user=resolved_user,
                    via="human_ui",
                )
            else:
                from mailclient.mail._core.triage import apply_triage
                from mailclient.mail._core.triage_policy import TriageActionKind

                allowed_by_kind: dict[str, dict[str, TriageActionKind]] = {
                    "archive": {
                        "archive": "archive",
                        "move_to_inbox": "move_to_inbox",
                        "set_split": "set_split",
                    },
                    "snooze": {
                        "snooze": "snooze",
                        "set_reply_reminder": "set_reply_reminder",
                        "clear_reply_reminder": "clear_reply_reminder",
                    },
                    "trash": {
                        "trash": "trash",
                    },
                }
                kind_map = allowed_by_kind[op_kind]
                raw_action = str(args.get("action") or op_kind)
                if raw_action not in kind_map:
                    raise ValidationError(
                        f"Proposal action '{raw_action}' is not allowed for proposal kind '{op_kind}'."
                    )
                action_name = kind_map[raw_action]
                applied_result = apply_triage(
                    thread_id=thread_id,
                    action=action_name,
                    snooze_until=args.get("snooze_until"),
                    reply_reminder_at=args.get("reply_reminder_at"),
                    split_category=args.get("split_category"),
                    user=resolved_user,
                    via="human_ui",
                )
        elif op_kind == "link_doctype":
            if args.get("unlink"):
                from mailclient.mail._core.links import unlink_doctype_from_thread

                applied_result = unlink_doctype_from_thread(
                    thread_id=thread_id,
                    link_doctype=str(args["link_doctype"]),
                    link_name=str(args["link_name"]),
                    user=resolved_user,
                    via="human_ui",
                )
            else:
                from mailclient.mail._core.links import link_doctype_to_thread

                applied_result = link_doctype_to_thread(
                    thread_id=thread_id,
                    link_doctype=str(args["link_doctype"]),
                    link_name=str(args["link_name"]),
                    user=resolved_user,
                    via="human_ui",
                )
        elif op_kind == "assign_todo":
            if args.get("todo_name"):
                from mailclient.mail._core.todos import update_todo_status

                applied_result = update_todo_status(
                    todo_name=str(args["todo_name"]),
                    status=args.get("status"),
                    allocated_to=args.get("allocated_to"),
                    priority=args.get("priority"),
                    user=resolved_user,
                    via="human_ui",
                )
            else:
                from mailclient.mail._core.todos import create_thread_todo

                applied_result = create_thread_todo(
                    thread_id=thread_id,
                    allocated_to=str(args["allocated_to"]),
                    description=str(args["description"]),
                    priority=args.get("priority", "Medium"),
                    due_date=args.get("due_date"),
                    user=resolved_user,
                    via="human_ui",
                )
        elif op_kind == "comment":
            from mailclient.mail._core.comments import add_internal_comment

            applied_result = add_internal_comment(
                thread_id=thread_id,
                content=str(args.get("comment_content") or ""),
                mentions=list(args.get("mentions") or []),
                user=resolved_user,
                via="human_ui",
            )
        elif op_kind == "draft_patch":
            from mailclient.mail._core.compose import patch_draft_block

            if not target_draft:
                raise ValidationError("A draft patch proposal must name its draft.")
            applied_result = patch_draft_block(
                draft_id=str(target_draft),
                target_block_id=str(doc.target_block_id or args["target_block_id"]),
                expected_block_sha256=(
                    str(doc.target_block_sha256) if doc.target_block_sha256 else args.get("expected_block_sha256")
                ),
                new_html=str(args["new_html"]),
                user=resolved_user,
                via="human_ui",
            )
            if applied_result.get("status") == "conflict":
                raise StaleRevisionError(
                    str(applied_result.get("conflict_reason") or "Block changed since proposal."),
                    details={"proposal_id": proposal_id},
                )
        elif op_kind == "draft_reply":
            from mailclient.mail._core.compose import create_or_update_draft

            applied_result = create_or_update_draft(
                email_account=email_account,
                thread_id=thread_id,
                draft_id=target_draft,
                recipients=list(args.get("recipients") or []),
                cc=list(args.get("cc") or []),
                bcc=list(args.get("bcc") or []),
                subject=str(args.get("subject") or thread_doc.subject or ""),
                body_html=str(args.get("body_html") or ""),
                rationale=str(doc.rationale or ""),
                user=resolved_user,
                via="human_ui",
            )
        elif op_kind == "workflow_action":
            from mailclient.mail._core.links import execute_doctype_verb

            applied_result = execute_doctype_verb(
                thread_id=thread_id,
                doctype=str(args["doctype"]),
                docname=str(args["docname"]),
                verb=str(args["verb"]),
                expected_modified=args.get("expected_modified"),
                params=dict(args.get("params") or {}),
                user=resolved_user,
                via="human_ui",
            )
        doc.status = "applied"
    else:
        doc.status = "rejected"

    doc.decided_by = resolved_user
    doc.decision_note = note
    doc.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="proposal_decided",
        actor_user=resolved_user,
        via="human_ui",
        payload={"proposal_id": proposal_id, "status": str(doc.status)},
    )

    record_db_write(
        golden_path="GP-07",
        action="DecideProposal",
        doctype="Mail Proposal",
        docname=proposal_id,
        state_snapshot={"status": str(doc.status), "decided_by": resolved_user},
    )

    return {"proposal": _serialize_proposal(doc), "applied_result": applied_result}
