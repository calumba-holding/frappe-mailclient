"""Native Communication Link DocType linking and keyboard-executable Frappe DocType verbs."""

from __future__ import annotations

from typing import Any

import frappe

from mailclient.mail._core.accounts import check_op_policy
from mailclient.mail._core.errors import (
    DocTypePermissionError,
    NotFoundError,
    StaleRevisionError,
    ValidationError,
)
from mailclient.mail._core.events import record_event
from mailclient.mail._core.triage_policy import ActorVia
from mailclient.mail._core.write_trace import record_db_write

LINKABLE_DEFAULT_DOCTYPES = (
    "ToDo",
    "Note",
    "User",
    "Contact",
    "Lead",
    "Customer",
    "Supplier",
    "Issue",
    "Project",
    "Sales Order",
    "Sales Invoice",
    "CRM Deal",
    "CRM Lead",
)


def link_doctype_to_thread(
    *,
    thread_id: str,
    link_doctype: str,
    link_name: str,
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
        op_kind="link_doctype",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=thread_id,
                op_kind="link_doctype",
                args={"link_doctype": link_doctype, "link_name": link_name},
                rationale=f"Agent proposed linking {link_doctype} {link_name}.",
                user=resolved_user,
                via=via,
            ),
        }

    if not frappe.db.exists("DocType", link_doctype):
        raise ValidationError(f"DocType '{link_doctype}' does not exist.")
    if not frappe.db.exists(link_doctype, link_name):
        raise NotFoundError(f"{link_doctype} '{link_name}' does not exist.")
    if not frappe.has_permission(link_doctype, "write", doc=link_name, user=resolved_user):
        raise DocTypePermissionError(
            f"User '{resolved_user}' lacks write permission on {link_doctype} '{link_name}'.",
            details={"doctype": link_doctype, "name": link_name, "user": resolved_user},
        )

    comm = frappe.get_doc("Communication", str(thread_doc.root_communication))
    already_linked = any(
        str(row.link_doctype) == link_doctype and str(row.link_name) == link_name
        for row in (comm.timeline_links or [])
    )
    if not already_linked:
        comm.append(
            "timeline_links",
            {
                "link_doctype": link_doctype,
                "link_name": link_name,
                "communication_date": comm.communication_date,
            },
        )
        if not comm.reference_doctype:
            comm.reference_doctype = link_doctype
            comm.reference_name = link_name
        comm.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="link_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "action": "linked",
            "link_doctype": link_doctype,
            "link_name": link_name,
            "communication": str(comm.name),
        },
    )

    record_db_write(
        golden_path="GP-05",
        action="LinkDocType",
        doctype="Communication",
        docname=str(comm.name),
        state_snapshot={
            "thread_id": thread_id,
            "link_doctype": link_doctype,
            "link_name": link_name,
            "linked": True,
        },
    )

    desk_slug = link_doctype.lower().replace(" ", "-")
    return {
        "thread_id": thread_id,
        "communication": str(comm.name),
        "link_doctype": link_doctype,
        "link_name": link_name,
        "already_linked": already_linked,
        "desk_route": f"/app/{desk_slug}/{link_name}",
    }


def unlink_doctype_from_thread(
    *,
    thread_id: str,
    link_doctype: str,
    link_name: str,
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
        op_kind="link_doctype",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=thread_id,
                op_kind="link_doctype",
                args={"link_doctype": link_doctype, "link_name": link_name, "unlink": True},
                rationale=f"Agent proposed unlinking {link_doctype} {link_name}.",
                user=resolved_user,
                via=via,
            ),
        }

    if not frappe.has_permission(link_doctype, "write", doc=link_name, user=resolved_user):
        raise DocTypePermissionError(
            f"User '{resolved_user}' lacks write permission on {link_doctype} '{link_name}'."
        )

    comm = frappe.get_doc("Communication", str(thread_doc.root_communication))
    kept = [
        row
        for row in (comm.timeline_links or [])
        if not (str(row.link_doctype) == link_doctype and str(row.link_name) == link_name)
    ]
    removed = len(kept) < len(comm.timeline_links or [])
    if removed:
        comm.set("timeline_links", kept)
        if comm.reference_doctype == link_doctype and comm.reference_name == link_name:
            comm.reference_doctype = None
            comm.reference_name = None
        comm.save(ignore_permissions=True)

    record_event(
        email_account=email_account,
        thread_id=thread_id,
        event_type="link_updated",
        actor_user=resolved_user,
        via=via,
        payload={
            "action": "unlinked",
            "link_doctype": link_doctype,
            "link_name": link_name,
            "communication": str(comm.name),
        },
    )

    record_db_write(
        golden_path="GP-05",
        action="UnlinkDocType",
        doctype="Communication",
        docname=str(comm.name),
        state_snapshot={
            "thread_id": thread_id,
            "link_doctype": link_doctype,
            "link_name": link_name,
            "linked": False,
        },
    )
    return {"thread_id": thread_id, "removed": removed}


def search_linkable_records(
    *,
    query: str,
    doctype: str | None = None,
    user: str | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    resolved_user = user or frappe.session.user
    needle = query.strip()
    target_doctypes = [doctype] if doctype else list(LINKABLE_DEFAULT_DOCTYPES)
    results: list[dict[str, Any]] = []

    for dt in target_doctypes:
        if not frappe.db.exists("DocType", dt):
            continue
        if not frappe.has_permission(dt, "read", user=resolved_user):
            continue
        meta = frappe.get_meta(dt)
        title_field = meta.title_field or "name"
        fields = ["name", "modified"]
        if title_field != "name" and meta.has_field(title_field):
            fields.append(title_field)
        rows = frappe.get_list(
            dt,
            fields=fields,
            or_filters=(
                [[dt, "name", "like", f"%{needle}%"], [dt, title_field, "like", f"%{needle}%"]]
                if needle
                else None
            ),
            limit_page_length=min(limit, 20),
            user=resolved_user,
        )
        desk_slug = dt.lower().replace(" ", "-")
        for row in rows:
            results.append(
                {
                    "doctype": dt,
                    "name": str(row["name"]),
                    "title": str(row.get(title_field) or row["name"]),
                    "modified": str(row.get("modified") or ""),
                    "desk_route": f"/app/{desk_slug}/{row['name']}",
                }
            )
            if len(results) >= limit:
                return results
    return results


def list_doctype_verbs(
    *,
    doctype: str,
    docname: str,
    user: str | None = None,
) -> list[dict[str, Any]]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists(doctype, docname):
        raise NotFoundError(f"{doctype} '{docname}' does not exist.")
    if not frappe.has_permission(doctype, "read", doc=docname, user=resolved_user):
        raise DocTypePermissionError(f"User '{resolved_user}' cannot read {doctype} '{docname}'.")

    doc = frappe.get_doc(doctype, docname)
    meta = frappe.get_meta(doctype)
    title_field = meta.title_field or "name"
    display_title = str(getattr(doc, title_field, None) or docname)
    verbs: list[dict[str, Any]] = []

    if frappe.has_permission(doctype, "write", doc=docname, user=resolved_user):
        verbs.append(
            {
                "verb": "append_timeline_note",
                "label": f"Add note on {doctype}: {display_title}",
                "doctype": doctype,
                "docname": docname,
                "expected_modified": str(doc.modified),
            }
        )
        if frappe.db.exists("Workflow", {"document_type": doctype, "is_active": 1}):
            from frappe.model.workflow import get_transitions

            for tr in get_transitions(doc):
                action_name = str(tr.get("action") or "")
                if action_name:
                    verbs.append(
                        {
                            "verb": f"workflow:{action_name}",
                            "label": f"{action_name} {doctype}: {display_title}",
                            "doctype": doctype,
                            "docname": docname,
                            "expected_modified": str(doc.modified),
                        }
                    )
    return verbs


def execute_doctype_verb(
    *,
    thread_id: str,
    doctype: str,
    docname: str,
    verb: str,
    expected_modified: str | None = None,
    params: dict[str, Any] | None = None,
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
        op_kind="workflow_action",
    )
    if policy_mode == "propose":
        from mailclient.mail._core.proposals import create_proposal

        return {
            "status": "proposed",
            "proposal": create_proposal(
                thread_id=thread_id,
                op_kind="workflow_action",
                args={
                    "doctype": doctype,
                    "docname": docname,
                    "verb": verb,
                    "expected_modified": expected_modified,
                    "params": params or {},
                },
                rationale=f"Agent proposed DocType action '{verb}' on {doctype} {docname}.",
                user=resolved_user,
                via=via,
            ),
        }

    if not frappe.db.exists(doctype, docname):
        raise NotFoundError(f"{doctype} '{docname}' not found.")
    if not frappe.has_permission(doctype, "write", doc=docname, user=resolved_user):
        raise DocTypePermissionError(f"User '{resolved_user}' lacks write permission on {doctype} '{docname}'.")

    doc = frappe.get_doc(doctype, docname)
    if expected_modified and str(doc.modified) != expected_modified:
        raise StaleRevisionError(
            f"{doctype} '{docname}' was modified in Desk; refresh context before applying '{verb}'.",
            details={"expected_modified": expected_modified, "actual_modified": str(doc.modified)},
        )

    outcome: dict[str, Any]
    if verb == "append_timeline_note":
        note_text = str((params or {}).get("note") or f"Updated from email conversation {thread_id}")
        comment = doc.add_comment("Comment", text=note_text)
        outcome = {"verb": verb, "comment": str(comment.name)}
    elif verb.startswith("workflow:"):
        from frappe.model.workflow import apply_workflow

        action_name = verb.removeprefix("workflow:")
        updated = apply_workflow(doc, action_name)
        outcome = {"verb": verb, "workflow_state": str(getattr(updated, "workflow_state", ""))}
    else:
        raise ValidationError(f"Unsupported DocType verb '{verb}'.")

    link_doctype_to_thread(
        thread_id=thread_id,
        link_doctype=doctype,
        link_name=docname,
        user=resolved_user,
        via=via,
    )
    return {"status": "executed", "doctype": doctype, "docname": docname, **outcome}
