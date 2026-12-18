"""Pure RFC 3501 / RFC 6154 / RFC 6851 IMAP protocol parsing, matching, and writeback primitives."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from email.parser import BytesHeaderParser
from itertools import pairwise
from typing import Any, Literal, NamedTuple

from mailclient.mail._core.errors import ValidationError
from mailclient.mail._core.triage_policy import FolderState, SplitCategory

_log = logging.getLogger(__name__)

ImapSyncMode = Literal["flags_and_triage", "full_with_splits"]
SpecialFolderRole = Literal["archive_folder", "trash_folder", "snoozed_folder", "sent_folder", "junk_folder"]

SPECIAL_USE_FLAGS = frozenset(
    {"\\archive", "\\trash", "\\sent", "\\junk", "\\drafts", "\\all", "\\flagged"}
)


@dataclass(frozen=True)
class ImapFolderEntry:
    name: str
    delimiter: str
    flags: tuple[str, ...]
    special_use: str | None


class ImapWritebackError(RuntimeError):
    """An IMAP server rejected a writeback command (SELECT, COPY, STORE)."""


# Bare names the pre-autodetect config stored by default; they are only honored when the server has them.
LEGACY_DEFAULT_FOLDERS: dict[str, str] = {
    "archive_folder": "Archive",
    "trash_folder": "Trash",
    "snoozed_folder": "Snoozed",
}
_ROLE_SPECIAL_USE: dict[str, str] = {
    "archive_folder": "\\archive",
    "trash_folder": "\\trash",
    "sent_folder": "\\sent",
    "junk_folder": "\\junk",
}
_ROLE_NAMES: dict[str, tuple[str, ...]] = {
    "archive_folder": ("archive", "archiv", "archives"),
    "trash_folder": ("trash", "deleted items", "deleted messages", "papierkorb"),
    "snoozed_folder": ("snoozed",),
    "sent_folder": ("sent", "sent messages", "sent items", "gesendet", "gesendete elemente", "gesendete objekte", "send"),
    "junk_folder": ("junk", "spam", "junk email", "junk e-mail", "junk-mail", "werbung"),
}


def default_imap_sync_config() -> dict[str, Any]:
    return {
        "mode": "flags_and_triage",
        "inbox_folder": "INBOX",
        "archive_folder": "",
        "trash_folder": "",
        "snoozed_folder": "",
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


def _selectable(entries: list[ImapFolderEntry]) -> list[ImapFolderEntry]:
    return [
        e
        for e in entries
        if not ({f.lower() for f in e.flags} & {"\\noselect", "\\nonexistent"})
    ]


def resolve_special_folder(
    entries: list[ImapFolderEntry],
    role: SpecialFolderRole,
    configured: str = "",
) -> str:
    """Resolve a special folder against the server LIST (RFC 6154 SPECIAL-USE first, then name).

    Returns "" when no matching folder exists; a missing Snoozed folder is placed under the
    server's personal hierarchy (e.g. INBOX.Snoozed) so it can be created there.
    """
    selectable = _selectable(entries)
    by_lower = {e.name.lower(): e.name for e in selectable}
    wanted = configured.strip()
    if wanted.lower() in by_lower:
        return by_lower[wanted.lower()]
    if wanted and role in LEGACY_DEFAULT_FOLDERS and wanted != LEGACY_DEFAULT_FOLDERS[role]:
        return wanted

    special = _ROLE_SPECIAL_USE.get(role)
    if special:
        hit = next((e.name for e in selectable if e.special_use == special), "")
        if hit:
            return hit

    names = _ROLE_NAMES[role]
    candidates: list[tuple[int, int, str]] = []
    for e in selectable:
        parent, _, leaf = e.name.rpartition(e.delimiter) if e.delimiter else ("", "", e.name)
        if leaf.lower() in names and parent.lower() in ("", "inbox"):
            candidates.append((names.index(leaf.lower()), len(e.name), e.name))
    if candidates:
        return min(candidates)[2]

    if role != "snoozed_folder":
        return ""
    inbox = next((e for e in selectable if e.name.lower() == "inbox"), None)
    if inbox and inbox.delimiter:
        prefix = f"{inbox.name}{inbox.delimiter}".lower()
        if any(e.name.lower().startswith(prefix) for e in selectable):
            return f"{inbox.name}{inbox.delimiter}Snoozed"
    return "Snoozed"


def detect_special_folders(entries: list[ImapFolderEntry]) -> dict[str, Any]:
    selectable = _selectable(entries)
    delimiter = next((e.delimiter for e in selectable if e.delimiter), "/")
    inbox = next((e.name for e in selectable if e.name.lower() == "inbox"), "INBOX")
    return {
        "delimiter": delimiter,
        "folders": [e.name for e in selectable],
        "suggested": {
            "inbox_folder": inbox,
            "sent_folder": resolve_special_folder(entries, "sent_folder"),
            "junk_folder": resolve_special_folder(entries, "junk_folder"),
            "archive_folder": resolve_special_folder(entries, "archive_folder"),
            "trash_folder": resolve_special_folder(entries, "trash_folder"),
            "snoozed_folder": resolve_special_folder(entries, "snoozed_folder"),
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


def normalize_message_id(raw: Any) -> str:
    """Message-ID as Frappe stores it: no angle brackets, no folding whitespace."""
    return "".join(str(raw or "").split()).strip("<>")


def _uid_token(text: str) -> int | None:
    tokens = text.replace("(", " ").replace(")", " ").split()
    for key, val in pairwise(tokens):
        if key.upper() == "UID" and val.isdigit():
            return int(val)
    return None


class ImapFolderState(NamedTuple):
    """What a SELECT/EXAMINE reported. Equal UIDVALIDITY, UIDNEXT and EXISTS mean no message came or went."""

    exists: int
    uidvalidity: str | None
    uidnext: str | None


def _select_code(imap: Any, code: str) -> str | None:
    """The [CODE value] of the last SELECT/EXAMINE; imaplib flushes untagged responses on every select."""
    if not hasattr(imap, "response"):
        return None
    values = [decode_imap_bytes(v).strip() for v in imap.response(code)[1] or [] if v is not None]
    return values[-1] if values else None


def imap_examine(imap: Any, folder: str) -> ImapFolderState | None:
    """Read-only SELECT (EXAMINE); None if the folder can't be opened."""
    status, data = imap.select(quote_imap_mailbox(folder), readonly=True)
    if status != "OK":
        return None
    count = decode_imap_bytes((data or [b"0"])[0] or b"0").strip()
    return ImapFolderState(
        int(count) if count.isdigit() else 0, _select_code(imap, "UIDVALIDITY"), _select_code(imap, "UIDNEXT")
    )


def _select_for_write(imap: Any, folder: str, uidvalidity: str | None) -> bool:
    """SELECT read-write; False if refused or, when uidvalidity is known, if the folder's UIDs were renumbered."""
    status, _ = imap.select(quote_imap_mailbox(folder), readonly=False)
    return status == "OK" and (uidvalidity is None or _select_code(imap, "UIDVALIDITY") == uidvalidity)


def imap_fetch_message_ids(imap: Any, uid_set: str) -> dict[int, str] | None:
    """UID -> normalized Message-ID for uid_set in the selected folder, None if the server refused.
    BODY.PEEK never sets \\Seen."""
    status, data = imap.uid("FETCH", uid_set, "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    if status != "OK":
        return None
    return {
        uid: normalize_message_id(BytesHeaderParser().parsebytes(raw).get("Message-ID"))
        for uid, raw in fetch_literals(data)
    }


def fetch_literals(data: Any) -> list[tuple[int, bytes]]:
    items = list(data or [])
    out: list[tuple[int, bytes]] = []
    for idx, part in enumerate(items):
        if not isinstance(part, tuple) or len(part) < 2:
            continue
        nxt = items[idx + 1] if idx + 1 < len(items) else b""
        # Servers may send UID after the literal, in the trailing ")" chunk.
        uid = _uid_token(decode_imap_bytes(part[0])) or _uid_token(
            decode_imap_bytes(nxt) if isinstance(nxt, (bytes, str)) else ""
        )
        if uid is None:
            continue
        raw = part[1] if isinstance(part[1], bytes) else str(part[1]).encode()
        out.append((uid, raw))
    return out


def imap_ensure_folder(imap: Any, folder_name: str, existing: set[str] | None = None) -> None:
    clean = sanitize_folder_name(folder_name)
    if not clean or clean.upper() == "INBOX":
        return
    if existing is not None and any(item.lower() == clean.lower() for item in existing):
        return
    imap.create(quote_imap_mailbox(clean))


def _copyuid_lines(imap: Any) -> list[Any]:
    """COPYUID from the last UID COPY/MOVE, wherever imaplib filed it.

    imaplib drops the tagged OK text but files any [CODE data] of a tagged or untagged OK under CODE, without
    the "COPYUID" marker. RFC 6851 MOVE may also send it as an untagged OK, kept whole under "OK".
    """
    if not hasattr(imap, "response"):
        return []
    coded = [f"COPYUID {decode_imap_bytes(raw)}" for raw in imap.response("COPYUID")[1] or [] if raw is not None]
    return [*coded, *(imap.response("OK")[1] or [])]


def imap_move_uid(
    imap: Any,
    *,
    uid: int,
    source_folder: str,
    target_folder: str,
    supports_move: bool,
    supports_uidplus: bool = False,
    uidvalidity: str | None = None,
    before_write: Callable[[], object] = lambda: None,
) -> int | None:
    """Move one message; uidvalidity is the source's UIDVALIDITY when uid was located. before_write runs just
    before the first command that can change a message (MOVE or COPY).

    Raises ImapWritebackError when the move is refused or only partly done; a failed MOVE never falls back to
    COPY, since a server may have copied before answering NO.
    """
    src = sanitize_folder_name(source_folder, "INBOX")
    dst = sanitize_folder_name(target_folder)
    if not dst or src.lower() == dst.lower():
        return uid

    if not _select_for_write(imap, src, uidvalidity):
        raise ImapWritebackError(f"SELECT {src} failed or its UIDVALIDITY changed since UID {uid} was located.")

    imap_ensure_folder(imap, dst)
    quoted_dst = quote_imap_mailbox(dst)
    _copyuid_lines(imap)  # drop stale COPYUID codes so they can't be read as this move's

    before_write()
    if supports_move:
        move_status, move_data = imap.uid("MOVE", str(uid), quoted_dst)
        if move_status != "OK":
            raise ImapWritebackError(f"UID MOVE {uid} from {src} to {dst} failed ({move_status}).")
        return extract_copyuid_new_uid(list(move_data or []) + _copyuid_lines(imap), uid)

    copy_status, copy_data = imap.uid("COPY", str(uid), quoted_dst)
    if copy_status != "OK":
        raise ImapWritebackError(f"UID COPY {uid} from {src} to {dst} failed ({copy_status}).")
    new_uid = extract_copyuid_new_uid(list(copy_data or []) + _copyuid_lines(imap), uid)
    store_status, _ = imap.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
    if store_status != "OK":
        raise ImapWritebackError(f"UID STORE \\Deleted {uid} in {src} failed after COPY ({store_status}).")
    # Never plain EXPUNGE: it purges every \Deleted message in src, not just ours.
    if supports_uidplus:
        expunge_status, _ = imap.uid("EXPUNGE", str(uid))  # RFC 4315: removes only this UID
        if expunge_status != "OK":
            raise ImapWritebackError(f"UID EXPUNGE {uid} in {src} failed after COPY ({expunge_status}).")
    else:
        # SEARCH DELETED + EXPUNGE would race other clients; leave it flagged for the user's client to purge.
        _log.warning("No UIDPLUS: UID %s left flagged \\Deleted in %s after COPY to %s.", uid, src, dst)
    return new_uid


def imap_update_flag(
    imap: Any,
    *,
    uid: int,
    folder: str,
    flag: str,
    add: bool,
    uidvalidity: str | None = None,
    before_write: Callable[[], object] = lambda: None,
) -> bool:
    if not _select_for_write(imap, sanitize_folder_name(folder, "INBOX"), uidvalidity):
        return False
    before_write()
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
    # Writeback is always on: legacy "off" and unknown values fall back to flags_and_triage.
    return "full_with_splits" if raw == "full_with_splits" else "flags_and_triage"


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
        "archive_folder": sanitize_folder_name(raw.get("archive_folder"), ""),
        "trash_folder": sanitize_folder_name(raw.get("trash_folder"), ""),
        "snoozed_folder": sanitize_folder_name(raw.get("snoozed_folder"), ""),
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
