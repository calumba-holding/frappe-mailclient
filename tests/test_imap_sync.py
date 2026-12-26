"""Unit tests for Stalwart / RFC 6154 / RFC 6851 IMAP folder & flag sync."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from mailclient.mail._core.errors import ValidationError
from mailclient.mail._core.imap_protocol import (
    ImapFolderEntry,
    ImapWritebackError,
    detect_special_folders,
    extract_copyuid_new_uid,
    imap_move_uid,
    imap_update_flag,
    match_inbound_split_folder,
    parse_imap_list_line,
    quote_imap_mailbox,
    resolve_inbound_folder_mapping,
    resolve_special_folder,
    sanitize_imap_sync_config,
)


class FakeImapClient:
    def __init__(self, *, copyuid_value: int = 901, fail: str = "") -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.copyuid_value = copyuid_value
        self.fail = fail
        self._responses: dict[str, list[bytes]] = {}

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.calls.append(("SELECT", mailbox, readonly))
        if self.fail == "SELECT":
            return "NO", [b"No such mailbox"]
        return "OK", [b"1"]

    def create(self, mailbox: str) -> tuple[str, list[bytes]]:
        self.calls.append(("CREATE", mailbox))
        return "OK", [b"Created"]

    def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]:
        self.calls.append(("UID", command, *args))
        if command == self.fail:
            return "NO", [b"Rejected"]
        if command in ("MOVE", "COPY"):
            # Like imaplib: the tagged "OK [COPYUID 12345 old new]" text is dropped, its code data filed
            # under "COPYUID" without the marker, and UID MOVE/COPY return the absent FETCH data [None].
            self._responses["COPYUID"] = [f"12345 {args[0]} {self.copyuid_value}".encode()]
            return "OK", [None]
        return "OK", [b"Done"]

    def expunge(self) -> tuple[str, list[bytes]]:
        raise AssertionError("plain EXPUNGE purges every \\Deleted message in the folder")

    def response(self, code: str) -> tuple[str, list[Any]]:
        return code, self._responses.pop(code, [None])


def test_parse_stalwart_special_use_list_and_detect() -> None:
    lines = [
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasNoChildren \\Archive) "/" "Archive"',
        b'(\\HasNoChildren \\Trash) "/" "Deleted Items"',
        b'(\\HasNoChildren \\Sent) "/" "Sent"',
        b'(\\Noselect \\HasChildren) "/" "Virtual"',
        b'(\\HasNoChildren) "/" "Rechnungen"',
    ]
    entries = [e for e in (parse_imap_list_line(line) for line in lines) if e is not None]
    detected = detect_special_folders(entries)
    assert detected["delimiter"] == "/"
    assert "Virtual" not in detected["folders"]
    assert "Rechnungen" in detected["folders"]
    assert detected["suggested"]["inbox_folder"] == "INBOX"
    assert detected["suggested"]["archive_folder"] == "Archive"
    assert detected["suggested"]["trash_folder"] == "Deleted Items"
    assert detected["suggested"]["snoozed_folder"] == "Snoozed"


def test_imap_move_uses_rfc6851_move_when_supported() -> None:
    imap = FakeImapClient(copyuid_value=777)
    new_uid = imap_move_uid(
        imap,
        uid=42,
        source_folder="INBOX",
        target_folder="Archive",
        supports_move=True,
    )
    assert new_uid == 777
    assert ("SELECT", '"INBOX"', False) in imap.calls
    assert ("CREATE", '"Archive"') in imap.calls
    assert ("UID", "MOVE", "42", '"Archive"') in imap.calls


def test_imap_move_without_uidplus_copies_and_flags_but_never_expunges() -> None:
    imap = FakeImapClient(copyuid_value=888)
    new_uid = imap_move_uid(
        imap,
        uid=55,
        source_folder="INBOX",
        target_folder="Snoozed",
        supports_move=False,
    )
    assert new_uid == 888
    assert ("UID", "COPY", "55", '"Snoozed"') in imap.calls
    assert ("UID", "STORE", "55", "+FLAGS.SILENT", "(\\Deleted)") in imap.calls
    assert not [c for c in imap.calls if "EXPUNGE" in c]  # left \Deleted for the user's client to purge


def test_imap_move_reads_copyuid_from_untagged_ok() -> None:
    class ImaplibStyleMove(FakeImapClient):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            self.calls.append(("UID", command, *args))
            self._responses["OK"] = [b"[UIDVALIDITY 9] ok", f"[COPYUID 9 {args[0]} 14] Moved".encode()]
            return "OK", [None]  # imaplib returns untagged FETCH data for MOVE, not the tagged text

    assert imap_move_uid(ImaplibStyleMove(), uid=31, source_folder="INBOX", target_folder="Archive", supports_move=True) == 14


def test_imap_flag_update_and_copyuid_parser() -> None:
    imap = FakeImapClient()
    assert imap_update_flag(imap, uid=19, folder="INBOX", flag="\\Seen", add=True) is True
    assert imap_update_flag(imap, uid=19, folder="INBOX", flag="\\Flagged", add=False) is True
    assert ("UID", "STORE", "19", "+FLAGS.SILENT", "(\\Seen)") in imap.calls
    assert ("UID", "STORE", "19", "-FLAGS.SILENT", "(\\Flagged)") in imap.calls
    assert extract_copyuid_new_uid([b"[COPYUID 1 10,11 20,21] OK"], 11) == 21


def test_split_folder_matching_and_inbound_reverse_mapping() -> None:
    cfg = sanitize_imap_sync_config(
        {
            "mode": "full_with_splits",
            "archive_folder": "Archive",
            "trash_folder": "Trash",
            "snoozed_folder": "Snoozed",
            "split_folders": {"updates": "Updates", "forums": "", "promotions": "News"},
            "custom_split_rules": [
                {
                    "id": "sp_inv",
                    "name": "Rechnungen",
                    "imap_folder": "Rechnungen",
                    "enabled": True,
                    "senders": ["billing@"],
                    "keywords": ["rechnung", "invoice"],
                }
            ],
        }
    )

    assert (
        match_inbound_split_folder(
            cfg,
            subject="Rechnung #42",
            sender="billing@vendor.example",
            snippet="Bitte zahlen",
            split_category="primary",
        )
        == "Rechnungen"
    )
    assert (
        match_inbound_split_folder(
            cfg,
            subject="Build ok",
            sender="noreply@github.example",
            snippet="CI green",
            split_category="updates",
        )
        == "Updates"
    )

    flags_only = {**cfg, "mode": "flags_and_triage"}
    assert (
        match_inbound_split_folder(
            flags_only,
            subject="Rechnung #42",
            sender="billing@vendor.example",
            snippet="",
            split_category="updates",
        )
        is None
    )

    assert resolve_inbound_folder_mapping(cfg, imap_folder="Archive") == ("archived", None)
    assert resolve_inbound_folder_mapping(cfg, imap_folder="Trash") == ("trashed", None)
    assert resolve_inbound_folder_mapping(cfg, imap_folder="Snoozed") == ("snoozed", None)
    assert resolve_inbound_folder_mapping(cfg, imap_folder="Updates") == ("inbox", "updates")
    assert resolve_inbound_folder_mapping(cfg, imap_folder="INBOX") == (None, None)


def test_quote_imap_mailbox_rejects_control_chars() -> None:
    assert quote_imap_mailbox('My "Folder"') == '"My \\"Folder\\""'
    with pytest.raises(ValidationError):
        quote_imap_mailbox("INBOX\r\nLOGOUT")


def _entries(*lines: bytes) -> list[ImapFolderEntry]:
    return [e for e in (parse_imap_list_line(line) for line in lines) if e is not None]


def test_resolve_folders_on_inbox_prefixed_dot_delimiter_server() -> None:
    entries = _entries(
        b'(\\HasChildren) "." "INBOX"',
        b'(\\HasNoChildren) "." "INBOX.Archive"',
        b'(\\HasNoChildren) "." "INBOX.Trash"',
        b'(\\HasNoChildren) "." "INBOX.Sent"',
    )
    assert resolve_special_folder(entries, "archive_folder") == "INBOX.Archive"
    assert resolve_special_folder(entries, "trash_folder") == "INBOX.Trash"
    assert resolve_special_folder(entries, "snoozed_folder") == "INBOX.Snoozed"
    # Legacy stored bare defaults must not create a wrong top-level folder.
    assert resolve_special_folder(entries, "archive_folder", "Archive") == "INBOX.Archive"
    assert resolve_special_folder(entries, "trash_folder", "Trash") == "INBOX.Trash"
    assert detect_special_folders(entries)["suggested"]["archive_folder"] == "INBOX.Archive"


def test_resolve_prefers_exact_archive_over_localized_archiv() -> None:
    entries = _entries(
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasChildren) "/" "Archiv"',
        b'(\\HasNoChildren) "/" "Archiv/Anna"',
        b'(\\HasNoChildren) "/" "Archive"',
        b'(\\HasNoChildren \\Trash) "/" "Deleted Items"',
    )
    assert resolve_special_folder(entries, "archive_folder") == "Archive"
    assert resolve_special_folder(entries, "trash_folder") == "Deleted Items"
    assert resolve_special_folder(entries, "snoozed_folder") == "Snoozed"
    # Explicit saved config always wins.
    assert resolve_special_folder(entries, "archive_folder", "Archiv") == "Archiv"
    assert resolve_special_folder(entries, "archive_folder", "archive") == "Archive"


def test_resolve_returns_empty_when_server_has_no_archive() -> None:
    entries = _entries(b'(\\HasNoChildren) "/" "INBOX"')
    assert resolve_special_folder(entries, "archive_folder") == ""
    assert resolve_special_folder(entries, "archive_folder", "Archive") == ""


def test_legacy_off_mode_is_coerced_to_writeback_on() -> None:
    assert sanitize_imap_sync_config({"mode": "off"})["mode"] == "flags_and_triage"
    assert sanitize_imap_sync_config(None)["mode"] == "flags_and_triage"
    saved = {"mode": "flags_and_triage", "archive_folder": "Archive", "trash_folder": "Deleted Items"}
    cfg = sanitize_imap_sync_config(saved)
    assert (cfg["mode"], cfg["archive_folder"], cfg["trash_folder"]) == (
        "flags_and_triage",
        "Archive",
        "Deleted Items",
    )
    assert sanitize_imap_sync_config({"mode": "full_with_splits"})["mode"] == "full_with_splits"


def test_imap_move_failures_raise_and_uidplus_uses_uid_expunge() -> None:
    for step in ("SELECT", "COPY", "STORE"):
        with pytest.raises(ImapWritebackError):
            imap_move_uid(
                FakeImapClient(fail=step),
                uid=5,
                source_folder="INBOX",
                target_folder="Archive",
                supports_move=False,
            )
    imap = FakeImapClient()
    imap_move_uid(
        imap, uid=5, source_folder="INBOX", target_folder="Archive", supports_move=False, supports_uidplus=True
    )
    assert ("UID", "EXPUNGE", "5") in imap.calls


@pytest.fixture
def sync_mod(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, list[Any]]]:
    log: dict[str, list[Any]] = {"enqueue": [], "errors": [], "set_value": []}
    fake: Any = types.ModuleType("frappe")

    class FakeDB:
        def get_value(self, *_args: Any, **_kwargs: Any) -> None:
            return None  # no saved config row

        def set_value(self, *args: Any, **_kwargs: Any) -> None:
            log["set_value"].append(args)

    fake.db = FakeDB()
    fake.enqueue = lambda method, **kw: log["enqueue"].append((method, kw))
    fake.log_error = lambda **kw: log["errors"].append(kw)
    monkeypatch.setitem(sys.modules, "frappe", fake)
    sys.modules.pop("mailclient.mail._core.imap_sync", None)
    import mailclient.mail._core.imap_sync as mod

    monkeypatch.setattr(mod, "frappe", fake)
    return mod, log


def test_unconfigured_account_enqueues_triage_and_flag_sync(sync_mod: tuple[Any, dict[str, list[Any]]]) -> None:
    mod, log = sync_mod
    assert mod.get_imap_sync_config("Acct", check_access=False)["mode"] == "flags_and_triage"
    mod.enqueue_imap_triage_sync(
        email_account="Acct", thread_id="T1", folder_state="archived", split_category="primary"
    )
    mod.enqueue_imap_flag_sync(email_account="Acct", thread_id="T1", action="mark_read")
    methods = [m for m, _ in log["enqueue"]]
    assert methods == [
        "mailclient.mail._core.imap_sync.run_imap_triage_sync",
        "mailclient.mail._core.imap_sync.run_imap_flag_sync",
    ]


def test_move_failure_and_missing_copyuid_write_error_log(sync_mod: tuple[Any, dict[str, list[Any]]]) -> None:
    mod, log = sync_mod
    comm = {"name": "COMM-1", "uid": 7}
    assert mod._move_communication(FakeImapClient(fail="COPY"), set(), "Acct", comm, "INBOX", "Archive", "INBOX") is False
    assert len(log["errors"]) == 1 and not log["set_value"]

    class NoUidPlusImap(FakeImapClient):
        def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]:
            self.calls.append(("UID", command, *args))
            return "OK", [b"Done"]

    assert mod._move_communication(NoUidPlusImap(), set(), "Acct", comm, "Archive", "INBOX", "INBOX") is True
    assert len(log["errors"]) == 2
    assert log["set_value"][-1][2] == {"imap_folder": "INBOX", "uid": 0}


class FakeServerImap:
    """IMAP server with real per-folder UIDs: {folder: {uid: message_id}}. UIDs are never reused, SELECT
    reports UIDVALIDITY and UIDNEXT, and UID EXPUNGE removes only messages flagged \\Deleted."""

    capabilities = ("IMAP4REV1", "AUTH=PLAIN")  # imaplib's pre-login list: must never be trusted

    def __init__(self, boxes: dict[str, dict[int, str]], caps: bytes = b"IMAP4rev1", copyuid: bool = True) -> None:
        self.boxes = boxes
        self.caps = caps
        self.copyuid = copyuid
        self.codes: dict[str, list[bytes]] = {}
        self.selected = ""
        self.calls: list[tuple[Any, ...]] = []
        self.uidvalidity = b"1"
        self.uidnext: dict[str, int] = {}
        self.deleted: set[tuple[str, int]] = set()

    def _next_uid(self, folder: str) -> int:
        return self.uidnext.setdefault(folder, max(self.boxes[folder], default=100) + 1)

    def deliver(self, folder: str, message_id: str) -> None:
        """Another client appends a message."""
        uid = self._next_uid(folder)
        self.uidnext[folder] = uid + 1
        self.boxes[folder][uid] = message_id

    def capability(self) -> tuple[str, list[bytes]]:
        self.calls.append(("CAPABILITY",))
        return "OK", [self.caps]

    def list(self, *_args: Any) -> tuple[str, list[bytes]]:
        self.calls.append(("LIST",))
        flags = {"Archive": "\\Archive ", "Trash": "\\Trash ", "Deleted Items": "\\Trash "}
        return "OK", [f'({flags.get(b, "")}\\HasNoChildren) "/" "{b}"'.encode() for b in self.boxes]

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.calls.append(("SELECT", mailbox, readonly))
        name = mailbox.strip('"')
        if name not in self.boxes:
            return "NO", [b"No such mailbox"]
        self.selected = name
        self.codes = {"UIDVALIDITY": [self.uidvalidity], "UIDNEXT": [str(self._next_uid(name)).encode()]}
        return "OK", [str(len(self.boxes[name])).encode()]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        self.calls.append(("UID", command, *args))
        box = self.boxes[self.selected]
        if command == "FETCH":
            wanted = sorted(box) if args[0] == "1:*" else [int(u) for u in args[0].split(",")]
            data: list[Any] = []
            for seq, uid in enumerate(wanted, 1):
                if uid in box:
                    header = f"Message-ID: <{box[uid]}>\r\n\r\n".encode()
                    data += [(f"{seq} (UID {uid} BODY[HEADER.FIELDS (MESSAGE-ID)] {{{len(header)}}}".encode(), header), b")"]
            return "OK", data
        if command in ("COPY", "MOVE"):
            name = args[1].strip('"')
            new_uid = self._next_uid(name)
            self.uidnext[name] = new_uid + 1
            self.boxes[name][new_uid] = box.pop(int(args[0])) if command == "MOVE" else box[int(args[0])]
            if self.copyuid:  # tagged OK [COPYUID ...], as imaplib files it
                self.codes["COPYUID"] = [f"9 {args[0]} {new_uid}".encode()]
        if command == "STORE" and args[1:] == ("+FLAGS.SILENT", "(\\Deleted)"):
            self.deleted.add((self.selected, int(args[0])))
        if command == "EXPUNGE" and (self.selected, int(args[0])) in self.deleted:
            box.pop(int(args[0]), None)
        return "OK", [None]

    def response(self, code: str) -> tuple[str, list[Any]]:
        return code, self.codes.pop(code, [None])

    def logout(self) -> None:
        self.calls.append(("LOGOUT",))

    def writes(self) -> list[tuple[Any, ...]]:
        return [
            c for c in self.calls
            if (c[0] == "UID" and c[1] not in ("FETCH", "SEARCH")) or (c[0] == "SELECT" and not c[2])
            or c[0] == "CREATE"
        ]

    def create(self, mailbox: str) -> tuple[str, list[bytes]]:
        self.calls.append(("CREATE", mailbox))
        return "OK", [b"Created"]

    def expunge(self) -> tuple[str, list[bytes]]:
        raise AssertionError("plain EXPUNGE purges every \\Deleted message in the folder")


def _communications(rows: list[dict[str, Any]]) -> Any:
    """frappe.get_all over Communication rows, honoring the name filter, fields and as_list."""

    def get_all(_doctype: str, filters: Any = None, fields: Any = None, as_list: bool = False, **_kw: Any) -> Any:
        names = (filters or {}).get("name")
        out = [r for r in rows if not names or r["name"] in names[1]]
        out = [{f: r.get(f) for f in fields} if fields else dict(r) for r in out]
        return [tuple(r.values()) for r in out] if as_list else out

    return get_all


class FakeAccount:
    def __init__(self, imap: Any, folders: tuple[str, ...], use_imap: int = 1) -> None:
        self.use_imap = use_imap
        self.email_server = "imap.example"
        self.imap_folder = [types.SimpleNamespace(folder_name=f) for f in folders]
        self.flags = types.SimpleNamespace(validate_imap_pop_connection=False)
        self._imap = imap

    def get_incoming_server(self, in_receive: bool = False) -> Any:
        return types.SimpleNamespace(imap=self._imap)


@pytest.fixture
def backfill_env(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any]]:
    imap = FakeServerImap({"INBOX": {11: "T-ARCH", 14: "T-READ", 16: "T-UNREAD"}, "Archive": {12: "m2"},
                           "Trash": {7: "T-TRASH"}})
    env: dict[str, Any] = {"enqueue": [], "writes": [], "imap": imap}
    threads = [
        # archived, one message still in INBOX (imap_folder NULL), one already in Archive
        {"thread_id": "T-ARCH", "email_account": "Acct", "folder_state": "archived",
         "split_category": "primary", "root_communication": "C1"},
        {"thread_id": "T-TRASH", "email_account": "Acct", "folder_state": "trashed",
         "split_category": "primary", "root_communication": "C3"},
        {"thread_id": "T-READ", "email_account": "Acct", "folder_state": "inbox",
         "split_category": "primary", "root_communication": "C4"},
        {"thread_id": "T-UNREAD", "email_account": "Acct", "folder_state": "inbox",
         "split_category": "primary", "root_communication": "C5"},
        {"thread_id": "T-POP", "email_account": "Pop", "folder_state": "archived",
         "split_category": "primary", "root_communication": "P1"},
    ]
    comms = {
        "Acct": [
            {"name": "C1", "sent_or_received": "Received", "message_id": "<T-ARCH>", "in_reply_to": "",
             "uid": 11, "imap_folder": None},
            {"name": "C2", "sent_or_received": "Received", "message_id": "<m2>", "in_reply_to": "<T-ARCH>",
             "uid": 12, "imap_folder": "Archive"},
            {"name": "C3", "sent_or_received": "Received", "message_id": "<T-TRASH>", "in_reply_to": "",
             "uid": 0, "imap_folder": None},
            {"name": "C4", "sent_or_received": "Received", "message_id": "<T-READ>", "in_reply_to": "",
             "uid": 14, "imap_folder": None},
            {"name": "C4b", "sent_or_received": "Sent", "message_id": "<m4b>", "in_reply_to": "C4",
             "uid": 15, "imap_folder": "Sent"},
            {"name": "C5", "sent_or_received": "Received", "message_id": "<T-UNREAD>", "in_reply_to": "",
             "uid": 16, "imap_folder": None},
        ],
        "Pop": [{"name": "P1", "sent_or_received": "Received", "message_id": "<T-POP>", "in_reply_to": "",
                 "uid": 1, "imap_folder": None}],
    }
    seen_rows = [{"thread_id": "T-READ", "user": "a@x", "seen": 1}, {"thread_id": "T-UNREAD", "user": "a@x", "seen": 0}]

    class Account(FakeAccount):
        def __init__(self, name: str) -> None:
            super().__init__(imap, ("INBOX", "Archive", "Trash"), use_imap=1 if name == "Acct" else 0)

        def get_incoming_server(self, in_receive: bool = False) -> Any:
            assert self.flags.validate_imap_pop_connection is True
            return super().get_incoming_server(in_receive)

    def get_all(doctype: str, filters: Any = None, fields: Any = None, pluck: str = "", **_kw: Any) -> list[Any]:
        filters = filters or {}
        if doctype == "Mail Thread State":
            return [t for t in threads if all(t[k] == v for k, v in filters.items())]
        if doctype == "Mail User Thread Flag":
            return [r[pluck] for r in seen_rows if all(r[k] == v for k, v in filters.items())]
        if doctype == "Communication":
            return _communications(comms[filters["email_account"]])(doctype, filters, fields, **_kw)
        raise AssertionError(doctype)

    class FakeDB:
        def get_value(self, doctype: str, name: Any, *_a: Any, **_kw: Any) -> Any:
            if doctype == "Mail Thread State":
                t = next((t for t in threads if t["thread_id"] == name), None)
                return dict(t) if t else None
            return None

        def exists(self, doctype: str, name: Any) -> bool:
            if doctype == "Email Account":
                return name in ("Acct", "Pop")
            if doctype == "Mail User Thread Flag":
                return any(r["thread_id"] == name["thread_id"] and r["seen"] for r in seen_rows)
            return False

        def set_value(self, *args: Any, **_kw: Any) -> None:
            env["writes"].append(args)

        def commit(self) -> None:
            env["writes"].append("commit")

    fake: Any = types.ModuleType("frappe")
    fake.db = FakeDB()
    fake.get_all = get_all
    fake.get_doc = lambda doctype, name: (
        types.SimpleNamespace(**next(t for t in threads if t["thread_id"] == name))
        if doctype == "Mail Thread State" else Account(name)
    )
    fake.enqueue = lambda method, **kw: env["enqueue"].append((method, kw))
    fake.log_error = lambda **kw: env["writes"].append(("log_error", kw))
    monkeypatch.setitem(sys.modules, "frappe", fake)
    sys.modules.pop("mailclient.mail._core.imap_sync", None)
    import mailclient.mail._core.conversations as conversations
    import mailclient.mail._core.imap_sync as mod

    monkeypatch.setattr(mod, "frappe", fake)
    monkeypatch.setattr(conversations, "frappe", fake)
    env["threads"] = threads
    return mod, env


def test_backfill_dry_run_counts_without_writes_or_enqueues(backfill_env: tuple[Any, dict[str, Any]]) -> None:
    mod, env = backfill_env
    report = mod.backfill_imap_state()
    assert report["dry_run"] is True and report["jobs"] == 0
    assert env["enqueue"] == [] and env["writes"] == []
    assert env["imap"].writes() == []  # only LIST, EXAMINE, UID FETCH BODY.PEEK
    acct = report["accounts"]["Acct"]
    assert acct["identity"] == {"verified": 3, "looked_up": 1}  # C3 has no uid, found in Trash by Message-ID
    assert acct["lookup_by_message_id"] == 1
    assert acct["moves"] == {"Archive": 1}  # C1 moves; C2 already in Archive, C3 already in Trash
    assert acct["already_in_target"] == 2
    assert acct["flags"] == 1  # T-READ: C4 only, sent C4b is never fetched from IMAP
    assert acct["skipped"] == {}
    assert acct["threads"] == 2
    assert report["accounts"]["Pop"]["skipped"] == {"imap_disabled_threads": 1}


def test_backfill_real_run_enqueues_batches_and_respects_limit(backfill_env: tuple[Any, dict[str, Any]]) -> None:
    mod, env = backfill_env
    report = mod.backfill_imap_state(email_account="Acct", dry_run=False)
    assert report["jobs"] == 1 and env["writes"] == []
    method, kw = env["enqueue"][0]
    assert method == "mailclient.mail._core.imap_sync.run_imap_backfill_batch"
    assert kw["queue"] == "long" and kw["email_account"] == "Acct"
    assert [(i["thread_id"], i["move"], i["mark_read"]) for i in kw["items"]] == [
        ("T-ARCH", True, False),
        ("T-READ", False, True),
    ]
    env["enqueue"].clear()
    assert mod.backfill_imap_state(dry_run=False, limit=1)["accounts"]["Acct"]["threads"] == 1
    assert len(env["enqueue"][0][1]["items"]) == 1


def test_backfill_batch_flags_then_moves_and_skips_changed_threads(
    backfill_env: tuple[Any, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    mod, env = backfill_env
    imap = env["imap"]
    get_doc = mod.frappe.get_doc
    monkeypatch.setattr(
        mod.frappe, "get_doc",
        lambda doctype, name: get_doc(doctype, name) if doctype == "Mail Thread State"
        else FakeAccount(imap, ("INBOX", "Archive", "Trash")),
    )
    items = [
        {"thread_id": "T-READ", "folder_state": "archived", "move": True, "mark_read": True},  # now inbox: no move
        {"thread_id": "T-ARCH", "folder_state": "archived", "move": True, "mark_read": True},  # no seen row: no flag
        {"thread_id": "GONE", "folder_state": "archived", "move": True, "mark_read": True},
    ]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 1, "updated": 1}
    assert imap.writes() == [
        ("SELECT", '"INBOX"', False), ("UID", "STORE", "14", "+FLAGS.SILENT", "(\\Seen)"),
        ("SELECT", '"INBOX"', False), ("CREATE", '"Archive"'), ("UID", "COPY", "11", '"Archive"'),
        ("UID", "STORE", "11", "+FLAGS.SILENT", "(\\Deleted)"),  # no UIDPLUS: left for the user's client
    ]
    # One session; T-ARCH's move lists again to resolve Archive as the server has it now.
    assert [c for c in imap.calls if c[0] in ("LIST", "LOGOUT")] == [("LIST",), ("LIST",), ("LOGOUT",)]
    assert [w for w in env["writes"] if w != "commit"] == [
        ("Communication", "C1", {"imap_folder": "Archive", "uid": 0}),
    ]


def _batch_env(
    monkeypatch: pytest.MonkeyPatch,
    imap: Any,
    threads: dict[str, dict[str, str]],
    comms: list[dict[str, Any]],
    seen: set[str],
) -> tuple[Any, dict[str, tuple[str, int]], list[Any]]:
    """run_imap_backfill_batch against FakeServerImap; returns the module, persisted refs and opened sessions."""
    refs: dict[str, tuple[str, int]] = {}
    sessions: list[Any] = []

    class FakeDB:
        def get_value(self, doctype: str, name: str, *_a: Any, **_kw: Any) -> Any:
            return dict(threads[name]) if doctype == "Mail Thread State" else None

        def exists(self, doctype: str, name: Any) -> bool:
            return doctype == "Email Account" or name["thread_id"] in seen

        def set_value(self, _doctype: str, name: str, values: dict[str, Any], **_kw: Any) -> None:
            refs[name] = (values["imap_folder"], values["uid"])
            next(c for c in comms if c["name"] == name).update(values)

        def commit(self) -> None:
            pass

    class Account(FakeAccount):
        def get_incoming_server(self, in_receive: bool = False) -> Any:
            sessions.append(imap)
            return super().get_incoming_server(in_receive)

    fake: Any = types.ModuleType("frappe")
    fake.db = FakeDB()
    fake.get_all = _communications(comms)
    fake.get_doc = lambda doctype, name: (
        types.SimpleNamespace(**threads[name]) if doctype == "Mail Thread State" else Account(imap, ("INBOX",))
    )
    fake.log_error = lambda **kw: pytest.fail(str(kw))
    monkeypatch.setitem(sys.modules, "frappe", fake)
    sys.modules.pop("mailclient.mail._core.imap_sync", None)
    import mailclient.mail._core.conversations as conversations
    import mailclient.mail._core.imap_sync as mod

    monkeypatch.setattr(mod, "frappe", fake)
    monkeypatch.setattr(conversations, "frappe", fake)
    return mod, refs, sessions


def _thread(state: str, root: str) -> dict[str, str]:
    return {"folder_state": state, "split_category": "primary", "root_communication": root}


def test_backfill_batch_shares_one_session_and_follows_moved_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Thread B's root is a reply in thread A: after A's move, B's flag must hit the message's new Trash UID."""
    boxes = {"INBOX": {}, "Archive": {1: "a@x", 3: "b@x", 50: "old@x"}, "Trash": {9: "solo@x"}}
    imap = FakeServerImap(boxes, caps=b"IMAP4rev1 MOVE UIDPLUS")
    threads = {"a@x": _thread("trashed", "CA"), "b@x": _thread("trashed", "CB"), "solo@x": _thread("trashed", "CS")}
    comms = [
        {**_received("CA", 0, "<a@x>", "Archive"), "in_reply_to": ""},
        {**_received("CB", 0, "<b@x>", "Archive"), "in_reply_to": "<a@x>"},
        {**_received("CS", 0, "<solo@x>", "Archive"), "in_reply_to": ""},  # stale: it is in Trash already
    ]
    mod, refs, sessions = _batch_env(monkeypatch, imap, threads, comms, {"b@x"})
    items = [
        {"thread_id": "a@x", "folder_state": "trashed", "move": True, "mark_read": False},
        {"thread_id": "b@x", "folder_state": "trashed", "move": True, "mark_read": True},
        {"thread_id": "solo@x", "folder_state": "trashed", "move": True, "mark_read": False},
    ]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 2, "updated": 1}
    assert boxes == {"INBOX": {}, "Archive": {50: "old@x"}, "Trash": {9: "solo@x", 10: "a@x", 11: "b@x"}}
    assert [c for c in imap.calls if c[:2] in (("UID", "MOVE"), ("UID", "STORE"))] == [
        ("UID", "MOVE", "1", '"Trash"'), ("UID", "MOVE", "3", '"Trash"'),
        ("UID", "STORE", "11", "+FLAGS.SILENT", "(\\Seen)"),
    ]
    assert refs == {"CA": ("Trash", 0), "CB": ("Trash", 0), "CS": ("Trash", 0)}
    assert len(sessions) == 1 and imap.calls.count(("LIST",)) == len(items) + 1  # once per step
    full_scans = [c for c in imap.calls if c[:3] == ("UID", "FETCH", "1:*")]
    assert len(full_scans) == 2  # Archive and Trash once for the whole batch; INBOX is empty


def test_backfill_batch_follows_a_moved_inbox_message_indexing_each_folder_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """CB moved without a stored uid (Archive keeps none), so thread b looks it up; Archive is fetched once."""
    boxes = {"INBOX": {1: "a@x", 3: "b@x"}, "Archive": {}, "Trash": {}}
    imap = FakeServerImap(boxes, caps=b"IMAP4rev1 MOVE UIDPLUS")
    threads = {"a@x": _thread("archived", "CA"), "b@x": _thread("archived", "CB")}
    comms = [
        {**_received("CA", 1, "<a@x>"), "in_reply_to": ""},
        {**_received("CB", 3, "<b@x>"), "in_reply_to": "<a@x>"},  # also the root of thread b@x
    ]
    mod, refs, _sessions = _batch_env(monkeypatch, imap, threads, comms, {"b@x"})
    items = [{"thread_id": t, "folder_state": "archived", "move": True, "mark_read": True} for t in threads]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 2, "updated": 1}
    assert [c for c in imap.calls if c[:2] in (("UID", "MOVE"), ("UID", "STORE"))] == [
        ("UID", "MOVE", "1", '"Archive"'), ("UID", "MOVE", "3", '"Archive"'),
        ("UID", "STORE", "102", "+FLAGS.SILENT", "(\\Seen)"),
    ]
    assert refs == {"CA": ("Archive", 0), "CB": ("Archive", 0)}
    assert [c for c in imap.calls if c[:3] == ("UID", "FETCH", "1:*")] == [
        ("UID", "FETCH", "1:*", "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    ]


def test_backfill_batch_rereads_folders_that_changed_since_they_were_indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another client renumbers Archive, then files m3 into Trash, after both folders were indexed."""
    boxes = {"INBOX": {}, "Archive": {1: "m1@x", 2: "m2@x"}, "Trash": {}}

    class OtherClientImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command == "STORE" and args[0] == "1":
                boxes["Archive"] = {1: "m1@x", 2: "other@x", 7: "m2@x"}  # cached UID 2 is someone else's now
                self.uidvalidity, self.uidnext = b"2", {}
            if command == "STORE" and args[0] == "7":
                boxes["Trash"][5] = "m3@x"
            return result

    imap = OtherClientImap(boxes, caps=b"IMAP4rev1 MOVE UIDPLUS")
    threads = {f"m{i}@x": _thread("archived", f"C{i}") for i in (1, 2, 3)}
    comms = [{**_received(f"C{i}", 0, f"<m{i}@x>", "Archive"), "in_reply_to": ""} for i in (1, 2, 3)]
    mod, refs, _sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    items = [{"thread_id": t, "folder_state": "archived", "move": False, "mark_read": True} for t in threads]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 0, "updated": 3}
    assert [c[2] for c in imap.calls if c[:2] == ("UID", "STORE")] == ["1", "7", "5"]
    assert refs == {"C1": ("Archive", 0), "C2": ("Archive", 0), "C3": ("Trash", 0)}
    fetched = [(imap.calls[i - 1][1], c[2]) for i, c in enumerate(imap.calls) if c[:2] == ("UID", "FETCH")]
    assert fetched == [
        ('"Archive"', "1:*"),
        ('"Archive"', "1:*"),  # C2: Archive's UIDVALIDITY changed
        ('"Trash"', "1:*"),  # C3: Trash gained a message; Archive is unchanged and stays cached
    ]


@pytest.mark.parametrize(("drop_on", "drops"), [("EXAMINE", 1), ("EXAMINE", 2), ("STORE", 1)])
def test_backfill_batch_retries_a_dropped_session_only_before_any_write(
    monkeypatch: pytest.MonkeyPatch, drop_on: str, drops: int
) -> None:
    boxes = {"INBOX": {1: "a@x", 2: "b@x", 3: "b2@x"}, "Archive": {}, "Trash": {}}

    class DroppingImap(FakeServerImap):
        drops = 0

        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            if drop_on == "EXAMINE" and readonly and self.drops and ("UID", "STORE") in [c[:2] for c in self.calls]:
                self.drops -= 1  # thread b's lookup, before it writes anything
                raise OSError("connection reset")
            return super().select(mailbox, readonly)

        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            if drop_on == "STORE" and command == "STORE" and args[0] == "3" and self.drops:
                self.drops -= 1  # after thread b's first STORE: the dropped one may have been applied
                raise OSError("connection reset")
            return super().uid(command, *args)

    imap = DroppingImap(boxes)
    imap.drops = drops
    threads = {"a@x": _thread("inbox", "CA"), "b@x": _thread("inbox", "CB")}
    comms = [
        {**_received("CA", 1, "<a@x>"), "in_reply_to": ""},
        {**_received("CB", 2, "<b@x>"), "in_reply_to": ""},
        {**_received("CB2", 3, "<b2@x>"), "in_reply_to": "<b@x>"},
    ]
    mod, _refs, sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    errors: list[dict[str, Any]] = []
    monkeypatch.setattr(mod.frappe, "log_error", lambda **kw: errors.append(kw))
    items = [{"thread_id": t, "folder_state": "inbox", "move": False, "mark_read": True} for t in threads]
    result = mod.run_imap_backfill_batch(email_account="Acct", items=items)
    stores = [c[2] for c in imap.calls if c[:2] == ("UID", "STORE")]
    titles = [e["title"] for e in errors]
    if (drop_on, drops) == ("EXAMINE", 1):  # nothing written yet: a fresh session redoes the step
        assert (result, stores, len(sessions), titles) == ({"moved": 0, "updated": 3}, ["1", "2", "3"], 2, [])
    elif drop_on == "EXAMINE":  # the fresh session fails too: logged like the live job
        assert (result, stores, len(sessions)) == ({"moved": 0, "updated": 1}, ["1"], 2)
        assert titles == ["IMAP flag sync failed for Acct / b@x"]
    else:  # a write was sent: no blind retry, and the confirmed STORE stays counted
        assert (result, stores, len(sessions)) == ({"moved": 0, "updated": 2}, ["1", "2"], 1)
        assert titles == ["IMAP flag sync failed for Acct / b@x"]


def _two_archived_threads(monkeypatch: pytest.MonkeyPatch, imap: Any, **thread_b: str) -> tuple[Any, list[str]]:
    """Threads a@x and b@x, both read, their messages in Archive without stored uids. Returns module and errors."""
    threads = {"a@x": _thread("archived", "CA"), "b@x": {**_thread("archived", "CB"), **thread_b}}
    comms = [{**_received(f"C{t.upper()}", 0, f"<{t}@x>", "Archive"), "in_reply_to": ""} for t in "ab"]
    mod, _refs, _sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    errors: list[str] = []
    monkeypatch.setattr(mod.frappe, "log_error", lambda **kw: errors.append(kw["title"]))
    return mod, errors


def _flag_both(mod: Any) -> dict[str, int]:
    items = [{"thread_id": t, "folder_state": "archived", "move": False, "mark_read": True} for t in ("a@x", "b@x")]
    return dict(mod.run_imap_backfill_batch(email_account="Acct", items=items))


def _stores(imap: Any) -> list[str]:
    return [c[2] for c in imap.calls if c[:2] == ("UID", "STORE")]


def test_backfill_batch_sees_a_duplicate_filed_into_a_cached_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both folders were indexed for thread a; another client then files a copy of b@x into Trash."""

    class OtherClientImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command == "STORE" and args[0] == "1":
                self.deliver("Trash", "b@x")
            return result

    imap = OtherClientImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {9: "x@x"}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 1}
    assert _stores(imap) == ["1"]
    assert errors == ["IMAP message not found for Acct / CB"]


def test_backfill_batch_never_writes_after_uidvalidity_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Archive is renumbered between locating b@x and selecting it for STORE: UID 2 is now another message."""

    class RenumberingImap(FakeServerImap):
        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            if not readonly and _stores(self) == ["1"]:
                self.boxes["Archive"] = {1: "a@x", 2: "other@x", 7: "b@x"}
                self.uidvalidity, self.uidnext = b"2", {}
            return super().select(mailbox, readonly)

    imap = RenumberingImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 1}
    assert _stores(imap) == ["1"]
    assert errors == ["IMAP flag sync failed for Acct / b@x"]


def test_backfill_batch_refuses_uniqueness_when_a_folder_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    class RefusingImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            if command == "FETCH" and self.selected == "Trash":
                return "NO", [b"FETCH rejected"]
            return super().uid(command, *args)

    imap = RefusingImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {9: "b@x"}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 0}
    assert _stores(imap) == []
    assert errors == ["IMAP message not found for Acct / CA", "IMAP message not found for Acct / CB"]


def test_backfill_batch_refuses_uniqueness_when_a_listed_folder_refuses_examine(monkeypatch: pytest.MonkeyPatch) -> None:
    class RefusingImap(FakeServerImap):
        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            if mailbox == '"Trash"':
                return "NO", [b"EXAMINE rejected"]
            return super().select(mailbox, readonly)

    imap = RefusingImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {9: "b@x"}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 0}
    assert _stores(imap) == []
    assert errors == ["IMAP message not found for Acct / CA", "IMAP message not found for Acct / CB"]


def test_backfill_batch_retries_a_folder_whose_fetch_was_refused_for_an_earlier_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class OnceRefusingImap(FakeServerImap):
        refused = False

        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            if command == "FETCH" and self.selected == "Trash" and not self.refused:
                self.refused = True
                return "NO", [b"Temporary FETCH rejection"]
            return super().uid(command, *args)

    imap = OnceRefusingImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {9: "x@x"}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 1}
    assert _stores(imap) == ["2"]
    assert errors == ["IMAP message not found for Acct / CA"]


@pytest.mark.parametrize("kind", ["flag", "move"])
def test_backfill_batch_retries_a_session_dropped_at_select_before_the_write(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Thread b's read-write SELECT drops on the reused session; nothing of b was written, so a new session redoes it."""

    class DroppingImap(FakeServerImap):
        dropped = False

        def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
            written = [c for c in self.calls if c[:2] in (("UID", "STORE"), ("UID", "MOVE"))]
            if not readonly and written and not self.dropped:
                self.dropped = True
                raise OSError("connection reset")
            return super().select(mailbox, readonly)

    boxes = {"INBOX": {1: "a@x", 2: "b@x"}, "Archive": {}, "Trash": {}}
    imap = DroppingImap(boxes, caps=b"IMAP4rev1 MOVE UIDPLUS")
    threads = {"a@x": _thread("archived", "CA"), "b@x": _thread("archived", "CB")}
    comms = [{**_received(f"C{t.upper()}", i, f"<{t}@x>"), "in_reply_to": ""} for i, t in enumerate("ab", 1)]
    mod, _refs, sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    items = [{"thread_id": t, "folder_state": "archived", "move": kind == "move", "mark_read": kind == "flag"} for t in threads]
    expected = {"moved": 2, "updated": 0} if kind == "move" else {"moved": 0, "updated": 2}
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == expected
    assert len(sessions) == 2
    writes = [c[1:3] for c in imap.calls if c[:2] in (("UID", "STORE"), ("UID", "MOVE"))]
    assert writes == ([("MOVE", "1"), ("MOVE", "2")] if kind == "move" else [("STORE", "1"), ("STORE", "2")])


def test_backfill_batch_skips_threads_of_another_account(monkeypatch: pytest.MonkeyPatch) -> None:
    imap = FakeServerImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {}})
    mod, errors = _two_archived_threads(monkeypatch, imap, email_account="Other")
    assert _flag_both(mod) == {"moved": 0, "updated": 1}
    assert (_stores(imap), errors) == (["1"], [])


def test_backfill_batch_reads_thread_rows_afresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reply to b@x arrives while thread a is flagged; thread b's step must flag it too."""
    threads = {"a@x": _thread("archived", "CA"), "b@x": _thread("archived", "CB")}
    comms = [{**_received(f"C{t.upper()}", 0, f"<{t}@x>", "Archive"), "in_reply_to": ""} for t in "ab"]

    class DeliveringImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command == "STORE" and args[0] == "1":
                self.deliver("Archive", "c@x")
                comms.append({**_received("CC", 0, "<c@x>", "Archive"), "in_reply_to": "<b@x>"})
            return result

    imap = DeliveringImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}, "Trash": {}})
    mod, _refs, _sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    assert _flag_both(mod) == {"moved": 0, "updated": 3}
    assert _stores(imap) == ["1", "2", "3"]


def test_backfill_batch_sees_a_trash_folder_created_after_its_session_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trash did not exist at LIST; another client creates it with a copy of b@x while thread a is flagged."""

    class CreatingImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command == "STORE" and args[0] == "1":
                self.boxes["Trash"] = {}
                self.deliver("Trash", "b@x")
            return result

    imap = CreatingImap({"INBOX": {}, "Archive": {1: "a@x", 2: "b@x"}})
    mod, errors = _two_archived_threads(monkeypatch, imap)
    assert _flag_both(mod) == {"moved": 0, "updated": 1}
    assert _stores(imap) == ["1"]
    assert errors == ["IMAP message not found for Acct / CB"]


def test_backfill_batch_moves_a_reply_that_arrived_during_the_flag_step(monkeypatch: pytest.MonkeyPatch) -> None:
    threads = {"a@x": _thread("archived", "CA")}
    comms = [{**_received("CA", 1, "<a@x>", "INBOX"), "in_reply_to": ""}]

    class DeliveringImap(FakeServerImap):
        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command == "STORE" and len(comms) == 1:
                self.deliver("INBOX", "c@x")
                comms.append({**_received("CC", max(self.boxes["INBOX"]), "<c@x>", "INBOX"), "in_reply_to": "<a@x>"})
            return result

    imap = DeliveringImap({"INBOX": {1: "a@x"}, "Archive": {}, "Trash": {}}, caps=b"IMAP4rev1 MOVE UIDPLUS")
    mod, _refs, sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    items = [{"thread_id": "a@x", "folder_state": "archived", "move": True, "mark_read": True}]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 2, "updated": 1}
    assert (imap.boxes["INBOX"], sorted(imap.boxes["Archive"].values()), len(sessions)) == ({}, ["a@x", "c@x"], 1)


def test_backfill_batch_without_uidplus_never_copies_a_message_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Thread a moves b@x (a reply) without COPYUID; INBOX keeps a \\Deleted copy, so thread b can't prove one copy."""
    boxes = {"INBOX": {1: "a@x", 2: "b@x"}, "Archive": {}, "Trash": {}}
    imap = FakeServerImap(boxes, copyuid=False)
    threads = {"a@x": _thread("archived", "CA"), "b@x": _thread("archived", "CB")}
    comms = [{**_received("CA", 1, "<a@x>"), "in_reply_to": ""}, {**_received("CB", 2, "<b@x>"), "in_reply_to": "<a@x>"}]
    mod, refs, _sessions = _batch_env(monkeypatch, imap, threads, comms, {"b@x"})
    errors: list[str] = []
    monkeypatch.setattr(mod.frappe, "log_error", lambda **kw: errors.append(kw["title"]))
    items = [{"thread_id": t, "folder_state": "archived", "move": True, "mark_read": t == "b@x"} for t in threads]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 2, "updated": 0}
    assert [c[2] for c in imap.calls if c[:2] == ("UID", "COPY")] == ["1", "2"]
    assert boxes["Archive"] == {101: "a@x", 102: "b@x"} and refs == {"CA": ("Archive", 0), "CB": ("Archive", 0)}
    assert errors == ["IMAP message not found for Acct / CB"] * 2


@pytest.mark.parametrize("caps", [b"IMAP4rev1 MOVE UIDPLUS", b"IMAP4rev1 UIDPLUS"])
def test_backfill_batch_never_retries_an_uncertain_move(monkeypatch: pytest.MonkeyPatch, caps: bytes) -> None:
    """The reused session drops right after thread a's first MOVE (or COPY), which may have been applied."""

    class DroppingImap(FakeServerImap):
        dropped = False

        def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
            result = super().uid(command, *args)
            if command in ("MOVE", "COPY") and not self.dropped:
                self.dropped = True
                raise OSError("connection reset")
            return result

    boxes = {"INBOX": {1: "a@x", 2: "a2@x"}, "Archive": {}, "Trash": {}}
    imap = DroppingImap(boxes, caps=caps)
    threads = {"a@x": _thread("archived", "CA")}
    comms = [{**_received("CA", 1, "<a@x>"), "in_reply_to": ""}, {**_received("CA2", 2, "<a2@x>"), "in_reply_to": "<a@x>"}]
    mod, _refs, sessions = _batch_env(monkeypatch, imap, threads, comms, set(threads))
    errors: list[str] = []
    monkeypatch.setattr(mod.frappe, "log_error", lambda **kw: errors.append(kw["title"]))
    items = [{"thread_id": "a@x", "folder_state": "archived", "move": True, "mark_read": True}]
    assert mod.run_imap_backfill_batch(email_account="Acct", items=items) == {"moved": 0, "updated": 2}
    assert [c[1:3] for c in imap.calls if c[:2] in (("UID", "MOVE"), ("UID", "COPY"))] in ([("MOVE", "1")], [("COPY", "1")])
    assert len(sessions) == 1 and errors == ["IMAP triage sync failed for Acct / a@x"]
    assert list(boxes["Archive"].values()) == ["a@x"]


def test_flag_job_never_asks_for_capabilities(writeback_env: Any) -> None:
    class NoCapabilityImap(FakeServerImap):
        def capability(self) -> tuple[str, list[bytes]]:
            raise OSError("CAPABILITY reset")

    writeback_env.imap = NoCapabilityImap({"INBOX": {1: "mine@x"}, "Archive": {}, "Deleted Items": {}})
    writeback_env.comms = [_received("C1", 1, "<mine@x>")]
    result = writeback_env.mod.run_imap_flag_sync(email_account="Acct", thread_id="T", action="mark_read")
    assert (result, writeback_env.errors) == ({"updated": 1}, [])


def test_imap_move_never_falls_back_to_copy_and_reports_failed_uid_expunge() -> None:
    imap = FakeImapClient(fail="MOVE")
    with pytest.raises(ImapWritebackError, match="MOVE"):
        imap_move_uid(imap, uid=5, source_folder="INBOX", target_folder="Archive", supports_move=True)
    assert not [c for c in imap.calls if c[:2] == ("UID", "COPY")]
    imap = FakeImapClient(fail="EXPUNGE")
    with pytest.raises(ImapWritebackError, match="EXPUNGE"):
        imap_move_uid(imap, uid=5, source_folder="INBOX", target_folder="Archive", supports_move=False,
                      supports_uidplus=True)


def test_backfill_read_source_is_the_ui_flag_table() -> None:
    import inspect
    from pathlib import Path

    from mailclient.mail._core import imap_sync

    ui_source = Path(imap_sync.__file__).with_name("conversations.py").read_text()
    get_user_flags = ui_source[ui_source.index("def get_user_flags") : ui_source.index("def upsert_user_flag")]
    assert '"Mail User Thread Flag"' in get_user_flags and '"seen"' in get_user_flags
    assert '"Mail User Thread Flag", filters={"seen": 1}' in inspect.getsource(imap_sync.backfill_imap_state)


@pytest.fixture
def writeback_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Live writeback jobs against FakeServerImap; env.comms feeds get_thread_communications."""
    env = types.SimpleNamespace(comms=[], errors=[], set_value=[], imap=None)
    fake: Any = types.ModuleType("frappe")

    class FakeDB:
        def get_value(self, *_a: Any, **_kw: Any) -> None:
            return None

        def exists(self, *_a: Any) -> bool:
            return True

        def set_value(self, *args: Any, **_kw: Any) -> None:
            env.set_value.append(args)

        def commit(self) -> None:
            pass

    fake.db = FakeDB()
    fake.get_doc = lambda doctype, name: FakeAccount(env.imap, ("INBOX", "Archive", "Deleted Items"))
    fake.log_error = lambda **kw: env.errors.append(kw)
    monkeypatch.setitem(sys.modules, "frappe", fake)
    conv: Any = types.ModuleType("mailclient.mail._core.conversations")

    def get_thread_communications(thread_id: str, email_account: str, *, writeback_only: bool) -> list[dict[str, Any]]:
        assert writeback_only
        return [dict(c) for c in env.comms]

    conv.get_thread_communications = get_thread_communications
    monkeypatch.setitem(sys.modules, "mailclient.mail._core.conversations", conv)
    sys.modules.pop("mailclient.mail._core.imap_sync", None)
    import mailclient.mail._core.imap_sync as mod

    monkeypatch.setattr(mod, "frappe", fake)
    env.mod = mod
    return env


def _received(name: str, uid: int, message_id: str, folder: str | None = None) -> dict[str, Any]:
    return {"name": name, "uid": uid, "message_id": message_id, "imap_folder": folder, "sent_or_received": "Received"}


def _archive_and_read(env: Any) -> tuple[dict[str, int], dict[str, int]]:
    flag = env.mod.run_imap_flag_sync(email_account="Acct", thread_id="T", action="mark_read")
    move = env.mod.run_imap_triage_sync(
        email_account="Acct", thread_id="T", folder_state="archived", split_category="primary"
    )
    return flag, move


def test_uid_of_another_message_never_stores_or_moves(writeback_env: Any) -> None:
    # Frappe stored UID 1 from some folder, but INBOX UID 1 is a different message and ours is gone.
    writeback_env.imap = FakeServerImap({"INBOX": {1: "someone-else"}, "Archive": {}, "Deleted Items": {}})
    writeback_env.comms = [_received("C1", 1, "mine@x")]
    assert _archive_and_read(writeback_env) == ({"updated": 0}, {"moved": 0})
    assert writeback_env.imap.writes() == []
    assert writeback_env.set_value == []
    assert len(writeback_env.errors) == 2 and "not found" in writeback_env.errors[0]["title"]


def test_ambiguous_message_id_is_skipped(writeback_env: Any) -> None:
    writeback_env.imap = FakeServerImap({"INBOX": {3: "dup@x"}, "Archive": {9: "dup@x"}, "Deleted Items": {}})
    writeback_env.comms = [_received("C1", 0, "<dup@x>")]
    assert _archive_and_read(writeback_env) == ({"updated": 0}, {"moved": 0})
    assert writeback_env.imap.writes() == [] and len(writeback_env.errors) == 2


def test_lookup_finds_message_in_other_folder_and_persists(writeback_env: Any) -> None:
    # Frappe fetched C1 from "Deleted Items" (UID 2) but left imap_folder empty; INBOX UID 2 is another mail.
    writeback_env.imap = FakeServerImap(
        {"INBOX": {2: "someone-else"}, "Archive": {5: "no-uid@x"}, "Deleted Items": {2: "mine@x"}}
    )
    writeback_env.comms = [_received("C1", 2, "mine@x"), _received("C2", 0, "no-uid@x")]
    flag = writeback_env.mod.run_imap_flag_sync(email_account="Acct", thread_id="T", action="mark_read")
    assert flag == {"updated": 2}
    assert writeback_env.imap.writes() == [
        ("SELECT", '"Deleted Items"', False), ("UID", "STORE", "2", "+FLAGS.SILENT", "(\\Seen)"),
        ("SELECT", '"Archive"', False), ("UID", "STORE", "5", "+FLAGS.SILENT", "(\\Seen)"),
    ]
    assert sorted((a[1], a[2]["imap_folder"], a[2]["uid"]) for a in writeback_env.set_value) == [
        ("C1", "Deleted Items", 0),  # only INBOX UIDs are stored
        ("C2", "Archive", 0),
    ]
    assert writeback_env.errors == []


def test_verified_uid_moves_without_lookup(writeback_env: Any) -> None:
    writeback_env.imap = FakeServerImap({"INBOX": {4: "mine@x"}, "Archive": {}, "Deleted Items": {}})
    writeback_env.comms = [_received("C1", 4, "mine@x"), {**_received("S1", 0, "sent@x"), "sent_or_received": "Sent"}]
    move = writeback_env.mod.run_imap_triage_sync(
        email_account="Acct", thread_id="T", folder_state="archived", split_category="primary"
    )
    assert move == {"moved": 1}
    assert ("UID", "COPY", "4", '"Archive"') in writeback_env.imap.calls
    assert [c for c in writeback_env.imap.calls if c[0] == "UID" and c[1] == "FETCH"] == [
        ("UID", "FETCH", "4", "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    ]


def test_fetch_parser_reads_uid_after_literal() -> None:
    from mailclient.mail._core.imap_protocol import imap_fetch_message_ids

    class TrailingUidImap:
        def uid(self, *_a: Any) -> tuple[str, list[Any]]:
            return "OK", [(b"1 (BODY[HEADER.FIELDS (MESSAGE-ID)] {30}", b"Message-ID:\r\n <a@b>\r\n\r\n"), b" UID 7)"]

    assert imap_fetch_message_ids(TrailingUidImap(), "7") == {7: "a@b"}


def test_post_login_capabilities_pick_uid_move(writeback_env: Any) -> None:
    # Stalwart: MOVE and UIDPLUS only after login; imaplib's cached pre-login list lacks both.
    writeback_env.imap = FakeServerImap(
        {"INBOX": {4: "mine@x"}, "Archive": {}, "Deleted Items": {}}, caps=b"IMAP4rev1 MOVE UIDPLUS"
    )
    writeback_env.comms = [_received("C1", 4, "mine@x")]
    move = writeback_env.mod.run_imap_triage_sync(
        email_account="Acct", thread_id="T", folder_state="archived", split_category="primary"
    )
    assert move == {"moved": 1}
    assert ("CAPABILITY",) in writeback_env.imap.calls
    assert ("UID", "MOVE", "4", '"Archive"') in writeback_env.imap.calls
    assert not [c for c in writeback_env.imap.calls if c[0] == "UID" and c[1] in ("COPY", "STORE", "EXPUNGE")]


def _unarchive(env: Any) -> dict[str, int]:
    return env.mod.run_imap_triage_sync(
        email_account="Acct", thread_id="T", folder_state="inbox", split_category="primary"
    )


@pytest.mark.parametrize("caps", [b"IMAP4rev1 MOVE UIDPLUS", b"IMAP4rev1 UIDPLUS"])
def test_tagged_copyuid_is_persisted_for_inbox(writeback_env: Any, caps: bytes) -> None:
    writeback_env.imap = FakeServerImap({"INBOX": {}, "Archive": {4: "mine@x"}, "Deleted Items": {}}, caps=caps)
    writeback_env.comms = [_received("C1", 0, "mine@x", "Archive")]
    assert _unarchive(writeback_env) == {"moved": 1}
    assert writeback_env.set_value[-1][2] == {"imap_folder": "INBOX", "uid": 101}
    assert writeback_env.errors == []


@pytest.mark.parametrize("caps", [b"IMAP4rev1 MOVE UIDPLUS", b"IMAP4rev1 UIDPLUS", b"IMAP4rev1"])
def test_missing_copyuid_falls_back_to_message_id_in_inbox(writeback_env: Any, caps: bytes) -> None:
    writeback_env.imap = FakeServerImap(
        {"INBOX": {101: "other@x"}, "Archive": {4: "mine@x"}, "Deleted Items": {}}, caps=caps, copyuid=False
    )
    writeback_env.comms = [_received("C1", 0, "mine@x", "Archive")]
    assert _unarchive(writeback_env) == {"moved": 1}
    assert writeback_env.set_value[-1][2] == {"imap_folder": "INBOX", "uid": 102}
    assert writeback_env.errors == []


def test_move_out_of_inbox_stores_folder_without_uid_then_flags_by_message_id(writeback_env: Any) -> None:
    # Frappe core pulls INBOX from max(Communication.uid)+1: an Archive UID above INBOX's would hide new mail.
    writeback_env.imap = FakeServerImap(
        {"INBOX": {4: "mine@x"}, "Archive": {}, "Deleted Items": {}}, caps=b"IMAP4rev1 MOVE UIDPLUS"
    )
    writeback_env.comms = [_received("C1", 4, "mine@x")]
    _, move = _archive_and_read(writeback_env)
    assert move == {"moved": 1}
    assert writeback_env.set_value[-1][2] == {"imap_folder": "Archive", "uid": 0}

    writeback_env.comms = [_received("C1", 0, "mine@x", "Archive")]
    writeback_env.imap.calls.clear()
    flag = writeback_env.mod.run_imap_flag_sync(email_account="Acct", thread_id="T", action="star")
    assert flag == {"updated": 1}
    assert ("UID", "STORE", "101", "+FLAGS.SILENT", "(\\Flagged)") in writeback_env.imap.calls
    assert writeback_env.set_value[-1][2] == {"imap_folder": "Archive", "uid": 0}
    assert writeback_env.errors == []


def test_special_folders_are_found_without_imap_folder_rows(writeback_env: Any, monkeypatch: Any) -> None:
    writeback_env.imap = FakeServerImap({"INBOX": {}, "Archive": {7: "mine@x"}})
    monkeypatch.setattr(writeback_env.mod.frappe, "get_doc", lambda *_a: FakeAccount(writeback_env.imap, ("INBOX",)))
    writeback_env.comms = [_received("C1", 0, "mine@x")]
    flag = writeback_env.mod.run_imap_flag_sync(email_account="Acct", thread_id="T", action="mark_read")
    assert flag == {"updated": 1}
    assert writeback_env.set_value[-1][2] == {"imap_folder": "Archive", "uid": 0}


def test_saving_imap_mode_preserves_user_splits_until_explicitly_cleared(
    sync_mod: tuple[Any, dict[str, list[Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    mod, _log = sync_mod
    defaults: dict[str, str] = {}
    mod.frappe.db.get_value = lambda _table, filters, _field: defaults.get(filters["parent"])
    mod.frappe.db.exists = lambda *_a: False
    mod.frappe.defaults = types.SimpleNamespace(
        set_user_default=lambda _key, value, user: defaults.update({user: value})
    )
    monkeypatch.setattr(mod, "is_agent_user", lambda _user: False)
    monkeypatch.setattr(mod, "assert_account_access", lambda _acct, user: None)
    monkeypatch.setattr(mod, "list_user_accounts", lambda _user: [{"name": "Support"}])
    mod.sync_custom_splits_to_account_configs(
        custom_splits=[{"id": "vip", "name": "VIP", "imapFolder": "Clients", "senders": ["@vip.example"]}]
    )
    mod.save_imap_sync_config(email_account="Support", user="alice", config={"mode": "full_with_splits"})
    saved = mod.list_imap_sync_configs("alice")["Support"]
    assert match_inbound_split_folder(
        saved, subject="", sender="a@vip.example", snippet="", split_category="primary"
    ) == "Clients"
    mod.save_imap_sync_config(email_account="Support", user="alice", config={"custom_split_rules": []})
    assert mod.list_imap_sync_configs("alice")["Support"]["custom_split_rules"] == []


def test_saving_config_registers_only_inbox_and_split_folders(sync_mod: tuple[Any, dict[str, list[Any]]]) -> None:
    mod, _log = sync_mod
    saved: list[list[str]] = []

    class Doc:
        use_imap = 1
        flags = types.SimpleNamespace()

        def __init__(self) -> None:
            self.imap_folder: list[Any] = [types.SimpleNamespace(folder_name="INBOX")]

        def append(self, _field: str, row: dict[str, str]) -> None:
            self.imap_folder.append(types.SimpleNamespace(**row))

        def save(self, **_kw: Any) -> None:
            saved.append([r.folder_name for r in self.imap_folder])

    doc = Doc()
    mod.frappe.db.exists = lambda *_a: True
    mod.frappe.get_doc = lambda *_a: doc
    cfg = {"inbox_folder": "INBOX", "archive_folder": "Archive", "trash_folder": "Trash", "snoozed_folder": "Snoozed"}
    mod._sync_email_account_imap_folders("Acct", {**cfg, "mode": "flags_and_triage"})
    assert saved == []
    mod._sync_email_account_imap_folders(
        "Acct",
        {
            **cfg,
            "mode": "full_with_splits",
            "split_folders": {"updates": "Updates", "forums": "", "promotions": ""},
            "custom_split_rules": [{"imap_folder": "Billing", "enabled": True}],
        },
    )
    assert saved == [["INBOX", "Updates", "Billing"]]


def test_sent_and_junk_resolve_server_names() -> None:
    entries = [
        ImapFolderEntry("INBOX.Send", ".", (), None),
        ImapFolderEntry("INBOX.Spam", ".", (), None),
    ]
    assert resolve_special_folder(entries, "sent_folder") == "INBOX.Send"
    assert resolve_special_folder(entries, "junk_folder") == "INBOX.Spam"
    entries.extend([
        ImapFolderEntry("Sent Messages", "/", (), "\\sent"),
        ImapFolderEntry("Quarantine", "/", (), "\\junk"),
    ])
    detected = detect_special_folders(entries)["suggested"]
    assert detected["sent_folder"] == "Sent Messages"
    assert detected["junk_folder"] == "Quarantine"


class SpecialMailbox(FakeImapClient):
    def list(self, *_: str) -> tuple[str, list[bytes]]:
        return "OK", [rb'(\Sent) "/" "Sent Messages"', rb'(\Junk) "." "INBOX.Spam"']

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self._responses["UIDVALIDITY"] = [b"98"]
        return super().select(mailbox, readonly)

    def append(self, *args: Any) -> tuple[str, list[bytes]]:
        self.calls.append(("APPEND", *args))
        return ("NO" if self.fail == "APPEND" else "OK"), []

    def logout(self) -> None:
        self.calls.append(("LOGOUT",))

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        self.calls.append(("UID", command, *args))
        if command == "SEARCH":
            return "OK", [b"42" if self.fail == "duplicate" else b""]
        return "OK", [(b"1 (UID 42 BODY[]", b"Subject: Offer\r\n\r\nTest message"), b")"]

    def fetch(self, seq: str, fields: str) -> tuple[str, list[Any]]:
        self.calls.append(("FETCH", seq, fields))
        return "OK", [(b"1 (BODY[HEADER.FIELDS", b"Subject: Offer\r\n\r\n"), b" UID 42)"]


@pytest.mark.parametrize("failure", ["", "duplicate", "APPEND"])
def test_sent_copy_after_delivery(sync_mod: Any, failure: str) -> None:
    mod, log = sync_mod
    imap = SpecialMailbox(fail=failure)
    account = FakeAccount(imap, ())
    account.name = "Support"
    raw = b"Message-ID: <mailclient-a@frappe.local>\r\n\r\nbody"
    mod.append_sent_copy(account, raw)
    copies = [c for c in imap.calls if c[0] == "APPEND"]
    assert copies == ([] if failure == "duplicate" else [("APPEND", '"Sent Messages"', "\\Seen", None, raw)])
    assert imap.calls[-1] == ("LOGOUT",)
    assert bool(log["errors"]) == (failure == "APPEND")


def test_read_junk_without_marking_seen_or_importing_uids(sync_mod: Any, monkeypatch: Any) -> None:
    mod, log = sync_mod
    imap = SpecialMailbox()
    account = FakeAccount(imap, ())
    monkeypatch.setattr(mod, "assert_account_access", lambda *_a, **_kw: {"enable_incoming": True})
    monkeypatch.setattr(mod, "is_agent_user", lambda *_: False)
    monkeypatch.setattr(mod, "_imap_account", lambda _: ({}, account))
    params = {"email_account": "Support", "folder": "junk", "user": "Alice"}
    page = mod.read_imap_folder(**params)
    assert page["messages"][0]["subject"] == "Offer"
    assert page["messages"][0]["uid"] == 42
    assert ("SELECT", '"INBOX.Spam"', True) in imap.calls
    detail = mod.read_imap_folder(**params, uid=42, uidvalidity="98", mailbox="INBOX.Spam")
    assert detail["body"] == "Test message"
    with pytest.raises(ValidationError):
        mod.read_imap_folder(**params, uid=42, uidvalidity="99", mailbox="INBOX.Spam")
    assert not log["set_value"]
    assert all("BODY.PEEK" in c[-1] for c in imap.calls if "FETCH" in c)
    assert imap.calls.count(("LOGOUT",)) == 3


def test_imap_browse_denies_automation_and_ungranted_accounts(sync_mod: Any, monkeypatch: Any) -> None:
    mod, _ = sync_mod
    from mailclient.mail._core.errors import AccountAccessDeniedError, PolicyDeniedError

    def denied(*_args: Any, **_kwargs: Any) -> None:
        raise AccountAccessDeniedError("Not granted")

    monkeypatch.setattr(mod, "assert_account_access", denied)
    monkeypatch.setattr(mod, "is_agent_user", lambda user: user == "Agent")
    params = {"email_account": "Other", "folder": "sent"}
    with pytest.raises(PolicyDeniedError):
        mod.read_imap_folder(**params, user="Agent")
    with pytest.raises(PolicyDeniedError):
        mod.read_imap_folder(**params, user="Alice", via="mcp")
    with pytest.raises(AccountAccessDeniedError):
        mod.read_imap_folder(**params, user="Alice")


def test_sent_copy_accounts_are_scoped_to_mailclient_queue(sync_mod: Any, monkeypatch: Any) -> None:
    mod, _ = sync_mod
    sys.modules.pop("mailclient.mail.framework", None)
    from mailclient.mail.framework import MailclientEmailQueue

    imap = SpecialMailbox()
    account = FakeAccount(imap, ())
    account.enable_incoming = 1
    account.name = "Support"
    account.append_emails_to_sent_folder = 0

    class Queue:
        def get_email_account(self, raise_error: bool = False) -> Any:
            return account

    class ExtendedQueue(MailclientEmailQueue, Queue):
        communication = "Sent-1"
        message_id = "mailclient-ab@frappe.local"

    def exists(doctype: str, filters: dict[str, str]) -> bool:
        return doctype == "Mail Draft" and filters == {"email_account": "Support", "sent_communication": "Sent-1"}

    monkeypatch.setattr(mod.frappe.db, "exists", exists, raising=False)
    queue = ExtendedQueue()
    scoped = queue.get_email_account()
    assert scoped.append_emails_to_sent_folder == 1
    assert imap.calls == []
    scoped.append_email_to_sent_folder("Message-ID: <mailclient-ab@frappe.local>\r\n\r\ncontent")
    assert [call[0] for call in imap.calls].count("APPEND") == 1
    assert not account.flags.validate_imap_pop_connection
    assert account.append_emails_to_sent_folder == 0
    queue.communication = "Unrelated"
    assert queue.get_email_account() is account


def test_sent_copy_checks_recent_headers_when_search_misses_server_copy(sync_mod: Any) -> None:
    mod, log = sync_mod

    class DelayedSearch(SpecialMailbox):
        def fetch(self, seq: str, fields: str) -> tuple[str, list[Any]]:
            assert "BODY.PEEK" in fields and "MESSAGE-ID" in fields
            return "OK", [(b"1 (UID 35 BODY[HEADER.FIELDS", b"Message-ID: <mailclient-a@frappe.local>\r\n\r\n"), b")"]

    imap = DelayedSearch()
    account = FakeAccount(imap, ())
    account.name = "Support"
    mod.append_sent_copy(account, b"Message-ID: <mailclient-a@frappe.local>\r\n\r\nbody")
    assert not log["errors"]
    assert not any(c[0] == "APPEND" for c in imap.calls)
