"""Conversation projection, inbox listing, full-text search, and Frappe Context Lens."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal

import frappe

from mailclient.mail._core.accounts import assert_account_access, get_active_account_names
from mailclient.mail._core.errors import NotFoundError
from mailclient.mail._core.events import next_op_id, record_event
from mailclient.mail._core.imap_sync import (
    enqueue_imap_inbound_split_move,
    get_imap_sync_config,
    match_inbound_split_folder,
    resolve_inbound_folder_mapping,
)
from mailclient.mail._core.sanitize import (
    build_untrusted_content_envelope,
    extract_thread_id,
    html_to_plain_text,
    sanitize_email_html,
)
from mailclient.mail._core.triage_policy import (
    FolderState,
    SplitCategory,
    ThreadStateModel,
    apply_inbound_arrival,
    parse_folder_state,
    parse_split_category,
)
from mailclient.mail._core.write_trace import record_db_write


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _flag_key(thread_id: str, user: str) -> str:
    return f"{thread_id}::{user}"


def _classify_split(subject: str, sender: str) -> SplitCategory:
    low_sender = sender.lower()
    low_subject = subject.lower()
    if "noreply" in low_sender or "no-reply" in low_sender or "notifications@" in low_sender:
        return "updates"
    if "newsletter" in low_subject or "digest" in low_subject or "promo" in low_subject:
        return "promotions"
    if "forum" in low_sender or "discuss" in low_sender:
        return "forums"
    return "primary"


def get_user_flags(thread_ids: list[str], user: str) -> dict[str, dict[str, bool]]:
    if not thread_ids:
        return {}
    rows = frappe.get_all(
        "Mail User Thread Flag",
        filters={"thread_id": ["in", thread_ids], "user": user},
        fields=["thread_id", "seen", "starred", "pinned"],
        ignore_permissions=True,
    )
    return {
        str(row["thread_id"]): {
            "seen": bool(row.get("seen")),
            "starred": bool(row.get("starred")),
            "pinned": bool(row.get("pinned")),
        }
        for row in rows
    }


def upsert_user_flag(
    *,
    thread_id: str,
    user: str,
    seen: bool | None = None,
    starred: bool | None = None,
    pinned: bool | None = None,
) -> dict[str, bool]:
    key = _flag_key(thread_id, user)
    if frappe.db.exists("Mail User Thread Flag", key):
        doc = frappe.get_doc("Mail User Thread Flag", key)
    else:
        doc = frappe.get_doc(
            {
                "doctype": "Mail User Thread Flag",
                "flag_key": key,
                "thread_id": thread_id,
                "user": user,
                "seen": 0,
                "starred": 0,
                "pinned": 0,
            }
        )
        doc.insert(ignore_permissions=True)
    if seen is not None:
        doc.seen = 1 if seen else 0
    if starred is not None:
        doc.starred = 1 if starred else 0
    if pinned is not None:
        doc.pinned = 1 if pinned else 0
    doc.save(ignore_permissions=True)
    return {"seen": bool(doc.seen), "starred": bool(doc.starred), "pinned": bool(doc.pinned)}


def sync_communication_to_thread(
    comm: Any,
    *,
    is_new: bool = True,
    emit_event: bool = True,
) -> dict[str, Any] | None:
    if getattr(comm, "communication_medium", None) not in ("Email", None, ""):
        return None
    email_account = str(getattr(comm, "email_account", "") or "")
    if not email_account:
        return None

    in_reply_to_msg_id: str | None = None
    in_reply_to_name = getattr(comm, "in_reply_to", None)
    if in_reply_to_name:
        parent_row = frappe.db.get_value(
            "Communication",
            in_reply_to_name,
            ["message_id", "email_account"],
            as_dict=True,
        )
        if parent_row and str(parent_row.get("email_account") or "") == email_account:
            parent_msg_id = parent_row.get("message_id")
            in_reply_to_msg_id = str(parent_msg_id) if parent_msg_id else f"comm:{in_reply_to_name}"

    raw_thread_id = extract_thread_id(
        communication_name=str(comm.name),
        message_id=str(getattr(comm, "message_id", "") or "") or None,
        in_reply_to=in_reply_to_msg_id,
    )
    thread_id = raw_thread_id
    if frappe.db.exists("Mail Thread State", thread_id):
        existing_acct = str(frappe.db.get_value("Mail Thread State", thread_id, "email_account") or "")
        if existing_acct and existing_acct != email_account:
            legacy_scoped = f"{email_account}::{raw_thread_id}"[:140]
            legacy_acct = (
                str(frappe.db.get_value("Mail Thread State", legacy_scoped, "email_account") or "")
                if frappe.db.exists("Mail Thread State", legacy_scoped)
                else ""
            )
            if legacy_acct == email_account:
                thread_id = legacy_scoped
            else:
                digest = hashlib.sha256(f"{email_account}\0{raw_thread_id}".encode()).hexdigest()[:24]
                thread_id = f"{email_account[:60]}::{digest}"

    subject = str(getattr(comm, "subject", "") or "(No subject)")
    sender = str(getattr(comm, "sender", "") or "")
    content = str(getattr(comm, "content", "") or getattr(comm, "text_content", "") or "")
    snippet = html_to_plain_text(content)[:220]
    comm_date = str(getattr(comm, "communication_date", "") or _now_iso())
    sent_or_received = str(getattr(comm, "sent_or_received", "Received") or "Received")

    op_id = next_op_id()
    comm_imap_folder = str(getattr(comm, "imap_folder", None) or "").strip()
    imap_cfg = get_imap_sync_config(email_account, check_access=False)

    if frappe.db.exists("Mail Thread State", thread_id):
        doc = frappe.get_doc("Mail Thread State", thread_id)
        if str(doc.email_account or "") != email_account:
            digest = hashlib.sha256(
                f"{email_account}\0{raw_thread_id}\0{comm.name}".encode()
            ).hexdigest()[:24]
            thread_id = f"{email_account[:60]}::{digest}"
            doc = None
    else:
        doc = None

    if doc is not None:
        participants = json.loads(str(doc.participants_json or "[]"))
        if sender and sender not in participants:
            participants.append(sender)
        doc.subject = doc.subject or subject
        doc.snippet = snippet or doc.snippet
        doc.participants_json = json.dumps(participants)
        doc.last_message_at = comm_date
        if is_new:
            doc.message_count = count_thread_communications(thread_id, email_account)

        if is_new and sent_or_received == "Received":
            model = ThreadStateModel(
                thread_id=thread_id,
                email_account=email_account,
                folder_state=parse_folder_state(str(doc.folder_state or "inbox")),
                split_category=parse_split_category(str(doc.split_category or "primary")),
                snooze_until=str(doc.snooze_until) if doc.snooze_until else None,
                reply_reminder_at=str(doc.reply_reminder_at) if doc.reply_reminder_at else None,
                reply_reminder_active=bool(doc.reply_reminder_active),
                thread_rev=int(doc.thread_rev or 1),
                inbound_rev=int(doc.inbound_rev or 1),
                last_triage_op_id=str(doc.last_triage_op_id or "") or None,
                seen=False,
                starred=False,
                pinned=False,
            )
            next_model = apply_inbound_arrival(model, op_id=op_id)
            doc.folder_state = next_model.folder_state
            doc.snooze_until = next_model.snooze_until
            doc.reply_reminder_active = 1 if next_model.reply_reminder_active else 0
            doc.reply_reminder_at = next_model.reply_reminder_at
            doc.thread_rev = next_model.thread_rev
            doc.inbound_rev = next_model.inbound_rev
            doc.last_triage_op_id = next_model.last_triage_op_id
            frappe.db.set_value("Mail User Thread Flag", {"thread_id": thread_id}, "seen", 0)
            frappe.db.set_value(
                "Mail Draft",
                {"thread_id": thread_id, "draft_state": ["in", ["editing", "proposed", "queued_undo"]]},
                "draft_state",
                "stale",
            )
            frappe.db.set_value(
                "Mail Proposal",
                {"thread_id": thread_id, "status": "proposed"},
                "status",
                "superseded",
            )
        elif is_new:
            doc.thread_rev = int(doc.thread_rev or 1) + 1
        doc.save(ignore_permissions=True)
    else:
        mapped_folder, mapped_split = resolve_inbound_folder_mapping(
            imap_cfg, imap_folder=comm_imap_folder
        )
        initial_folder: FolderState = mapped_folder or "inbox"
        initial_split: SplitCategory = mapped_split or _classify_split(subject, sender)
        doc = frappe.get_doc(
            {
                "doctype": "Mail Thread State",
                "thread_id": thread_id,
                "email_account": email_account,
                "root_communication": str(comm.name),
                "subject": subject,
                "snippet": snippet,
                "participants_json": json.dumps([sender] if sender else []),
                "last_message_at": comm_date,
                "message_count": 1,
                "folder_state": initial_folder,
                "split_category": initial_split,
                "thread_rev": 1,
                "inbound_rev": 1,
                "last_triage_op_id": op_id,
            }
        )
        doc.insert(ignore_permissions=True)

    inbox_name = str(imap_cfg.get("inbox_folder") or "INBOX").lower()
    if (
        is_new
        and sent_or_received == "Received"
        and emit_event
        and int(getattr(comm, "uid", 0) or 0) > 0
        and (not comm_imap_folder or comm_imap_folder.lower() == inbox_name)
    ):
        target_split_folder = match_inbound_split_folder(
            imap_cfg,
            subject=subject,
            sender=sender,
            snippet=snippet,
            split_category=parse_split_category(str(doc.split_category or "primary")),
            seen=bool(getattr(comm, "seen", 0)),
        )
        if target_split_folder:
            enqueue_imap_inbound_split_move(
                email_account=email_account,
                comm_name=str(comm.name),
                target_folder=target_split_folder,
            )

    record_db_write(
        golden_path="GP-02",
        action="InboundMessageArrived" if sent_or_received == "Received" else "OutboundMessageSynced",
        doctype="Mail Thread State",
        docname=thread_id,
        state_snapshot={
            "folder_state": str(doc.folder_state),
            "thread_rev": int(doc.thread_rev),
            "inbound_rev": int(doc.inbound_rev),
            "reply_reminder_active": bool(doc.reply_reminder_active),
        },
    )

    if emit_event:
        record_event(
            email_account=email_account,
            thread_id=thread_id,
            event_type="message_inserted",
            actor_user=str(getattr(comm, "owner", None) or frappe.session.user or "Administrator"),
            via="system",
            op_id=op_id,
            payload={
                "communication": str(comm.name),
                "sent_or_received": sent_or_received,
                "folder_state": str(doc.folder_state),
                "thread_rev": int(doc.thread_rev),
                "inbound_rev": int(doc.inbound_rev),
            },
        )
    return {"thread_id": thread_id, "thread_rev": int(doc.thread_rev), "inbound_rev": int(doc.inbound_rev)}


def backfill_recent_communications(limit: int = 500) -> dict[str, int]:
    """Idempotently index recent existing Frappe Email Communication rows into Mail Thread State."""
    names = frappe.get_all(
        "Communication",
        filters={
            "communication_medium": "Email",
            "email_account": ["is", "set"],
        },
        pluck="name",
        order_by="communication_date desc, creation desc",
        limit_page_length=max(1, min(int(limit), 5000)),
        ignore_permissions=True,
    )
    synced = 0
    failed = 0
    # Process oldest-first within the window so thread root and latest snippet land in chronological order.
    for comm_name in reversed(names):
        try:
            comm = frappe.get_doc("Communication", str(comm_name))
            res = sync_communication_to_thread(comm, is_new=True, emit_event=False)
            if res:
                synced += 1
        except Exception:
            failed += 1
            frappe.log_error(title=f"Mailclient backfill failed for {comm_name}")
    frappe.db.commit()
    return {"scanned": len(names), "synced": synced, "failed": failed}


_THREAD_FIELDS = [
    "name",
    "subject",
    "sender",
    "sender_full_name",
    "recipients",
    "cc",
    "bcc",
    "content",
    "text_content",
    "sent_or_received",
    "communication_date",
    "message_id",
    "in_reply_to",
    "reference_doctype",
    "reference_name",
    "has_attachment",
    "seen",
    "uid",
    "imap_folder",
]


HeaderRow = tuple[str, str, str, str]


def _read_thread_headers(email_account: str) -> list[HeaderRow]:
    """The account's (name, bare message_id, in_reply_to, bare in_reply_to) rows in walk order; no bodies."""
    rows = frappe.get_all(
        "Communication",
        filters={"email_account": email_account, "communication_medium": "Email"},
        fields=["name", "message_id", "in_reply_to"],
        order_by="communication_date asc, creation asc",
        as_list=True,
        ignore_permissions=True,
    )
    headers: list[HeaderRow] = []
    for name, message_id, in_reply_to in rows:
        in_reply = str(in_reply_to or "")
        headers.append((str(name), str(message_id or "").strip().strip("<>"), in_reply, in_reply.strip("<>")))
    return headers


def _thread_member_names(
    thread_id: str, email_account: str, headers_by_account: dict[str, list[HeaderRow]] | None = None
) -> list[str]:
    """Ordered single-pass walk over the account's headers; headers_by_account shares one read per request."""
    state = frappe.get_doc("Mail Thread State", thread_id)
    root_name = str(state.root_communication)
    if headers_by_account is None:
        headers = _read_thread_headers(email_account)
    elif email_account in headers_by_account:
        headers = headers_by_account[email_account]
    else:
        headers = headers_by_account[email_account] = _read_thread_headers(email_account)

    matched: list[str] = []
    matched_names: set[str] = {root_name}
    matched_msg_ids: set[str] = {thread_id}

    for name, msg_id, in_reply, in_reply_bare in headers:
        if (
            name == root_name
            or (msg_id and msg_id == thread_id)
            or in_reply in matched_names
            or in_reply_bare in matched_msg_ids
        ):
            matched.append(name)
            matched_names.add(name)
            if msg_id:
                matched_msg_ids.add(msg_id)

    return matched


def count_thread_communications(thread_id: str, email_account: str) -> int:
    return len(_thread_member_names(thread_id, email_account))


def get_thread_communications(
    thread_id: str, email_account: str, headers_by_account: dict[str, list[HeaderRow]] | None = None
) -> list[dict[str, Any]]:
    names = _thread_member_names(thread_id, email_account, headers_by_account)
    if not names:
        return []
    rows = frappe.get_all(
        "Communication",
        filters={"name": ["in", names], "email_account": email_account, "communication_medium": "Email"},
        fields=_THREAD_FIELDS,
        ignore_permissions=True,
    )
    by_name = {str(row["name"]): dict(row) for row in rows}
    return [by_name[name] for name in names if name in by_name]


def build_context_lens(
    *,
    thread_id: str,
    communications: list[dict[str, Any]],
    user: str,
) -> dict[str, Any]:
    comm_names = [str(c["name"]) for c in communications]
    linked_entities: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    if comm_names:
        link_rows = frappe.get_all(
            "Communication Link",
            filters={"parent": ["in", comm_names], "parenttype": "Communication"},
            fields=["link_doctype", "link_name", "link_title", "communication_date"],
            ignore_permissions=True,
        )
        for link in link_rows:
            dt = str(link["link_doctype"])
            dn = str(link["link_name"])
            if (dt, dn) in seen_pairs:
                continue
            if not frappe.has_permission(dt, "read", doc=dn, user=user):
                continue
            seen_pairs.add((dt, dn))
            summary = _project_entity_summary(dt, dn, user=user, source="timeline_link")
            if summary:
                linked_entities.append(summary)

    sender_emails = {
        str(c.get("sender") or "").strip().lower()
        for c in communications
        if c.get("sender")
    }
    discovered_entities: list[dict[str, Any]] = []
    if sender_emails:
        contact_emails = frappe.get_all(
            "Contact Email",
            filters={"email_id": ["in", sorted(sender_emails)]},
            fields=["parent"],
            ignore_permissions=True,
        )
        contact_names = sorted({str(row["parent"]) for row in contact_emails if row.get("parent")})
        if contact_names:
            dyn_links = frappe.get_all(
                "Dynamic Link",
                filters={"parent": ["in", contact_names], "parenttype": "Contact"},
                fields=["link_doctype", "link_name"],
                ignore_permissions=True,
            )
            for dl in dyn_links:
                dt = str(dl["link_doctype"])
                dn = str(dl["link_name"])
                if (dt, dn) in seen_pairs:
                    continue
                if not frappe.has_permission(dt, "read", doc=dn, user=user):
                    continue
                seen_pairs.add((dt, dn))
                summary = _project_entity_summary(dt, dn, user=user, source="contact_graph")
                if summary:
                    discovered_entities.append(summary)

    return {
        "thread_id": thread_id,
        "linked_entities": linked_entities,
        "suggested_entities": discovered_entities,
    }


def _project_entity_summary(
    doctype: str,
    docname: str,
    *,
    user: str,
    source: str,
) -> dict[str, Any] | None:
    if not frappe.db.exists(doctype, docname):
        return None
    if not frappe.has_permission(doctype, "read", doc=docname, user=user):
        return None
    doc = frappe.get_doc(doctype, docname)
    meta = frappe.get_meta(doctype)
    title_field = meta.title_field or "name"
    title = str(getattr(doc, title_field, None) or doc.name)
    status = str(getattr(doc, "status", None) or getattr(doc, "workflow_state", None) or "")
    desk_slug = doctype.lower().replace(" ", "-")
    return {
        "doctype": doctype,
        "name": str(doc.name),
        "title": title,
        "status": status,
        "modified": str(doc.modified),
        "source": source,
        "desk_route": f"/app/{desk_slug}/{doc.name}",
    }


CONVERSATION_ROW_FIELDS = [
    "thread_id",
    "email_account",
    "root_communication",
    "subject",
    "snippet",
    "participants_json",
    "last_message_at",
    "message_count",
    "folder_state",
    "split_category",
    "snooze_until",
    "reply_reminder_at",
    "reply_reminder_active",
    "thread_rev",
    "inbound_rev",
    "last_triage_op_id",
    "claim_holder",
    "claim_kind",
    "claim_epoch",
]


def read_latest_seq() -> int:
    max_row = frappe.db.sql("SELECT COALESCE(MAX(seq_id), 0) FROM `tabMail Event Log`")
    return int(max_row[0][0]) if max_row else 0


def build_conversation_rows(rows: list[dict[str, Any]], user: str) -> list[dict[str, Any]]:
    """Project Mail Thread State rows (CONVERSATION_ROW_FIELDS) into ConversationRow dicts, preserving order."""
    thread_ids = [str(row["thread_id"]) for row in rows]
    root_comm_names = [str(row["root_communication"]) for row in rows if row.get("root_communication")]
    root_folder_rows = (
        frappe.get_all(
            "Communication",
            filters={"name": ["in", root_comm_names]},
            fields=["name", "imap_folder"],
            ignore_permissions=True,
        )
        if root_comm_names
        else []
    )
    root_folder_map = {
        str(r["name"]): str(r.get("imap_folder") or "") for r in root_folder_rows
    }
    flags_map = get_user_flags(thread_ids, user)

    proposal_counts_raw = (
        frappe.get_all(
            "Mail Proposal",
            filters={"thread_id": ["in", thread_ids], "status": "proposed"},
            fields=["thread_id"],
            ignore_permissions=True,
        )
        if thread_ids
        else []
    )
    proposal_counts: dict[str, int] = {}
    for prow in proposal_counts_raw:
        tid = str(prow["thread_id"])
        proposal_counts[tid] = proposal_counts.get(tid, 0) + 1

    todo_counts_raw = (
        frappe.get_all(
            "Mail Handoff",
            filters={"thread_id": ["in", thread_ids], "status": ["in", ["open", "claimed", "handed_back"]]},
            fields=["thread_id"],
            ignore_permissions=True,
        )
        if thread_ids
        else []
    )
    todo_counts: dict[str, int] = {}
    for trow in todo_counts_raw:
        tid = str(trow["thread_id"])
        todo_counts[tid] = todo_counts.get(tid, 0) + 1

    items: list[dict[str, Any]] = []
    for row in rows:
        tid = str(row["thread_id"])
        flags = flags_map.get(tid, {"seen": False, "starred": False, "pinned": False})
        items.append(
            {
                "thread_id": tid,
                "email_account": str(row["email_account"]),
                "root_communication": str(row["root_communication"]),
                "imap_folder": root_folder_map.get(str(row["root_communication"]), ""),
                "subject": str(row.get("subject") or ""),
                "snippet": str(row.get("snippet") or ""),
                "participants": json.loads(str(row.get("participants_json") or "[]")),
                "last_message_at": str(row.get("last_message_at") or ""),
                "message_count": int(row.get("message_count") or 1),
                "folder_state": str(row.get("folder_state") or "inbox"),
                "split_category": str(row.get("split_category") or "primary"),
                "snooze_until": str(row["snooze_until"]) if row.get("snooze_until") else None,
                "reply_reminder_at": (
                    str(row["reply_reminder_at"]) if row.get("reply_reminder_at") else None
                ),
                "reply_reminder_active": bool(row.get("reply_reminder_active")),
                "thread_rev": int(row.get("thread_rev") or 1),
                "inbound_rev": int(row.get("inbound_rev") or 1),
                "last_triage_op_id": str(row.get("last_triage_op_id") or "") or None,
                "seen": flags["seen"],
                "starred": flags["starred"],
                "pinned": flags["pinned"],
                "claim_holder": str(row["claim_holder"]) if row.get("claim_holder") else None,
                "claim_kind": str(row["claim_kind"]) if row.get("claim_kind") else None,
                "claim_epoch": int(row.get("claim_epoch") or 0),
                "pending_proposals": proposal_counts.get(tid, 0),
                "open_todos": todo_counts.get(tid, 0),
            }
        )
    return items


def list_conversations(
    *,
    user: str | None = None,
    email_account: str | None = None,
    folder: FolderState | Literal["all", "starred", "pinned"] = "inbox",
    split_category: SplitCategory | None = None,
    query: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    # Read the cursor before the rows so get_deltas_since replays a write racing this list. A write that
    # commits later than its overlap window is recovered only by the client's full list_sync_threads walk.
    latest_seq = read_latest_seq()
    if email_account:
        assert_account_access(email_account, user=resolved_user)
        target_accounts = [email_account]
    else:
        target_accounts = get_active_account_names(resolved_user)
        if not target_accounts:
            return {"conversations": [], "total": 0, "latest_seq": latest_seq}

    filters: dict[str, Any] = {"email_account": ["in", target_accounts]}
    if folder in ("inbox", "archived", "snoozed", "trashed"):
        filters["folder_state"] = folder
    if split_category:
        filters["split_category"] = split_category

    rows = frappe.get_all(
        "Mail Thread State",
        filters=filters,
        fields=CONVERSATION_ROW_FIELDS,
        order_by="last_message_at desc",
        limit_page_length=500,
        ignore_permissions=True,
    )

    needle = (query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for item in build_conversation_rows(rows, resolved_user):
        if folder == "starred" and not item["starred"]:
            continue
        if folder == "pinned" and not item["pinned"]:
            continue
        if needle:
            haystack = f"{item['subject']} {item['snippet']} {' '.join(item['participants'])}".lower()
            if needle not in haystack:
                continue
        items.append(item)

    items.sort(key=lambda item: (not bool(item["pinned"]), item["last_message_at"]), reverse=False)
    items.sort(key=lambda item: (1 if item["pinned"] else 0, item["last_message_at"]), reverse=True)

    sliced = items[offset : offset + min(max(limit, 1), 200)]
    return {"conversations": sliced, "total": len(items), "latest_seq": latest_seq}


def get_conversation_detail(
    *,
    thread_id: str,
    user: str | None = None,
    include_linked_context: bool = True,
    headers_by_account: dict[str, list[HeaderRow]] | None = None,
) -> dict[str, Any]:
    resolved_user = user or frappe.session.user
    if not frappe.db.exists("Mail Thread State", thread_id):
        raise NotFoundError(f"Conversation '{thread_id}' not found.")
    state = frappe.get_doc("Mail Thread State", thread_id)
    email_account = str(state.email_account)
    assert_account_access(email_account, user=resolved_user)

    comms = get_thread_communications(thread_id, email_account, headers_by_account)
    flags = get_user_flags([thread_id], resolved_user).get(
        thread_id, {"seen": False, "starred": False, "pinned": False}
    )

    attachments_by_comm: dict[str, list[dict[str, Any]]] = {}
    comm_names = [str(c["name"]) for c in comms]
    if comm_names:
        for f in frappe.get_all(
            "File",
            filters={"attached_to_doctype": "Communication", "attached_to_name": ["in", comm_names]},
            fields=["name", "file_name", "file_size", "attached_to_name"],
            order_by="creation asc",
            ignore_permissions=True,
        ):
            attachments_by_comm.setdefault(str(f["attached_to_name"]), []).append(
                {
                    "name": str(f["name"]),
                    "file_name": str(f.get("file_name") or f["name"]),
                    "file_size": int(f.get("file_size") or 0),
                }
            )

    messages: list[dict[str, Any]] = []
    for comm in comms:
        raw_html = str(comm.get("content") or comm.get("text_content") or "")
        safe_html = sanitize_email_html(raw_html)
        untrusted = build_untrusted_content_envelope(
            subject=str(comm.get("subject") or ""),
            sender=str(comm.get("sender") or ""),
            body_html=raw_html,
        )
        messages.append(
            {
                "name": str(comm["name"]),
                "subject": str(comm.get("subject") or ""),
                "sender": str(comm.get("sender") or ""),
                "sender_full_name": str(comm.get("sender_full_name") or comm.get("sender") or ""),
                "recipients": str(comm.get("recipients") or ""),
                "cc": str(comm.get("cc") or ""),
                "sent_or_received": str(comm.get("sent_or_received") or "Received"),
                "communication_date": str(comm.get("communication_date") or ""),
                "message_id": str(comm.get("message_id") or ""),
                "body_html": safe_html,
                "untrusted_content": untrusted,
                "has_attachment": bool(comm.get("has_attachment")),
                "attachments": attachments_by_comm.get(str(comm["name"]), []),
            }
        )

    drafts = frappe.get_all(
        "Mail Draft",
        filters={
            "thread_id": thread_id,
            "draft_state": ["in", ["editing", "proposed", "queued_undo", "stale"]],
        },
        fields=[
            "name",
            "owner_user",
            "actor_kind",
            "draft_state",
            "base_thread_rev",
            "base_inbound_rev",
            "draft_revision",
            "recipients_json",
            "cc_json",
            "bcc_json",
            "subject",
            "blocks_json",
            "body_html",
            "rationale",
            "payload_sha256",
            "sealed_by",
            "sealed_sha256",
            "send_after",
        ],
        order_by="modified desc",
        ignore_permissions=True,
    )

    proposals = frappe.get_all(
        "Mail Proposal",
        filters={"thread_id": thread_id, "status": "proposed"},
        fields=[
            "name",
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
            "creation",
        ],
        order_by="creation desc",
        ignore_permissions=True,
    )

    comments = frappe.get_all(
        "Comment",
        filters={
            "comment_type": "Comment",
            "reference_doctype": "Communication",
            "reference_name": str(state.root_communication),
        },
        fields=["name", "comment_email", "comment_by", "content", "creation"],
        order_by="creation asc",
        ignore_permissions=True,
    )

    handoffs = frappe.get_all(
        "Mail Handoff",
        filters={"thread_id": thread_id},
        fields=[
            "todo_name",
            "initiating_user",
            "assigned_user",
            "lease_generation",
            "lease_holder",
            "lease_expires_at",
            "status",
        ],
        ignore_permissions=True,
    )
    todo_names = [str(h["todo_name"]) for h in handoffs]
    todos_by_name: dict[str, dict[str, Any]] = {}
    if todo_names:
        todo_rows = frappe.get_all(
            "ToDo",
            filters={"name": ["in", todo_names]},
            fields=["name", "status", "priority", "date", "description", "allocated_to", "assigned_by"],
            ignore_permissions=True,
        )
        todos_by_name = {str(t["name"]): dict(t) for t in todo_rows}

    enriched_todos: list[dict[str, Any]] = []
    for h in handoffs:
        tname = str(h["todo_name"])
        todo_row = todos_by_name.get(tname)
        if not todo_row:
            continue
        enriched_todos.append(
            {
                "name": tname,
                "status": str(todo_row.get("status") or "Open"),
                "priority": str(todo_row.get("priority") or "Medium"),
                "date": str(todo_row.get("date") or "") or None,
                "description": str(todo_row.get("description") or ""),
                "allocated_to": str(todo_row.get("allocated_to") or ""),
                "assigned_by": str(todo_row.get("assigned_by") or ""),
                "handoff_status": str(h.get("status") or "open"),
                "lease_generation": int(h.get("lease_generation") or 0),
                "lease_holder": str(h.get("lease_holder") or "") or None,
            }
        )

    context_lens = (
        build_context_lens(thread_id=thread_id, communications=comms, user=resolved_user)
        if include_linked_context
        else {"thread_id": thread_id, "linked_entities": [], "suggested_entities": []}
    )

    return {
        "thread": {
            "thread_id": thread_id,
            "email_account": email_account,
            "root_communication": str(state.root_communication),
            "subject": str(state.subject or ""),
            "snippet": str(state.snippet or ""),
            "participants": json.loads(str(state.participants_json or "[]")),
            "folder_state": str(state.folder_state or "inbox"),
            "split_category": str(state.split_category or "primary"),
            "snooze_until": str(state.snooze_until) if state.snooze_until else None,
            "reply_reminder_at": str(state.reply_reminder_at) if state.reply_reminder_at else None,
            "reply_reminder_active": bool(state.reply_reminder_active),
            "thread_rev": int(state.thread_rev or 1),
            "inbound_rev": int(state.inbound_rev or 1),
            "last_triage_op_id": str(state.last_triage_op_id or "") or None,
            "seen": flags["seen"],
            "starred": flags["starred"],
            "pinned": flags["pinned"],
            "claim_holder": str(state.claim_holder) if state.claim_holder else None,
            "claim_kind": str(state.claim_kind) if state.claim_kind else None,
            "claim_epoch": int(state.claim_epoch or 0),
        },
        "messages": messages,
        "drafts": [
            {
                "name": str(d["name"]),
                "owner_user": str(d["owner_user"]),
                "actor_kind": str(d["actor_kind"]),
                "draft_state": str(d["draft_state"]),
                "base_thread_rev": int(d["base_thread_rev"]),
                "base_inbound_rev": int(d["base_inbound_rev"]),
                "draft_revision": int(d["draft_revision"]),
                "recipients": json.loads(str(d.get("recipients_json") or "[]")),
                "cc": json.loads(str(d.get("cc_json") or "[]")),
                "bcc": json.loads(str(d.get("bcc_json") or "[]")),
                "subject": str(d.get("subject") or ""),
                "blocks": json.loads(str(d.get("blocks_json") or "[]")),
                "body_html": str(d.get("body_html") or ""),
                "rationale": str(d.get("rationale") or ""),
                "payload_sha256": str(d.get("payload_sha256") or ""),
                "sealed_by": str(d["sealed_by"]) if d.get("sealed_by") else None,
                "sealed_sha256": str(d["sealed_sha256"]) if d.get("sealed_sha256") else None,
                "send_after": str(d["send_after"]) if d.get("send_after") else None,
            }
            for d in drafts
        ],
        "proposals": [
            {
                "name": str(p["name"]),
                "proposer_user": str(p["proposer_user"]),
                "via": str(p["via"]),
                "op_kind": str(p["op_kind"]),
                "status": str(p["status"]),
                "base_thread_rev": int(p["base_thread_rev"]),
                "target_draft": str(p["target_draft"]) if p.get("target_draft") else None,
                "target_block_id": str(p["target_block_id"]) if p.get("target_block_id") else None,
                "target_block_sha256": (
                    str(p["target_block_sha256"]) if p.get("target_block_sha256") else None
                ),
                "args": json.loads(str(p.get("args_json") or "{}")),
                "rationale": str(p.get("rationale") or ""),
                "creation": str(p.get("creation") or ""),
            }
            for p in proposals
        ],
        "comments": [
            {
                "name": str(c["name"]),
                "author": str(c.get("comment_email") or ""),
                "author_name": str(c.get("comment_by") or c.get("comment_email") or ""),
                "content": sanitize_email_html(str(c.get("content") or "")),
                "creation": str(c.get("creation") or ""),
            }
            for c in comments
        ],
        "todos": enriched_todos,
        "context_lens": context_lens,
    }
