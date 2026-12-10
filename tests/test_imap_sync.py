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
            old_uid = args[0]
            self._responses["COPYUID"] = [f"12345 {old_uid} {self.copyuid_value}".encode()]
            return "OK", [f"[COPYUID 12345 {old_uid} {self.copyuid_value}] Done".encode()]
        return "OK", [b"Done"]

    def expunge(self) -> tuple[str, list[bytes]]:
        self.calls.append(("EXPUNGE",))
        return "OK", [b"1"]

    def response(self, code: str) -> tuple[str, list[bytes]]:
        return code, self._responses.get(code, [])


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
    assert ("EXPUNGE",) not in imap.calls


def test_imap_move_falls_back_to_copy_delete_expunge() -> None:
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
    assert ("EXPUNGE",) in imap.calls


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
    assert ("EXPUNGE",) not in imap.calls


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
    assert mod._move_communication(FakeImapClient(fail="COPY"), set(), "Acct", comm, "INBOX", "Archive") is False
    assert len(log["errors"]) == 1 and not log["set_value"]

    class NoUidPlusImap(FakeImapClient):
        def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]:
            self.calls.append(("UID", command, *args))
            return "OK", [b"Done"]

    assert mod._move_communication(NoUidPlusImap(), set(), "Acct", comm, "INBOX", "Archive") is True
    assert len(log["errors"]) == 2
    assert log["set_value"][-1][2] == {"imap_folder": "Archive", "uid": 0}
