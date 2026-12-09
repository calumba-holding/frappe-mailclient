"""Unit tests for Stalwart / RFC 6154 / RFC 6851 IMAP folder & flag sync."""

from __future__ import annotations

from typing import Any

import pytest

from mailclient.mail._core.errors import ValidationError
from mailclient.mail._core.imap_protocol import (
    detect_special_folders,
    extract_copyuid_new_uid,
    imap_move_uid,
    imap_update_flag,
    match_inbound_split_folder,
    parse_imap_list_line,
    quote_imap_mailbox,
    resolve_inbound_folder_mapping,
    sanitize_imap_sync_config,
)


class FakeImapClient:
    def __init__(self, *, copyuid_value: int = 901) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.copyuid_value = copyuid_value
        self._responses: dict[str, list[bytes]] = {}

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.calls.append(("SELECT", mailbox, readonly))
        return "OK", [b"1"]

    def create(self, mailbox: str) -> tuple[str, list[bytes]]:
        self.calls.append(("CREATE", mailbox))
        return "OK", [b"Created"]

    def uid(self, command: str, *args: str) -> tuple[str, list[bytes]]:
        self.calls.append(("UID", command, *args))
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
