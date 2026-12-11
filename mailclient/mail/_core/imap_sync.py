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
    imap_examine,
    imap_fetch_message_ids,
    imap_move_uid,
    imap_update_flag,
    match_inbound_split_folder,
    normalize_message_id,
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
    "backfill_imap_state",
    "discover_imap_folders",
    "enqueue_imap_flag_sync",
    "enqueue_imap_inbound_split_move",
    "enqueue_imap_triage_sync",
    "get_imap_sync_config",
    "list_imap_sync_configs",
    "match_inbound_split_folder",
    "resolve_inbound_folder_mapping",
    "run_imap_backfill_batch",
    "run_imap_flag_sync",
    "run_imap_move_communication",
    "run_imap_triage_sync",
    "save_imap_sync_config",
    "sync_custom_splits_to_account_configs",
]


def _parse_capabilities(imap: Any) -> set[str]:
    """Post-login CAPABILITY. imaplib caches the pre-login list, which on Stalwart lacks MOVE and UIDPLUS."""
    status, data = imap.capability()
    if status != "OK":
        return set()
    return {tok.upper() for item in data or [] if item for tok in decode_imap_bytes(item).split()}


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

    # Only folders Frappe must pull. Core fetches every IMAP Folder row with one UID range (max uid over
    # all of the account's Communications), so archive/trash/snoozed rows would let their UIDs hide new
    # INBOX mail. Special folders come from the sync config and server LIST (see _known_folders).
    wanted: list[str] = [str(config.get("inbox_folder") or "").strip() or "INBOX"]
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


def _writeback_candidates(comms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Received messages that can be found on the server (a uid or a Message-ID to look up)."""
    return [
        c
        for c in comms
        if str(c.get("sent_or_received") or "") == "Received"
        and (int(c.get("uid") or 0) > 0 or normalize_message_id(c.get("message_id")))
    ]


_FETCH_CHUNK = 500


def _known_folders(ea_doc: Any, cfg: dict[str, Any], entries: list[ImapFolderEntry]) -> list[str]:
    """Folders a Communication can live in: the ones Frappe fetches from plus our special folders,
    resolved against the server LIST (they are not IMAP Folder rows, and may be unset in the config)."""
    names = [str(cfg.get("inbox_folder") or "INBOX")]
    names += [resolve_special_folder(entries, role, str(cfg.get(role) or "")) for role in _STATE_ROLE.values()]
    names += [str(getattr(r, "folder_name", "") or "") for r in getattr(ea_doc, "imap_folder", None) or []]
    out: list[str] = []
    for name in (n.strip() for n in names):
        if name and name.lower() not in {o.lower() for o in out}:
            out.append(name)
    return out


def _locate_messages(
    imap: Any,
    comms: list[dict[str, Any]],
    *,
    email_account: str,
    inbox: str,
    folders: list[str],
    stats: dict[str, int],
    persist: bool,
) -> dict[str, tuple[str, int]]:
    """Map Communication name -> (folder, uid) proven to hold its Message-ID on the server.

    Frappe core stores the UID of whichever folder it fetched a message from but never sets
    Communication.imap_folder, and UIDs are only unique per folder. So uid + folder is verified by
    Message-ID first; on mismatch or missing uid the Message-ID is looked up in every known folder and
    used only if found exactly once. Read-only on the server (EXAMINE, UID FETCH BODY.PEEK). With
    persist, corrections are saved and unresolved messages go to the Error Log; they are never touched.
    """
    located: dict[str, tuple[str, int]] = {}
    pending: list[dict[str, Any]] = []
    by_folder: dict[str, list[dict[str, Any]]] = {}
    for comm in comms:
        if int(comm.get("uid") or 0) > 0 and normalize_message_id(comm.get("message_id")):
            by_folder.setdefault(str(comm.get("imap_folder") or inbox), []).append(comm)
        else:
            pending.append(comm)

    for folder, rows in by_folder.items():
        on_server: dict[int, str] = {}
        if imap_examine(imap, folder):  # missing or empty folder: nothing to verify
            uids = sorted({int(c["uid"]) for c in rows})
            for i in range(0, len(uids), _FETCH_CHUNK):
                on_server.update(imap_fetch_message_ids(imap, ",".join(map(str, uids[i : i + _FETCH_CHUNK]))))
        for comm in rows:
            if on_server.get(int(comm["uid"])) == normalize_message_id(comm.get("message_id")):
                located[str(comm["name"])] = (folder, int(comm["uid"]))
                stats["verified"] = stats.get("verified", 0) + 1
            else:
                pending.append(comm)

    # Stalwart answers UID SEARCH HEADER Message-ID with nothing, so index each folder's Message-IDs instead.
    # ponytail: one FETCH of every Message-ID per folder per lookup; cache per UIDVALIDITY if folders get huge.
    hits: dict[str, list[tuple[str, int]]] = {}
    seen = {f.lower() for f in folders}
    for comm in pending:  # the folder we last moved it to, even if no longer configured
        stored = str(comm.get("imap_folder") or "").strip()
        if stored and stored.lower() not in seen:
            folders = [*folders, stored]
            seen.add(stored.lower())
    if any(normalize_message_id(c.get("message_id")) for c in pending):
        for folder in folders:
            if not imap_examine(imap, folder):  # missing or empty: nothing to index
                continue
            for uid, mid in imap_fetch_message_ids(imap, "1:*").items():
                hits.setdefault(mid, []).append((folder, uid))

    for comm in pending:
        name = str(comm["name"])
        mid = normalize_message_id(comm.get("message_id"))
        matches = hits.get(mid, []) if mid else []
        if len(matches) != 1:
            stats["unresolved"] = stats.get("unresolved", 0) + 1
            if persist:
                frappe.log_error(
                    title=f"IMAP message not found for {email_account} / {name}",
                    message=(
                        f"Message-ID <{mid}> matched {len(matches)} "
                        f"messages in {folders} (stored uid {comm.get('uid')} in "
                        f"'{comm.get('imap_folder') or inbox}'); skipped, nothing changed on the server."
                    ),
                )
            continue
        key = "corrected" if int(comm.get("uid") or 0) > 0 else "looked_up"
        stats[key] = stats.get(key, 0) + 1
        located[name] = matches[0]
        if persist:
            frappe.db.set_value(
                "Communication",
                name,
                {"imap_folder": matches[0][0], "uid": _stored_uid(matches[0][0], matches[0][1], inbox)},
                update_modified=False,
            )
    return located


def _stored_uid(folder: str, uid: int, inbox: str) -> int:
    """Communication.uid keeps only INBOX UIDs: Frappe core pulls INBOX from max(Communication.uid)+1,
    so a higher UID from another folder would hide new INBOX mail. Elsewhere 0 = look up by Message-ID."""
    return uid if folder.lower() == inbox.lower() else 0


def _move_communication(
    imap: Any,
    caps: set[str],
    email_account: str,
    comm: dict[str, Any],
    src_folder: str,
    target_folder: str,
    inbox: str,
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
    new_uid = _stored_uid(target_folder, new_uid or 0, inbox)
    mid = normalize_message_id(comm.get("message_id"))
    to_inbox = target_folder.lower() == inbox.lower()
    if to_inbox and not new_uid and mid and imap_examine(imap, target_folder):
        # No COPYUID: find the moved message by Message-ID, accepted only if unique in the target folder.
        found = [u for u, m in imap_fetch_message_ids(imap, "1:*").items() if m == mid]
        new_uid = found[0] if len(found) == 1 else 0
    if to_inbox and not new_uid:
        # Moved, but its new UID is unknown: the old UID now points at nothing (or another message).
        frappe.log_error(
            title=f"IMAP move without COPYUID for {email_account} / {comm['name']}",
            message=f"UID {uid} moved {src_folder} -> {target_folder}; new UID unknown, cleared locally.",
        )
    frappe.db.set_value(
        "Communication",
        str(comm["name"]),
        {"imap_folder": target_folder, "uid": new_uid},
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
    inbox = str(cfg.get("inbox_folder") or "INBOX")
    if not frappe.db.exists("Email Account", email_account):
        return {"moved": 0}
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        return {"moved": 0}

    from mailclient.mail._core.conversations import get_thread_communications

    comms = get_thread_communications(thread_id, email_account)
    target_folder = _target_folder_for_state(cfg, folder_state, split_category)
    candidates = _writeback_candidates(comms)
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
        entries = _list_folder_entries(imap)
        role = _STATE_ROLE.get(folder_state)
        if role:
            target_folder = resolve_special_folder(entries, role, target_folder)
        if not target_folder:
            frappe.log_error(
                title=f"IMAP triage sync skipped for {email_account} / {thread_id}",
                message=f"No IMAP folder for '{folder_state}' found on the server; configure it in Settings.",
            )
            return {"moved": 0}
        located = _locate_messages(
            imap,
            candidates,
            email_account=email_account,
            inbox=inbox,
            folders=_known_folders(ea_doc, cfg, entries),
            stats={},
            persist=True,
        )
        for comm in candidates:
            if str(comm["name"]) not in located:
                continue
            src_folder, uid = located[str(comm["name"])]
            if src_folder.lower() == target_folder.lower():
                continue
            if _move_communication(
                imap, caps, email_account, {**comm, "uid": uid}, src_folder, target_folder, inbox
            ):
                moved += 1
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
    candidates = _writeback_candidates(comms)
    if not candidates:
        return {"updated": 0}

    updated = 0
    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return {"updated": 0}
        imap = server.imap
        located = _locate_messages(
            imap,
            candidates,
            email_account=email_account,
            inbox=str(cfg.get("inbox_folder") or "INBOX"),
            folders=_known_folders(ea_doc, cfg, _list_folder_entries(imap)),
            stats={},
            persist=True,
        )
        for folder, uid in (located[str(c["name"])] for c in candidates if str(c["name"]) in located):
            if imap_update_flag(imap, uid=uid, folder=folder, flag=flag, add=add):
                updated += 1
            else:
                frappe.log_error(
                    title=f"IMAP flag sync failed for {email_account} / {thread_id}",
                    message=f"UID STORE {flag} add={add} on UID {uid} in {folder} was rejected.",
                )
        frappe.db.commit()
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
    inbox = str(cfg.get("inbox_folder") or "INBOX")
    if cfg.get("mode") != "full_with_splits" or not frappe.db.exists("Communication", comm_name):
        return {"moved": 0}
    ea_doc = frappe.get_doc("Email Account", email_account)
    if not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
        return {"moved": 0}

    comm = frappe.get_doc("Communication", comm_name)
    comm_row = {
        "name": comm_name,
        "uid": int(getattr(comm, "uid", 0) or 0),
        "imap_folder": getattr(comm, "imap_folder", None),
        "message_id": getattr(comm, "message_id", None),
    }

    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return {"moved": 0}
        imap = server.imap
        located = _locate_messages(
            imap,
            [comm_row],
            email_account=email_account,
            inbox=inbox,
            folders=_known_folders(ea_doc, cfg, _list_folder_entries(imap)),
            stats={},
            persist=True,
        )
        frappe.db.commit()
        if comm_name not in located:
            return {"moved": 0}
        src_folder, uid = located[comm_name]
        if src_folder.lower() == target_folder.lower() or not _move_communication(
            imap,
            _parse_capabilities(imap),
            email_account,
            {**comm_row, "uid": uid},
            src_folder,
            target_folder,
            inbox,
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


BACKFILL_BATCH_SIZE = 50


def _probe_account(
    ea_doc: Any, cfg: dict[str, Any], comms: list[dict[str, Any]], identity: dict[str, int]
) -> tuple[dict[str, str], dict[str, tuple[str, int]]] | None:
    """Read-only: LIST to resolve Archive/Trash/Snoozed and locate comms by Message-ID. None = unreachable."""
    # A failed probe must raise, not count towards Frappe's auto-disable of the incoming account.
    ea_doc.flags.validate_imap_pop_connection = True
    server = None
    try:
        server = ea_doc.get_incoming_server(in_receive=True)
        if not server or not getattr(server, "imap", None):
            return None
        entries = _list_folder_entries(server.imap)
        located = _locate_messages(
            server.imap,
            comms,
            email_account=str(getattr(ea_doc, "name", "")),
            inbox=str(cfg.get("inbox_folder") or "INBOX"),
            folders=_known_folders(ea_doc, cfg, entries),
            stats=identity,
            persist=False,
        )
    except Exception:
        return None
    finally:
        if server and getattr(server, "imap", None):
            with contextlib.suppress(Exception):
                server.imap.logout()
    targets = {
        state: resolve_special_folder(entries, role, str(cfg.get(role) or ""))
        for state, role in _STATE_ROLE.items()
    }
    return targets, located


def _group_comms_by_thread(
    comms: list[dict[str, Any]], threads: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Single-pass version of conversations.get_thread_communications for all threads of one account."""
    thread_ids = {str(t["thread_id"]) for t in threads}
    roots = {str(t["root_communication"]): str(t["thread_id"]) for t in threads if t.get("root_communication")}
    owner: dict[str, str] = {}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in comms:
        name = str(row["name"])
        msg_id = str(row.get("message_id") or "").strip().strip("<>")
        in_reply = str(row.get("in_reply_to") or "")
        tid = (
            roots.get(name)
            or (msg_id if msg_id in thread_ids else None)
            or owner.get(in_reply)
            or owner.get(in_reply.strip("<>"))
        )
        if not tid:
            continue
        owner[name] = tid
        if msg_id:
            owner[msg_id] = tid
        grouped.setdefault(tid, []).append(row)
    return grouped


def backfill_imap_state(
    email_account: str | None = None,
    dry_run: bool = True,
    limit: int | None = None,
) -> dict[str, Any]:
    """Replay folder state and read state that never reached IMAP (writeback was off before 2026-12-10).

    Plans one item per thread: a \\Seen store if any user has the thread read (Mail User Thread Flag,
    the UI's read state), and a move for received messages outside the folder of the thread's
    archived/trashed/snoozed state. Every message is first located on the server by Message-ID
    (see _locate_messages); "identity" counts verified/corrected/looked_up/unresolved and unresolved
    messages are never acted on. dry_run only counts (read-only LIST, EXAMINE, UID FETCH); a real
    run enqueues run_imap_backfill_batch jobs on the long queue. Safe to re-run: moved mail is skipped.
    """
    filters: dict[str, Any] = {"email_account": email_account} if email_account else {}
    threads = frappe.get_all(
        "Mail Thread State",
        filters=filters,
        fields=["thread_id", "email_account", "folder_state", "split_category", "root_communication"],
        order_by="last_message_at desc",
    )
    seen_threads = {str(t) for t in frappe.get_all("Mail User Thread Flag", filters={"seen": 1}, pluck="thread_id")}

    by_account: dict[str, list[dict[str, Any]]] = {}
    for t in threads:
        by_account.setdefault(str(t["email_account"]), []).append(t)

    report: dict[str, Any] = {"dry_run": bool(dry_run), "accounts": {}, "jobs": 0}
    budget = limit if limit and limit > 0 else None
    for acct, acct_threads in sorted(by_account.items()):
        stats: dict[str, Any] = {
            "threads": 0,
            "moves": {},
            "already_in_target": 0,
            "flags": 0,
            "lookup_by_message_id": 0,
            "identity": {},
            "skipped": {},
        }
        report["accounts"][acct] = stats
        skipped: dict[str, int] = stats["skipped"]
        candidates = [
            t for t in acct_threads if t["folder_state"] != "inbox" or str(t["thread_id"]) in seen_threads
        ]
        if not candidates:
            continue
        ea_doc = frappe.get_doc("Email Account", acct) if frappe.db.exists("Email Account", acct) else None
        if not ea_doc or not getattr(ea_doc, "use_imap", 0) or not getattr(ea_doc, "email_server", None):
            skipped["imap_disabled_threads"] = len(candidates)
            continue
        cfg = get_imap_sync_config(acct, check_access=False)
        comms = _group_comms_by_thread(
            frappe.get_all(
                "Communication",
                filters={"email_account": acct, "communication_medium": "Email"},
                fields=["name", "sent_or_received", "message_id", "in_reply_to", "uid", "imap_folder"],
                order_by="communication_date asc, creation asc",
            ),
            acct_threads,
        )
        # Sent mail is never fetched from IMAP by Frappe, so sent-only threads have nothing to act on.
        by_thread = {str(t["thread_id"]): _writeback_candidates(comms.get(str(t["thread_id"]), [])) for t in candidates}
        for tid, thread_comms in by_thread.items():
            received = [c for c in comms.get(tid, []) if c.get("sent_or_received") == "Received"]
            if len(thread_comms) < len(received):
                skipped["no_uid_no_message_id"] = skipped.get("no_uid_no_message_id", 0) + len(received) - len(thread_comms)
            stats["lookup_by_message_id"] += sum(1 for c in thread_comms if int(c.get("uid") or 0) <= 0)
        probe = _probe_account(ea_doc, cfg, [c for rows in by_thread.values() for c in rows], stats["identity"])
        if probe is None:
            skipped["imap_unreachable"] = sum(len(rows) for rows in by_thread.values())
            continue
        targets, located = probe

        items: list[dict[str, Any]] = []
        for t in candidates:
            if budget is not None and budget <= 0:
                break
            tid = str(t["thread_id"])
            state = str(t["folder_state"])
            found = [located[str(c["name"])] for c in by_thread[tid] if str(c["name"]) in located]
            item = {"thread_id": tid, "folder_state": state, "move": False, "mark_read": False}

            if state != "inbox" and found:
                target = targets.get(state, "")
                if not target:
                    key = f"no_target_folder:{state}"
                    skipped[key] = skipped.get(key, 0) + len(found)
                else:
                    pending = [f for f, _uid in found if f.lower() != target.lower()]
                    stats["already_in_target"] += len(found) - len(pending)
                    if pending:
                        stats["moves"][target] = stats["moves"].get(target, 0) + len(pending)
                        item["move"] = True

            if tid in seen_threads and found:
                stats["flags"] += len(found)
                item["mark_read"] = True

            if item["move"] or item["mark_read"]:
                items.append(item)
                if budget is not None:
                    budget -= 1

        stats["threads"] = len(items)
        if not dry_run:
            for i in range(0, len(items), BACKFILL_BATCH_SIZE):
                frappe.enqueue(
                    "mailclient.mail._core.imap_sync.run_imap_backfill_batch",
                    queue="long",
                    timeout=3600,
                    email_account=acct,
                    items=items[i : i + BACKFILL_BATCH_SIZE],
                )
                report["jobs"] += 1

    print(json.dumps(report, indent=2, sort_keys=True))
    return report


def run_imap_backfill_batch(*, email_account: str, items: list[dict[str, Any]]) -> dict[str, int]:
    """Flag first, then move, per thread, so the two never race on the same UID.

    Re-checks state at run time: a thread re-triaged or marked unread since planning is left to live writeback.
    """
    totals = {"moved": 0, "updated": 0}
    for item in items:
        tid = str(item["thread_id"])
        row = frappe.db.get_value(
            "Mail Thread State", tid, ["folder_state", "split_category"], as_dict=True
        )
        if not row:
            continue
        if item.get("mark_read") and frappe.db.exists("Mail User Thread Flag", {"thread_id": tid, "seen": 1}):
            totals["updated"] += run_imap_flag_sync(
                email_account=email_account, thread_id=tid, action="mark_read"
            )["updated"]
        if item.get("move") and row["folder_state"] == item["folder_state"]:
            totals["moved"] += run_imap_triage_sync(
                email_account=email_account,
                thread_id=tid,
                folder_state=row["folder_state"],
                split_category=row["split_category"] or "primary",
            )["moved"]
    return totals
