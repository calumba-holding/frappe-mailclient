from __future__ import annotations

import sys
import types
from typing import Any

import pytest

BODY_FIELDS = {"content", "text_content"}


def comm(
    name: str, at: str, msg: str | None, reply: str | None, account: str = "A", medium: str = "Email"
) -> dict[str, Any]:
    return {
        "name": name,
        "communication_date": at,
        "creation": at,
        "message_id": msg,
        "in_reply_to": reply,
        "email_account": account,
        "communication_medium": medium,
        "content": f"<p>{name}</p>",
        "text_content": name,
    }


MAILBOX = [
    comm("early", "01", None, "root"),
    comm("root", "02", "<r@x>", None),
    comm("byname", "03", " <n@x> ", "root"),
    comm("bracketed", "04", "b@x", "<n@x>"),
    comm("legacy", "05", "<l@x>", "<<b@x>>"),
    comm("caseonly", "06", "<c@x>", "<L@X>"),
    comm("spaced", "07", "<s@x>", " <l@x>"),
    comm("seeded", "08", "<pub@x>", None),
    comm("seedchild", "09", None, "<pub@x>"),
    comm("dupe", "10", "<r@x>", None),
    comm("dupechild", "11", None, "<r@x>"),
    comm("orphan", "12", "<o@x>", "<late@x>"),
    comm("late", "13", "<late@x>", "<l@x>"),
    comm("phone", "14", "<p@x>", "root", medium="Phone"),
    comm("phonechild", "15", None, "<p@x>"),
    comm("otheracct", "16", "<z@x>", "root", account="B"),
    comm("tie-b", "17", "<t2@x>", "<l@x>"),
    comm("tie-a", "17", "<t1@x>", "<t2@x>"),
]
EXPECTED = [
    "early",
    "root",
    "byname",
    "bracketed",
    "legacy",
    "seeded",
    "seedchild",
    "dupechild",
    "late",
    "tie-b",
    "tie-a",
]


@pytest.fixture
def conv(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[list[str]]]:
    fake: Any = types.ModuleType("frappe")
    reads: list[list[str]] = []

    def matches(row: dict[str, Any], filters: dict[str, Any]) -> bool:
        for key, want in filters.items():
            if isinstance(want, list):
                if row[key] not in want[1]:
                    return False
            elif row[key] != want:
                return False
        return True

    def get_all(
        doctype: str,
        *,
        filters: dict[str, Any],
        fields: list[str],
        order_by: str | None = None,
        as_list: bool = False,
        **_kw: Any,
    ) -> list[Any]:
        assert doctype == "Communication"
        reads.append(list(fields))
        rows = [r for r in MAILBOX if matches(r, filters)]
        if order_by != "communication_date asc, creation asc":
            rows.reverse()
        if as_list:
            return [tuple(r[f] for f in fields) for r in rows]
        return [{f: r.get(f) for f in fields} for r in rows]

    fake.get_doc = lambda doctype, name: types.SimpleNamespace(root_communication="root")
    fake.get_all = get_all
    monkeypatch.setitem(sys.modules, "frappe", fake)
    import mailclient.mail._core.conversations as conversations

    monkeypatch.setattr(conversations, "frappe", fake)
    return conversations, reads


def test_walk_keeps_order_seeds_and_normalization(conv: tuple[Any, list[list[str]]]) -> None:
    conversations, reads = conv
    rows = conversations.get_thread_communications("pub@x", "A")
    assert [r["name"] for r in rows] == EXPECTED
    assert [r["content"] for r in rows][:2] == ["<p>early</p>", "<p>root</p>"]
    assert BODY_FIELDS.isdisjoint(reads[0]) and set(reads[1]) >= BODY_FIELDS


def test_recount_reads_headers_only(conv: tuple[Any, list[list[str]]]) -> None:
    conversations, reads = conv
    assert conversations.count_thread_communications("pub@x", "A") == len(EXPECTED)
    assert reads == [["name", "message_id", "in_reply_to"]]


def test_shared_headers_match_single_walks_across_accounts(
    conv: tuple[Any, list[list[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    conversations, reads = conv
    roots = {"pub@x": "root", "r@x": "root", "l@x": "legacy", "t1@x": "tie-a", "z@x": "otheracct", "none@x": "gone"}
    monkeypatch.setattr(
        conversations.frappe, "get_doc", lambda _doctype, tid: types.SimpleNamespace(root_communication=roots[tid])
    )
    order = [("pub@x", "A"), ("z@x", "B"), ("l@x", "A"), ("none@x", "A"), ("r@x", "A"), ("t1@x", "A")]
    singles = [conversations.get_thread_communications(tid, acct) for tid, acct in order]
    reads.clear()
    shared: dict[str, Any] = {}
    batched = [conversations.get_thread_communications(tid, acct, shared) for tid, acct in order]

    assert batched == singles
    assert [[r["name"] for r in rows] for rows in batched] == [
        EXPECTED,
        ["otheracct"],
        ["legacy", "late", "tie-b", "tie-a"],
        [],
        ["early", "root", "byname", "bracketed", "legacy", "dupe", "dupechild", "late", "tie-b", "tie-a"],
        ["tie-a"],
    ]
    assert [f for f in reads if BODY_FIELDS.isdisjoint(f)] == [["name", "message_id", "in_reply_to"]] * 2


def test_imap_writeback_keeps_order_without_loading_bodies(conv: tuple[Any, list[list[str]]]) -> None:
    conversations, reads = conv
    rows = conversations.get_thread_communications("pub@x", "A", writeback_only=True)
    assert [r["name"] for r in rows] == EXPECTED
    assert all(BODY_FIELDS.isdisjoint(fields) for fields in reads)
    assert set(reads[-1]) == {"name", "sent_or_received", "message_id", "uid", "imap_folder"}
