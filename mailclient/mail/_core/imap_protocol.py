"""Pure RFC 3501 / RFC 6154 / RFC 6851 IMAP protocol parsing, matching, and writeback primitives."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from mailclient.mail._core.errors import ValidationError
from mailclient.mail._core.triage_policy import FolderState, SplitCategory

ImapSyncMode = Literal["off", "flags_and_triage", "full_with_splits"]

SPECIAL_USE_FLAGS = frozenset(
    {"\\archive", "\\trash", "\\sent", "\\junk", "\\drafts", "\\all", "\\flagged"}
)


@dataclass(frozen=True)
class ImapFolderEntry:
    name: str
    delimiter: str
    flags: tuple[str, ...]
    special_use: str | None


def default_imap_sync_config() -> dict[str, Any]:
    return {
        "mode": "off",
        "inbox_folder": "INBOX",
        "archive_folder": "Archive",
        "trash_folder": "Trash",
        "snoozed_folder": "Snoozed",
        "split_folders": {
            "updates": "",
            "forums": "",
            "promotions": "",
        },
        "custom_split_rules": [],
        "delimiter": "/",
        "last_synced_folders": [],
    }


def decode_imap_bytes(raw: str | bytes) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def sanitize_folder_name(raw: Any, default: str = "") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    if "\r" in text or "\n" in text or "\x00" in text:
        raise ValidationError("IMAP folder name must not contain control characters.")
    if len(text) > 120:
        raise ValidationError("IMAP folder name exceeds 120 characters.")
    return text


def quote_imap_mailbox(name: str) -> str:
    clean = sanitize_folder_name(name)
    if not clean:
        raise ValidationError("IMAP mailbox name cannot be empty.")
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def parse_imap_list_line(raw_line: str | bytes) -> ImapFolderEntry | None:
    """Parse one RFC 3501 / RFC 6154 LIST response line without regex."""
    line = decode_imap_bytes(raw_line).strip()
    if not line.startswith("("):
        return None
    close_paren = line.find(")")
    if close_paren < 0:
        return None

    flags_raw = line[1:close_paren].strip()
    flags = tuple(tok for tok in flags_raw.split() if tok)
    special_use: str | None = None
    for flag in flags:
        low = flag.lower()
        if low in SPECIAL_USE_FLAGS:
            special_use = low
            break

    rest = line[close_paren + 1 :].lstrip()
    if not rest:
        return None

    delimiter = "/"
    if rest.upper().startswith("NIL"):
        delimiter = ""
        rest = rest[3:].lstrip()
    elif rest.startswith('"'):
        idx = 1
        delim_chars: list[str] = []
        while idx < len(rest):
            ch = rest[idx]
            if ch == "\\" and idx + 1 < len(rest):
                delim_chars.append(rest[idx + 1])
                idx += 2
                continue
            if ch == '"':
                idx += 1
                break
            delim_chars.append(ch)
            idx += 1
        delimiter = "".join(delim_chars)
        rest = rest[idx:].lstrip()
    else:
        space_idx = rest.find(" ")
        if space_idx < 0:
            return None
        delimiter = rest[:space_idx]
        rest = rest[space_idx + 1 :].lstrip()

    if not rest:
        return None

    if rest.startswith('"') and rest.endswith('"') and len(rest) >= 2:
        inner = rest[1:-1]
        chars: list[str] = []
        pos = 0
        while pos < len(inner):
            ch = inner[pos]
            if ch == "\\" and pos + 1 < len(inner):
                chars.append(inner[pos + 1])
                pos += 2
                continue
            chars.append(ch)
            pos += 1
        name = "".join(chars)
    else:
        name = rest.strip()

    if not name:
        return None
    return ImapFolderEntry(name=name, delimiter=delimiter or "/", flags=flags, special_use=special_use)


def detect_special_folders(entries: list[ImapFolderEntry]) -> dict[str, Any]:
    selectable: list[ImapFolderEntry] = []
    for entry in entries:
        lower_flags = {f.lower() for f in entry.flags}
        if "\\noselect" in lower_flags or "\\nonexistent" in lower_flags:
            continue
        selectable.append(entry)

    delimiter = next((e.delimiter for e in selectable if e.delimiter), "/")
    folder_names = [e.name for e in selectable]

    inbox = next((e.name for e in selectable if e.name.lower() == "inbox"), "INBOX")

    archive = next((e.name for e in selectable if e.special_use == "\\archive"), "")
    if not archive:
        archive = next(
            (
                e.name
                for e in selectable
                if e.name.lower() in ("archive", "archiv", "inbox/archive", "inbox.archive", "[gmail]/all mail")
            ),
            "Archive",
        )

    trash = next((e.name for e in selectable if e.special_use == "\\trash"), "")
    if not trash:
        trash = next(
            (
                e.name
                for e in selectable
                if e.name.lower()
                in ("trash", "deleted items", "deleted messages", "papierkorb", "inbox/trash", "[gmail]/trash")
            ),
            "Trash",
        )

    snoozed = next(
        (
            e.name
            for e in selectable
            if e.name.lower() in ("snoozed", "inbox/snoozed", "inbox.snoozed")
        ),
        "Snoozed",
    )

    return {
        "delimiter": delimiter,
        "folders": folder_names,
        "suggested": {
            "inbox_folder": inbox,
            "archive_folder": archive,
            "trash_folder": trash,
            "snoozed_folder": snoozed,
        },
    }


def extract_copyuid_new_uid(response_lines: list[Any], old_uid: int) -> int | None:
    """Extract mapped destination UID from RFC 4315 [COPYUID uidvalidity src dst]."""
    for raw in response_lines:
        if raw is None:
            continue
        text = decode_imap_bytes(raw)
        marker = "COPYUID "
        idx = text.upper().find(marker)
        if idx < 0:
            continue
        bracket_end = text.find("]", idx)
        segment = text[idx + len(marker) : bracket_end if bracket_end > idx else len(text)].strip()
        parts = segment.split()
        if len(parts) < 3:
            continue
        src_tokens = parts[1].split(",")
        dst_tokens = parts[2].split(",")
        if len(src_tokens) == len(dst_tokens):
            for src_tok, dst_tok in zip(src_tokens, dst_tokens, strict=True):
                if src_tok.isdigit() and dst_tok.isdigit() and int(src_tok) == old_uid:
                    return int(dst_tok)
        if len(dst_tokens) == 1 and dst_tokens[0].isdigit():
            return int(dst_tokens[0])
    return None


def imap_ensure_folder(imap: Any, folder_name: str, existing: set[str] | None = None) -> None:
    clean = sanitize_folder_name(folder_name)
    if not clean or clean.upper() == "INBOX":
        return
    if existing is not None and any(item.lower() == clean.lower() for item in existing):
        return
    imap.create(quote_imap_mailbox(clean))


def imap_move_uid(
    imap: Any,
    *,
    uid: int,
    source_folder: str,
    target_folder: str,
    supports_move: bool,
) -> int | None:
    src = sanitize_folder_name(source_folder, "INBOX")
    dst = sanitize_folder_name(target_folder)
    if not dst or src.lower() == dst.lower():
        return uid

    status, _ = imap.select(quote_imap_mailbox(src), readonly=False)
    if status != "OK":
        return None

    imap_ensure_folder(imap, dst)
    quoted_dst = quote_imap_mailbox(dst)

    if supports_move:
        move_status, move_data = imap.uid("MOVE", str(uid), quoted_dst)
        if move_status == "OK":
            untagged = imap.response("COPYUID")[1] if hasattr(imap, "response") else []
            return extract_copyuid_new_uid(list(move_data or []) + list(untagged or []), uid)

    copy_status, copy_data = imap.uid("COPY", str(uid), quoted_dst)
    if copy_status != "OK":
        return None
    untagged_copy = imap.response("COPYUID")[1] if hasattr(imap, "response") else []
    new_uid = extract_copyuid_new_uid(list(copy_data or []) + list(untagged_copy or []), uid)
    imap.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
    imap.expunge()
    return new_uid


def imap_update_flag(
    imap: Any,
    *,
    uid: int,
    folder: str,
    flag: str,
    add: bool,
) -> bool:
    clean_folder = sanitize_folder_name(folder, "INBOX")
    status, _ = imap.select(quote_imap_mailbox(clean_folder), readonly=False)
    if status != "OK":
        return False
    cmd = "+FLAGS.SILENT" if add else "-FLAGS.SILENT"
    store_status, _ = imap.uid("STORE", str(uid), cmd, f"({flag})")
    return bool(store_status == "OK")


def sanitize_custom_rules(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        folder = sanitize_folder_name(item.get("imap_folder") or item.get("imapFolder") or "")
        if not rule_id or not name or not folder:
            continue
        senders = [str(s).strip() for s in (item.get("senders") or []) if str(s).strip()]
        keywords = [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()]
        out.append(
            {
                "id": rule_id,
                "name": name[:40],
                "imap_folder": folder,
                "enabled": bool(item.get("enabled", True)),
                "senders": senders,
                "keywords": keywords,
                "unread_only": bool(item.get("unread_only", item.get("unreadOnly", False))),
            }
        )
    return out


def _parse_sync_mode(raw: Any) -> ImapSyncMode:
    text = str(raw or "off")
    if text == "flags_and_triage":
        return "flags_and_triage"
    if text == "full_with_splits":
        return "full_with_splits"
    return "off"


def sanitize_imap_sync_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_imap_sync_config()
    if not isinstance(raw, dict):
        return base
    mode: ImapSyncMode = _parse_sync_mode(raw.get("mode"))
    raw_splits_val = raw.get("split_folders")
    raw_splits: dict[str, Any] = raw_splits_val if isinstance(raw_splits_val, dict) else {}
    raw_last = raw.get("last_synced_folders")
    last_folders = (
        [sanitize_folder_name(f) for f in raw_last if str(f or "").strip()]
        if isinstance(raw_last, list)
        else []
    )
    return {
        "mode": mode,
        "inbox_folder": sanitize_folder_name(raw.get("inbox_folder"), "INBOX"),
        "archive_folder": sanitize_folder_name(raw.get("archive_folder"), "Archive"),
        "trash_folder": sanitize_folder_name(raw.get("trash_folder"), "Trash"),
        "snoozed_folder": sanitize_folder_name(raw.get("snoozed_folder"), "Snoozed"),
        "split_folders": {
            "updates": sanitize_folder_name(raw_splits.get("updates"), ""),
            "forums": sanitize_folder_name(raw_splits.get("forums"), ""),
            "promotions": sanitize_folder_name(raw_splits.get("promotions"), ""),
        },
        "custom_split_rules": sanitize_custom_rules(raw.get("custom_split_rules")),
        "delimiter": str(raw.get("delimiter") or "/")[:4] or "/",
        "last_synced_folders": last_folders[:200],
    }


def match_inbound_split_folder(
    config: dict[str, Any],
    *,
    subject: str,
    sender: str,
    snippet: str,
    split_category: SplitCategory,
    seen: bool = False,
) -> str | None:
    """Return destination IMAP folder when mode == full_with_splits and a split rule matches."""
    if config.get("mode") != "full_with_splits":
        return None

    sender_low = sender.lower()
    text_low = f"{subject} {snippet}".lower()

    for rule in config.get("custom_split_rules") or []:
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        target = str(rule.get("imap_folder") or "").strip()
        if not target:
            continue
        if rule.get("unread_only") and seen:
            continue
        senders = [str(s).lower() for s in (rule.get("senders") or []) if str(s).strip()]
        keywords = [str(k).lower() for k in (rule.get("keywords") or []) if str(k).strip()]
        if not senders and not keywords and not rule.get("unread_only"):
            continue
        if senders and not any(pat in sender_low for pat in senders):
            continue
        if keywords and not any(kw in text_low for kw in keywords):
            continue
        return target

    split_folders = config.get("split_folders")
    if isinstance(split_folders, dict) and split_category in ("updates", "forums", "promotions"):
        mapped = str(split_folders.get(split_category) or "").strip()
        if mapped:
            return mapped
    return None


def resolve_inbound_folder_mapping(
    config: dict[str, Any],
    *,
    imap_folder: str,
) -> tuple[FolderState | None, SplitCategory | None]:
    """Map an inbound Communication's IMAP folder back to Frappe Mail state."""
    clean = imap_folder.strip().lower()
    if not clean or clean == str(config.get("inbox_folder") or "INBOX").strip().lower():
        return None, None
    if clean == str(config.get("archive_folder") or "").strip().lower():
        return "archived", None
    if clean == str(config.get("trash_folder") or "").strip().lower():
        return "trashed", None
    if clean == str(config.get("snoozed_folder") or "").strip().lower():
        return "snoozed", None

    split_folders = config.get("split_folders")
    if isinstance(split_folders, dict):
        split_pairs: tuple[tuple[str, SplitCategory], ...] = (
            ("updates", "updates"),
            ("forums", "forums"),
            ("promotions", "promotions"),
        )
        for key, cat in split_pairs:
            target = str(split_folders.get(key) or "").strip().lower()
            if target and clean == target:
                return "inbox", cat
    return None, None
