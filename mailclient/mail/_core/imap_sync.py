"""Frappe persistence, folder discovery, and async IMAP writeback jobs."""

from __future__ import annotations

import contextlib
import json
from typing import Any

import frappe

from mailclient.mail._core.accounts import assert_account_access, is_agent_user, list_user_accounts
from mailclient.mail._core.errors import PolicyDeniedError, ValidationError
from mailclient.mail._core.imap_protocol import (
    ImapFolderEntry,
    ImapWritebackError,
    SpecialFolderRole,
    decode_imap_bytes,
    default_imap_sync_config,
    detect_special_folders,
    imap_move_uid,
    imap_update_flag,
    match_inbound_split_folder,
    parse_imap_list_line,
    resolve_inbound_folder_mapping,
    resolve_special_folder,
    sanitize_custom_rules,
    sanitize_imap_sync_config,
)
from mailclient.mail._core.triage_policy import ActorVia, FlagActionKind, FolderState, SplitCategory

IMAP_SYNC_CONFIG_KEY = "mailclient_imap_sync_config"
_STATE_ROLE: dict[str, SpecialFolderRole] = {
    "archived": "archive_folder",
    "trashed": "trash_folder",
    "snoozed": "snoozed_folder",
}

__all__ = [
    "discover_imap_folders",
    "enqueue_imap_flag_sync",
    "enqueue_imap_inbound_split_move",
    "enqueue_imap_triage_sync",
    "get_imap_sync_config",
    "list_imap_sync_configs",
    "match_inbound_split_folder",
    "resolve_inbound_folder_mapping",
    "run_imap_flag_sync",
    "run_imap_move_communication",
    "run_imap_triage_sync",
    "save_imap_sync_config",
    "sync_custom_splits_to_account_configs",
]


def _parse_capabilities(imap: Any) -> set[str]:
    caps: set[str] = set()
    raw_caps = getattr(imap, "capabilities", None)
    if isinstance(raw_caps, (tuple, list, set)):
        for item in raw_caps:
            caps.add(decode_imap_bytes(item).upper())
    if not caps and hasattr(imap, "capability"):
        status, data = imap.capability()
        if status == "OK" and data:
            for item in data:
                for tok in decode_imap_bytes(item).split():
                    caps.add(tok.upper())
    return caps


def _list_folder_entries(imap: Any) -> list[ImapFolderEntry]:
    status, raw_lines = imap.list('""', "*")
    if status != "OK":
        raise ImapWritebackError(f"IMAP LIST failed ({status}).")
    return [e for e in (parse_imap_list_line(line) for line in raw_lines or []) if e is not None]


def get_imap_sync_config(
    email_account: str,
    *,
    user: str | None = None,
    check_access: bool = True,
) -> dict[str, Any]:
    if check_access:
        assert_account_access(email_account, user=user)
    raw = frappe.db.get_value(
        "DefaultValue",
        {"parent": email_account, "defkey": IMAP_SYNC_CONFIG_KEY},
        "defvalue",
    )
    if not raw:
        return default_imap_sync_config()
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return default_imap_sync_config()
    return sanitize_imap_sync_config(parsed if isinstance(parsed, dict) else None)


def list_imap_sync_configs(user: str | None = None) -> dict[str, dict[str, Any]]:
    accounts = list_user_accounts(user)
    return {
        acct["name"]: get_imap_sync_config(acct["name"], check_access=False)
        for acct in accounts
    }


def _sync_email_account_imap_folders(email_account: str, config: dict[str, Any]) -> None:
    if not frappe.db.exists("Email Account", email_account):
        return
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0):
        return

    wanted: list[str] = []
    for key in ("inbox_folder", "archive_folder", "trash_folder", "snoozed_folder"):
        val = str(config.get(key) or "").strip()
        if val:
            wanted.append(val)
    if config.get("mode") == "full_with_splits":
        split_folders = config.get("split_folders") or {}
        if isinstance(split_folders, dict):
            for val in split_folders.values():
                if str(val or "").strip():
                    wanted.append(str(val).strip())
        for rule in config.get("custom_split_rules") or []:
            if isinstance(rule, dict) and rule.get("enabled", True):
                folder = str(rule.get("imap_folder") or "").strip()
                if folder:
                    wanted.append(folder)

    existing_rows = list(getattr(ea_doc, "imap_folder", None) or [])
    existing_names = {
        str(r.folder_name).strip().lower() for r in existing_rows if getattr(r, "folder_name", None)
    }
    changed = False
    for folder in wanted:
        if folder.lower() not in existing_names:
            ea_doc.append("imap_folder", {"folder_name": folder})
            existing_names.add(folder.lower())
            changed = True
    if changed:
        ea_doc.flags.ignore_permissions = True
        ea_doc.save(ignore_permissions=True)


def save_imap_sync_config(
    *,
    email_account: str,
    config: dict[str, Any],
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved = user or frappe.session.user
    if via != "human_ui" or is_agent_user(str(resolved)):
        raise PolicyDeniedError(
            "Only human UI sessions can configure IMAP folder sync.",
            details={"user": str(resolved), "via": via, "email_account": email_account},
        )
    assert_account_access(email_account, user=resolved)
    sanitized = sanitize_imap_sync_config(config)
    frappe.defaults.set_user_default(
        IMAP_SYNC_CONFIG_KEY,
        json.dumps(sanitized, sort_keys=True),
        user=email_account,
    )
    _sync_email_account_imap_folders(email_account, sanitized)
    return sanitized


def sync_custom_splits_to_account_configs(
    *,
    custom_splits: list[dict[str, Any]],
    user: str | None = None,
) -> None:
    """Propagate custom splits that specify an imapFolder into each matching Email Account's IMAP config."""
    accounts = list_user_accounts(user)
    for acct in accounts:
        acct_name = acct["name"]
        cfg = get_imap_sync_config(acct_name, check_access=False)
        matching_rules: list[dict[str, Any]] = []
        for split in custom_splits:
            if not isinstance(split, dict):
                continue
            folder = str(split.get("imapFolder") or split.get("imap_folder") or "").strip()
            if not folder:
                continue
            scoped_accounts = [str(a) for a in (split.get("accounts") or []) if str(a).strip()]
            if scoped_accounts and acct_name not in scoped_accounts:
                continue
            matching_rules.append(
                {
                    "id": str(split.get("id") or ""),
                    "name": str(split.get("name") or ""),
                    "imap_folder": folder,
                    "enabled": bool(split.get("enabled", True)),
                    "senders": list(split.get("senders") or []),
                    "keywords": list(split.get("keywords") or []),
                    "unread_only": bool(split.get("unreadOnly", False)),
                }
            )
        sanitized_rules = sanitize_custom_rules(matching_rules)
        if cfg.get("custom_split_rules") != sanitized_rules:
            updated = {**cfg, "custom_split_rules": sanitized_rules}
            frappe.defaults.set_user_default(
                IMAP_SYNC_CONFIG_KEY,
                json.dumps(updated, sort_keys=True),
                user=acct_name,
            )
            _sync_email_account_imap_folders(acct_name, updated)


def discover_imap_folders(
    *,
    email_account: str,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved = user or frappe.session.user
    if via != "human_ui" or is_agent_user(str(resolved)):
        raise PolicyDeniedError(
            "Only human UI sessions can probe IMAP folders.",
            details={"user": str(resolved), "via": via, "email_account": email_account},
        )
    assert_account_access(email_account, user=resolved)
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        raise ValidationError(
            f"IMAP incoming server is not configured on Email Account '{email_account}'."
        )

    server = ea_doc.get_incoming_server(in_receive=True)
    if not server or not getattr(server, "imap", None):
        raise ValidationError(f"Could not establish IMAP session for '{email_account}'.")

    imap = server.imap
    try:
        caps = _parse_capabilities(imap)
        try:
            entries = _list_folder_entries(imap)
        except ImapWritebackError as exc:
            raise ValidationError(f"IMAP LIST failed for '{email_account}'.") from exc
    finally:
        with contextlib.suppress(Exception):
            imap.logout()

    detected = detect_special_folders(entries)
    current = get_imap_sync_config(email_account, check_access=False)
    updated = {
        **current,
        "delimiter": detected["delimiter"],
        "last_synced_folders": detected["folders"][:200],
    }
    frappe.defaults.set_user_default(
        IMAP_SYNC_CONFIG_KEY,
        json.dumps(updated, sort_keys=True),
        user=email_account,
    )
    return {
        "email_account": email_account,
        "folders": detected["folders"],
        "delimiter": detected["delimiter"],
        "supports_move": "MOVE" in caps,
        "supports_special_use": "SPECIAL-USE" in caps,
        "suggested": detected["suggested"],
    }


def _target_folder_for_state(
    config: dict[str, Any],
    folder_state: FolderState,
    split_category: SplitCategory,
) -> str:
    role = _STATE_ROLE.get(folder_state)
    if role:
        return str(config.get(role) or "")
    if config.get("mode") == "full_with_splits":
        split_folders = config.get("split_folders") or {}
        if isinstance(split_folders, dict):
            mapped = str(split_folders.get(split_category) or "").strip()
            if mapped:
                return mapped
    return str(config.get("inbox_folder") or "INBOX")


def enqueue_imap_triage_sync(
    *,
    email_account: str,
    thread_id: str,
    folder_state: FolderState,
    split_category: SplitCategory,
) -> None:
    frappe.enqueue(
        "mailclient.mail._core.imap_sync.run_imap_triage_sync",
        queue="short",
        enqueue_after_commit=True,
        email_account=email_account,
        thread_id=thread_id,
        folder_state=folder_state,
        split_category=split_category,
    )


def enqueue_imap_flag_sync(
    *,
    email_account: str,
    thread_id: str,
    action: FlagActionKind,
) -> None:
    if action in ("pin", "unpin"):
        return
    frappe.enqueue(
        "mailclient.mail._core.imap_sync.run_imap_flag_sync",
        queue="short",
        enqueue_after_commit=True,
        email_account=email_account,
        thread_id=thread_id,
        action=action,
    )


def enqueue_imap_inbound_split_move(
    *,
    email_account: str,
    comm_name: str,
    target_folder: str,
) -> None:
    cfg = get_imap_sync_config(email_account, check_access=False)
    if cfg.get("mode") != "full_with_splits":
        return
    frappe.enqueue(
        "mailclient.mail._core.imap_sync.run_imap_move_communication",
        queue="short",
        enqueue_after_commit=True,
        email_account=email_account,
        comm_name=comm_name,
        target_folder=target_folder,
    )


def _move_communication(
    imap: Any,
    caps: set[str],
    email_account: str,
    comm: dict[str, Any],
    src_folder: str,
    target_folder: str,
) -> bool:
    """Move one Communication's IMAP message and persist its new folder/UID. Failures go to Error Log."""
    uid = int(comm["uid"])
    title = f"IMAP move failed for {email_account} / {comm['name']}"
    try:
        new_uid = imap_move_uid(
            imap,
            uid=uid,
            source_folder=src_folder,
            target_folder=target_folder,
            supports_move="MOVE" in caps,
            supports_uidplus="UIDPLUS" in caps,
        )
    except ImapWritebackError as exc:
        frappe.log_error(title=title, message=str(exc))
        return False
    if not new_uid:
        # Moved, but the server sent no COPYUID: the old UID now points at nothing (or another message).
        frappe.log_error(
            title=f"IMAP move without COPYUID for {email_account} / {comm['name']}",
            message=f"UID {uid} moved {src_folder} -> {target_folder}; new UID unknown, cleared locally.",
        )
    frappe.db.set_value(
        "Communication",
        str(comm["name"]),
        {"imap_folder": target_folder, "uid": new_uid or 0},
        update_modified=False,
    )
    return True


def run_imap_triage_sync(
    *,
    email_account: str,
    thread_id: str,
    folder_state: FolderState,
    split_category: SplitCategory,
) -> dict[str, int]:
    cfg = get_imap_sync_config(email_account, check_access=False)
    if not frappe.db.exists("Email Account", email_account):
        return {"moved": 0}
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        return {"moved": 0}

    from mailclient.mail._core.conversations import get_thread_communications

    comms = get_thread_communications(thread_id, email_account)
    target_folder = _target_folder_for_state(cfg, folder_state, split_category)
    candidates = [
        c
        for c in comms
        if int(c.get("uid") or 0) > 0 and str(c.get("sent_or_received") or "") == "Received"
    ]
    if not candidates:
        return {"moved": 0}

    moved = 0
    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return {"moved": 0}
        imap = server.imap
        caps = _parse_capabilities(imap)
        role = _STATE_ROLE.get(folder_state)
        if role:
            target_folder = resolve_special_folder(_list_folder_entries(imap), role, target_folder)
        if not target_folder:
            frappe.log_error(
                title=f"IMAP triage sync skipped for {email_account} / {thread_id}",
                message=f"No IMAP folder for '{folder_state}' found on the server; configure it in Settings.",
            )
            return {"moved": 0}
        for comm in candidates:
            src_folder = str(comm.get("imap_folder") or cfg.get("inbox_folder") or "INBOX")
            if src_folder.lower() == target_folder.lower():
                continue
            if _move_communication(imap, caps, email_account, comm, src_folder, target_folder):
                moved += 1
        if moved > 0:
            frappe.db.commit()
    except Exception:
        frappe.log_error(title=f"IMAP triage sync failed for {email_account} / {thread_id}")
    finally:
        if server and getattr(server, "imap", None):
            with contextlib.suppress(Exception):
                server.imap.logout()
    return {"moved": moved}


def run_imap_flag_sync(
    *,
    email_account: str,
    thread_id: str,
    action: FlagActionKind,
) -> dict[str, int]:
    cfg = get_imap_sync_config(email_account, check_access=False)
    if not frappe.db.exists("Email Account", email_account):
        return {"updated": 0}
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        return {"updated": 0}

    if action == "mark_read":
        flag, add = "\\Seen", True
    elif action == "mark_unread":
        flag, add = "\\Seen", False
    elif action == "star":
        flag, add = "\\Flagged", True
    elif action == "unstar":
        flag, add = "\\Flagged", False
    else:
        return {"updated": 0}

    from mailclient.mail._core.conversations import get_thread_communications

    comms = get_thread_communications(thread_id, email_account)
    candidates = [c for c in comms if int(c.get("uid") or 0) > 0]
    if not candidates:
        return {"updated": 0}

    updated = 0
    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return {"updated": 0}
        imap = server.imap
        for comm in candidates:
            folder = str(comm.get("imap_folder") or cfg.get("inbox_folder") or "INBOX")
            if imap_update_flag(imap, uid=int(comm["uid"]), folder=folder, flag=flag, add=add):
                updated += 1
            else:
                frappe.log_error(
                    title=f"IMAP flag sync failed for {email_account} / {thread_id}",
                    message=f"UID STORE {flag} add={add} on UID {comm['uid']} in {folder} was rejected.",
                )
    except Exception:
        frappe.log_error(title=f"IMAP flag sync failed for {email_account} / {thread_id}")
    finally:
        if server and getattr(server, "imap", None):
            with contextlib.suppress(Exception):
                server.imap.logout()
    return {"updated": updated}


def run_imap_move_communication(
    *,
    email_account: str,
    comm_name: str,
    target_folder: str,
) -> dict[str, int]:
    cfg = get_imap_sync_config(email_account, check_access=False)
    if cfg.get("mode") != "full_with_splits" or not frappe.db.exists("Communication", comm_name):
        return {"moved": 0}
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        return {"moved": 0}

    comm = frappe.get_doc("Communication", comm_name)
    uid = int(getattr(comm, "uid", 0) or 0)
    if uid <= 0:
        return {"moved": 0}
    src_folder = str(getattr(comm, "imap_folder", None) or cfg.get("inbox_folder") or "INBOX")
    if src_folder.lower() == target_folder.lower():
        return {"moved": 0}

    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return {"moved": 0}
        imap = server.imap
        comm_row = {"name": comm_name, "uid": uid}
        if not _move_communication(
            imap, _parse_capabilities(imap), email_account, comm_row, src_folder, target_folder
        ):
            return {"moved": 0}
        frappe.db.commit()
        return {"moved": 1}
    except Exception:
        frappe.log_error(title=f"IMAP split move failed for {email_account} / {comm_name}")
        return {"moved": 0}
    finally:
        if server and getattr(server, "imap", None):
            with contextlib.suppress(Exception):
                server.imap.logout()
