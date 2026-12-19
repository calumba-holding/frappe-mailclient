"""Collaborative native Frappe ToDo assignment and WebMCP-to-MCP Mail Handoff lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import frappe

from mailclient.mail._core.accounts import (
    assert_account_access,
    check_op_policy,
    get_active_account_names,
    get_allowed_account_names,
)
from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    HandoffLeaseError,
    NotFoundError,
    ValidationError,
)
from mailclient.mail._core.events import record_event
from mailclient.mail._core.sanitize import sanitize_email_html
from mailclient.mail._core.triage_policy import ActorVia
from mailclient.mail._core.write_trace import record_db_write

TodoPriority = Literal["High", "Medium", "Low"]
TodoStatus = Literal["Open", "Closed", "Cancelled"]


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _format_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def create_thread_todo(
    *,
    thread_id: str,
    allocated_to: str,
    description: str,
    priority: TodoPriority = "Medium",
    due_date: str | None = None,
    allowed_actions: list[str] | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    thread_doc = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(thread_doc.email_account)
    policy_mode = check_op_policy(
        user=resolved_user,
        email_account=email_account,
        via=via,
        op_kind="assign_todo",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        proposal = create_proposal(
            thread_id=thread_id,
            op_kind="assign_todo",
            args={
                "allocated_to": allocated_to,
                "description": description,
                "priority": priority,
                "due_date": due_date,
            },
            rationale=f"Agent proposed assigning ToDo to {allocated_to}.",
            user=resolved_user,
            via=via,
        )
        return {"status": "proposed", "proposal": proposal}

    if not frappe.db.exists("User", allocated_to):
        raise ValidationError(f"Assignee user '{allocated_to}' does not exist.")

    # Pre-check assignee account grant so ToDo assignment can never widen access via DocShare.
    try:
        assert_account_access(email_account, user=allocated_to)
    except AccountAccessDeniedError as exc:
        raise AccountAccessDeniedError(
            f"Cannot assign ToDo to '{allocated_to}': user does not have access to '{email_account}'.",
            details={"assignee": allocated_to, "email_account": email_account},
        ) from exc

    clean_desc = sanitize_email_html(description).strip()
    if not clean_desc:
        raise ValidationError("ToDo description must be non-empty.")

    todo = frappe.get_doc(
        {
            "doctype": "ToDo",
            "status": "Open",
            "priority": priority,
            "date": due_date,
            "description": clean_desc,
            "reference_type": "Communication",
            "reference_name": str(thread_doc.root_communication),
            "allocated_to": allocated_to,
            "assigned_by": resolved_user,
        }
    )
    todo.insert(ignore_permissions=True)

    handoff = frappe.get_doc(
        {
            "doctype": "Mail Handoff",
            "todo_name": str(todo.name),
            "thread_id": thread_id,
            "email_account": email_account,
            "initiating_user": resolved_user,
            "assigned_user": allocated_to,
            "allowed_actions_json": json.dumps(allowed_actions or ["propose_draft", "link_doctype", "comment"]),
            "lease_generation": 0,
            "status": "open",
        }
    )
    handoff.insert(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="todo_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "action": "created",
            "todo_name": str(todo.name),
            "allocated_to": allocated_to,
            "priority": priority,
            "status": "Open",
        },
    )

    record_db_write(
        golden_path="GP-06",
        action="CreateToDo",
        doctype="ToDo",
        docname=str(todo.name),
        state_snapshot={
            "status": "Open",
            "allocated_to": allocated_to,
            "assigned_by": resolved_user,
            "email_account": email_account,
            "handoff_status": "open",
            "lease_generation": 0,
        },
    )

    return {
        "name": str(todo.name),
        "thread_id": thread_id,
        "email_account": email_account,
        "status": str(todo.status),
        "priority": str(todo.priority),
        "date": str(todo.date) if todo.date else None,
        "description": str(todo.description),
        "allocated_to": str(todo.allocated_to),
        "assigned_by": str(todo.assigned_by),
        "handoff_status": "open",
        "lease_generation": 0,
        "desk_route": f"/app/todo/{todo.name}",
    }


def list_todos(
    *,
    user: str | None = None,
    scope: Literal["assigned_to_me", "team", "thread"] = "assigned_to_me",
    thread_id: str | None = None,
    include_closed: bool = False,
) -> list[dict[str, Any]]:
    resolved_user = user or frappe.session.user
    allowed = get_allowed_account_names(resolved_user) if thread_id else get_active_account_names(resolved_user)
    if not allowed:
        return []

    filters: dict[str, Any] = {"email_account": ["in", allowed]}
    if scope == "assigned_to_me":
        filters["assigned_user"] = resolved_user
    if thread_id:
        filters["thread_id"] = thread_id

    handoffs = frappe.get_all(
        "Mail Handoff",
        filters=filters,
        fields=[
            "todo_name",
            "thread_id",
            "email_account",
            "initiating_user",
            "assigned_user",
            "lease_generation",
            "lease_holder",
            "lease_expires_at",
            "status",
        ],
        order_by="modified desc",
        limit_page_length=200,
        ignore_permissions=True,
    )
    todo_names = [str(h["todo_name"]) for h in handoffs]
    if not todo_names:
        return []

    todo_filters: dict[str, Any] = {"name": ["in", todo_names]}
    if not include_closed:
        todo_filters["status"] = "Open"
    todos = frappe.get_all(
        "ToDo",
        filters=todo_filters,
        fields=["name", "status", "priority", "date", "description", "allocated_to", "assigned_by"],
        ignore_permissions=True,
    )
    todos_map = {str(t["name"]): dict(t) for t in todos}

    result: list[dict[str, Any]] = []
    for h in handoffs:
        tname = str(h["todo_name"])
        trow = todos_map.get(tname)
        if not trow:
            continue
        result.append(
            {
                "name": tname,
                "thread_id": str(h["thread_id"]),
                "email_account": str(h["email_account"]),
                "status": str(trow["status"]),
                "priority": str(trow["priority"]),
                "date": str(trow["date"]) if trow.get("date") else None,
                "description": str(trow["description"]),
                "allocated_to": str(trow["allocated_to"]),
                "assigned_by": str(trow["assigned_by"]),
                "handoff_status": str(h["status"]),
                "lease_generation": int(h["lease_generation"] or 0),
                "lease_holder": str(h["lease_holder"]) if h.get("lease_holder") else None,
                "desk_route": f"/app/todo/{tname}",
            }
        )
    return result


def update_todo_status(
    *,
    todo_name: str,
    status: TodoStatus | None = None,
    allocated_to: str | None = None,
    priority: TodoPriority | None = None,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Handoff", todo_name):
        raise NotFoundError(f"Mail ToDo '{todo_name}' not found.")
    handoff = frappe.get_doc("Mail Handoff", todo_name)
    email_account = str(handoff.email_account)
    policy_mode = check_op_policy(
        user=resolved_user,
        email_account=email_account,
        via=via,
        op_kind="assign_todo",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=str(handoff.thread_id),
                op_kind="assign_todo",
                args={
                    "todo_name": todo_name,
                    "status": status,
                    "allocated_to": allocated_to,
                    "priority": priority,
                },
                rationale=f"Agent proposed updating ToDo {todo_name}.",
                user=resolved_user,
                via=via,
            ),
        }

    if allocated_to:
        assert_account_access(email_account, user=allocated_to)

    todo = frappe.get_doc("ToDo", todo_name)
    if status is not None:
        todo.status = status
    if allocated_to is not None:
        todo.allocated_to = allocated_to
        handoff.assigned_user = allocated_to
    if priority is not None:
        todo.priority = priority
    todo.save(ignore_permissions=True)

    if status == "Closed":
        handoff.status = "completed"
    elif status == "Open" and handoff.status == "completed":
        handoff.status = "open"
    handoff.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=str(handoff.thread_id),
        event_type="todo_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "todo_name": todo_name,
            "status": str(todo.status),
            "allocated_to": str(todo.allocated_to),
            "handoff_status": str(handoff.status),
        },
    )

    record_db_write(
        golden_path="GP-06",
        action="UpdateToDo",
        doctype="ToDo",
        docname=todo_name,
        state_snapshot={
            "status": str(todo.status),
            "allocated_to": str(todo.allocated_to),
            "handoff_status": str(handoff.status),
            "lease_generation": int(handoff.lease_generation or 0),
        },
    )

    return {
        "name": todo_name,
        "thread_id": str(handoff.thread_id),
        "status": str(todo.status),
        "priority": str(todo.priority),
        "allocated_to": str(todo.allocated_to),
        "handoff_status": str(handoff.status),
        "lease_generation": int(handoff.lease_generation or 0),
    }


def claim_handoff(
    *,
    todo_name: str,
    ttl_seconds: int = 300,
    user: str | None = None,
    via: ActorVia = "mcp",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Handoff", todo_name):
        raise NotFoundError(f"Mail Handoff '{todo_name}' not found.")
    handoff = frappe.get_doc("Mail Handoff", todo_name)
    email_account = str(handoff.email_account)
    assert_account_access(email_account, user=resolved_user)
    assert_account_access(email_account, user=str(handoff.initiating_user))

    if str(handoff.assigned_user) != resolved_user:
        raise HandoffLeaseError(
            f"Handoff '{todo_name}' is assigned to '{handoff.assigned_user}', not '{resolved_user}'."
        )
    if str(handoff.status) == "completed":
        raise HandoffLeaseError(f"Handoff '{todo_name}' is already completed.")

    now = _now_utc()
    new_gen = int(handoff.lease_generation or 0) + 1
    expires = _format_dt(now + timedelta(seconds=max(30, min(ttl_seconds, 1800))))
    handoff.lease_generation = new_gen
    handoff.lease_holder = resolved_user
    handoff.lease_expires_at = expires
    handoff.status = "claimed"
    handoff.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=str(handoff.thread_id),
        event_type="handoff_updated",
        actor_user=resolved_user,
        via=via,
        payload={"todo_name": todo_name, "status": "claimed", "lease_generation": new_gen},
    )

    record_db_write(
        golden_path="GP-06",
        action="ClaimHandoff",
        doctype="Mail Handoff",
        docname=todo_name,
        state_snapshot={"status": "claimed", "lease_generation": new_gen, "lease_holder": resolved_user},
    )

    return {
        "todo_name": todo_name,
        "thread_id": str(handoff.thread_id),
        "status": "claimed",
        "lease_generation": new_gen,
        "lease_expires_at": expires,
    }


def hand_back_handoff(
    *,
    todo_name: str,
    lease_generation: int,
    hand_back_to: str | None = None,
    summary_note: str = "",
    user: str | None = None,
    via: ActorVia = "mcp",
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Handoff", todo_name):
        raise NotFoundError(f"Mail Handoff '{todo_name}' not found.")
    handoff = frappe.get_doc("Mail Handoff", todo_name)
    email_account = str(handoff.email_account)
    assert_account_access(email_account, user=resolved_user)

    if (
        str(handoff.status) != "claimed"
        or int(handoff.lease_generation or 0) != lease_generation
        or str(handoff.lease_holder or "") != resolved_user
    ):
        raise HandoffLeaseError(
            "Stale, unowned, or non-claimed handoff lease cannot complete hand-back.",
            details={
                "status": str(handoff.status),
                "expected_generation": lease_generation,
                "actual_generation": int(handoff.lease_generation or 0),
            },
        )
    if handoff.lease_expires_at and str(handoff.lease_expires_at) < _format_dt(_now_utc()):
        handoff.status = "expired"
        handoff.lease_holder = None
        handoff.save(ignore_permissions=True)
        raise HandoffLeaseError("Handoff lease expired; re-claim before completing.")

    target_user = hand_back_to or str(handoff.initiating_user)
    assert_account_access(email_account, user=target_user)

    todo = frappe.get_doc("ToDo", todo_name)
    todo.allocated_to = target_user
    if summary_note:
        todo.description = f"{todo.description}<br><p>{sanitize_email_html(summary_note)}</p>"
    todo.save(ignore_permissions=True)

    handoff.assigned_user = target_user
    handoff.status = "handed_back"
    handoff.lease_holder = None
    handoff.lease_expires_at = None
    handoff.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=str(handoff.thread_id),
        event_type="handoff_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "todo_name": todo_name,
            "status": "handed_back",
            "assigned_user": target_user,
            "lease_generation": lease_generation,
        },
    )

    record_db_write(
        golden_path="GP-06",
        action="HandBackHandoff",
        doctype="Mail Handoff",
        docname=todo_name,
        state_snapshot={"status": "handed_back", "assigned_user": target_user, "lease_generation": lease_generation},
    )

    return {
        "todo_name": todo_name,
        "thread_id": str(handoff.thread_id),
        "assigned_user": target_user,
        "status": "handed_back",
        "lease_generation": lease_generation,
    }


def sync_handoff_from_todo(todo_name: str, doc: Any) -> None:
    handoff = frappe.get_doc("Mail Handoff", todo_name)
    status = str(getattr(doc, "status", "Open") or "Open")
    if status == "Closed" and handoff.status != "completed":
        handoff.status = "completed"
        handoff.save(ignore_permissions=True)
    record_event(
        email_account=str(handoff.email_account),
        thread_id=str(handoff.thread_id),
        event_type="todo_updated",
        actor_user=str(frappe.session.user or "Administrator"),
        via="system",
        payload={
            "todo_name": todo_name,
            "status": status,
            "allocated_to": str(getattr(doc, "allocated_to", "") or ""),
            "handoff_status": str(handoff.status),
        },
    )
