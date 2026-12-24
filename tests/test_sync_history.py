"""Behavioral checks for complete-history sync: keyset thread paging, batched details, bounded deltas."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    NotFoundError,
    PolicyDeniedError,
    ValidationError,
)


class FakeFrappe:
    """In-memory frappe.get_all over plain tables with `in`, `>` and equality filters."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[str] = []
        self.module: Any = types.ModuleType("frappe")
        self.module.get_all = self.get_all
        self.module.session = types.SimpleNamespace(user="alice@acme.example")
        self.module.local = types.SimpleNamespace(response={})
        self.module.whitelist = lambda *_a, **_k: lambda fn: fn
        self.module.db = types.SimpleNamespace(sql=self.sql)

    def sql(self, query: str, *_args: Any) -> list[tuple[int]]:
        self.calls.append("seq")
        events = self.tables.get("Mail Event Log", [])
        return [(max((int(e["seq_id"]) for e in events), default=0),)]

    def get_all(
        self,
        doctype: str,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        order_by: str | None = None,
        limit_page_length: int | None = None,
        **_kwargs: Any,
    ) -> list[dict[str, Any]]:
        self.calls.append(doctype)
        rows = list(self.tables.get(doctype, []))
        for key, cond in (filters or {}).items():
            if isinstance(cond, list) and cond[0] == "in":
                rows = [r for r in rows if r.get(key) in cond[1]]
            elif isinstance(cond, list) and cond[0] == ">":
                rows = [r for r in rows if r.get(key) > cond[1]]
            else:
                rows = [r for r in rows if r.get(key) == cond]
        if order_by:
            field, direction = order_by.split()
            rows.sort(key=lambda r: r[field], reverse=direction == "desc")
        if limit_page_length:
            rows = rows[:limit_page_length]
        return [{f: r.get(f) for f in fields} if fields else dict(r) for r in rows]


def thread_row(thread_id: str, account: str, minute: int) -> dict[str, Any]:
    return {
        "name": thread_id,
        "thread_id": thread_id,
        "email_account": account,
        "root_communication": f"comm-{thread_id}",
        "subject": f"Subject {thread_id}",
        "snippet": "snippet",
        "participants_json": '["bob@acme.example"]',
        "last_message_at": f"2026-01-01 00:{minute % 60:02d}:00",
        "message_count": 1,
        "folder_state": "archived" if minute % 3 else "inbox",
        "split_category": "primary",
        "thread_rev": 1,
        "inbound_rev": 1,
        "claim_epoch": 0,
    }


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeFrappe, Any, Any, Any]:
    fake = FakeFrappe()
    monkeypatch.setitem(sys.modules, "frappe", fake.module)
    import mailclient.mail._core.conversations as conversations
    import mailclient.mail._core.events as events
    import mailclient.mail._core.sync_history as sync_history

    for mod in (conversations, events, sync_history):
        monkeypatch.setattr(mod, "frappe", fake.module)
    allowed = ["Support", "Archive-Only"]
    monkeypatch.setattr(sync_history, "get_allowed_account_names", lambda _user=None: allowed)
    monkeypatch.setattr(events, "get_allowed_account_names", lambda _user=None: allowed)
    monkeypatch.setattr(conversations, "get_active_account_names", lambda _user=None: ["Support"])
    return fake, conversations, events, sync_history


def seed_threads(fake: FakeFrappe) -> list[str]:
    ids = [f"msg-{i:04d}@acme.example" for i in range(1100)]
    ids += ["Support::raw-collision", "Archive-Only::raw-collision", "raw-collision"]
    accounts = ["Support", "Archive-Only"]
    rows = [thread_row(tid, accounts[i % 2], i) for i, tid in enumerate(ids)]
    rows += [thread_row(f"revoked-{i}", "Executive", i) for i in range(40)]
    fake.tables["Mail Thread State"] = rows
    fake.tables["Mail Event Log"] = [{"seq_id": 77}]
    fake.tables["Mail User Thread Flag"] = [
        {"thread_id": "raw-collision", "user": "alice@acme.example", "seen": 1, "starred": 1, "pinned": 0}
    ]
    fake.tables["Mail Proposal"] = [{"thread_id": "raw-collision", "status": "proposed"}]
    return sorted(ids)


def test_sync_threads_pages_every_allowed_thread_once(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, _events, sync_history = env
    expected = seed_threads(fake)

    seen: list[str] = []
    page_sizes: list[int] = []
    after = ""
    while True:
        fake.calls.clear()
        page = sync_history.list_sync_threads(after_thread_id=after, limit=500)
        assert fake.calls[0] == "seq", "as_of_seq is read before any row query"
        assert page["as_of_seq"] == 77
        page_sizes.append(len(page["threads"]))
        seen += [row["thread_id"] for row in page["threads"]]
        if page["next_after"] is None:
            break
        assert page["next_after"] == seen[-1]
        after = page["next_after"]

    assert page_sizes == [500, 500, 103]
    assert seen == expected
    assert not any(tid.startswith("revoked-") for tid in seen)


def test_sync_threads_exact_page_has_no_dangling_cursor(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, _events, sync_history = env
    fake.tables["Mail Thread State"] = [thread_row(f"t{i:03d}", "Support", i) for i in range(500)]
    page = sync_history.list_sync_threads()
    assert len(page["threads"]) == 500
    assert page["next_after"] is None


def test_sync_threads_clamps_limit(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, _events, sync_history = env
    seed_threads(fake)
    assert len(sync_history.list_sync_threads(limit=0)["threads"]) == 1
    assert len(sync_history.list_sync_threads(limit=10_000)["threads"]) == 500


def test_sync_threads_without_accounts_is_empty(
    env: tuple[FakeFrappe, Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, _conversations, _events, sync_history = env
    seed_threads(fake)
    monkeypatch.setattr(sync_history, "get_allowed_account_names", lambda _user=None: [])
    assert sync_history.list_sync_threads() == {"threads": [], "next_after": None, "as_of_seq": 77}


def test_sync_row_matches_inbox_row(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, conversations, _events, sync_history = env
    seed_threads(fake)
    fake.calls.clear()
    listed = conversations.list_conversations(folder="all", query="raw-collision")
    assert fake.calls[0] == "seq", "list_conversations reads latest_seq before rows"
    by_id = {row["thread_id"]: row for row in listed["conversations"]}
    synced = {row["thread_id"]: row for row in sync_history.list_sync_threads(after_thread_id="msg-1099@acme.example")["threads"]}
    collision = synced["raw-collision"]
    assert collision == by_id["raw-collision"]
    assert (collision["seen"], collision["starred"], collision["pending_proposals"]) == (True, True, 1)
    assert collision["imap_folder"] == ""


def test_batch_collapses_only_missing_and_denied(
    env: tuple[FakeFrappe, Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake, _conversations, _events, sync_history = env
    calls: list[tuple[str, str, bool]] = []
    memos: list[dict[str, Any]] = []

    def detail(
        *, thread_id: str, user: str, include_linked_context: bool, headers_by_account: dict[str, Any]
    ) -> dict[str, Any]:
        calls.append((thread_id, user, include_linked_context))
        memos.append(headers_by_account)
        if thread_id == "gone":
            raise NotFoundError("gone")
        if thread_id == "revoked":
            raise AccountAccessDeniedError("revoked")
        if thread_id == "policy":
            raise PolicyDeniedError("policy")
        return {"thread_id": thread_id}

    monkeypatch.setattr(sync_history, "get_conversation_detail", detail)
    result = sync_history.get_conversations_batch(thread_ids=["b", "gone", "a", "revoked"])
    assert result == {"details": [{"thread_id": "b"}, {"thread_id": "a"}], "missing": ["gone", "revoked"]}
    assert calls[0] == ("b", "alice@acme.example", False)
    assert memos[0] == {} and all(m is memos[0] for m in memos[:4])

    with pytest.raises(PolicyDeniedError):
        sync_history.get_conversations_batch(thread_ids=["policy"])
    assert memos[4] is not memos[0], "header rows never outlive one batch call"


@pytest.mark.parametrize(
    "bad",
    [None, "a", [], [f"t{i}" for i in range(21)], ["a", "a"], ["a", ""], ["a", 3], {"a": 1}],
)
def test_batch_rejects_invalid_ids(env: tuple[FakeFrappe, Any, Any, Any], bad: Any) -> None:
    _fake, _conversations, _events, sync_history = env
    with pytest.raises(ValidationError):
        sync_history.get_conversations_batch(thread_ids=bad)


def test_batch_route_reports_bad_json_as_validation_error(env: tuple[FakeFrappe, Any, Any, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    fake, _conversations, _events, _sync_history = env
    import mailclient.mail.http.routes as routes

    monkeypatch.setattr(routes, "frappe", fake.module)
    result = routes.get_conversations_batch(thread_ids="[not json")
    assert result["ok"] is False
    assert result["error"]["code"] == "VALIDATION_ERROR"
    assert fake.module.local.response["http_status_code"] == 400


def test_deltas_page_past_overlap_window_until_drained(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, events, _sync_history = env
    fake.tables["Mail Event Log"] = [
        {
            "seq_id": seq,
            "op_id": f"op_{seq}",
            "email_account": "Executive" if seq % 10 == 0 else "Support",
            "thread_id": "t",
            "event_type": "triage",
            "actor_user": "alice@acme.example",
            "via": "human_ui",
            "payload_json": "{}",
        }
        for seq in range(1, 1001)
    ]
    since = 0
    seen_ops: list[str] = []
    pages = 0
    while True:
        page = events.get_deltas_since(since_seq=since, limit=1, seen_op_ids=seen_ops[-64:])
        pages += 1
        assert len(page["events"]) <= 100
        seen_ops += [e["op_id"] for e in page["events"]]
        if not page["has_more"]:
            break
        assert page["latest_seq"] > since, "a full page always advances past the overlap window"
        since = page["latest_seq"]
        assert pages < 50

    assert seen_ops == [f"op_{s}" for s in range(1, 1001) if s % 10]
    assert len(events.get_deltas_since(since_seq=0, limit=10_000)["events"]) == 500


def test_contract_and_mcp_expose_new_operations(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, _events, _sync_history = env
    seed_threads(fake)
    from mailclient.mail.http.shapes import CONTRACT_SCHEMA
    from mailclient.mail.mcp import server

    ops = {op["name"]: op for op in CONTRACT_SCHEMA["operations"]}
    assert (ops["list_sync_threads"]["method"], ops["list_sync_threads"]["tier"]) == ("GET", "read_only")
    assert (ops["get_conversations_batch"]["method"], ops["get_conversations_batch"]["tier"]) == (
        "POST",
        "read_only",
    )
    assert ops["get_deltas"]["input_schema"]["properties"]["limit"]["minimum"] == 100
    page = server._dispatch_tool("mail.list_sync_threads", {"after_thread_id": "raw-collision", "limit": 2})
    assert [row["thread_id"] for row in page["threads"]] == []
    assert page["next_after"] is None
    with pytest.raises(ValidationError):
        server._dispatch_tool("mail.get_conversations_batch", {"thread_ids": []})


def test_first_page_watermark_replays_thread_created_mid_walk(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, events, sync_history = env
    fake.tables["Mail Thread State"] = [thread_row(f"t{i:03d}", "Support", i) for i in range(4)]

    def log(seq: int, thread_id: str) -> dict[str, Any]:
        return {
            "seq_id": seq,
            "op_id": f"op_{seq}",
            "email_account": "Support",
            "thread_id": thread_id,
            "event_type": "triage",
            "actor_user": "alice@acme.example",
            "via": "human_ui",
            "payload_json": "{}",
        }

    fake.tables["Mail Event Log"] = [log(740, "t000")]
    first = sync_history.list_sync_threads(limit=2)
    assert (first["as_of_seq"], first["next_after"]) == (740, "t001")

    fake.tables["Mail Thread State"].append(thread_row("a-new", "Support", 0))
    fake.tables["Mail Event Log"] += [log(741, "a-new")] + [log(seq, "t003") for seq in range(742, 813)]
    tail = sync_history.list_sync_threads(after_thread_id=first["next_after"], limit=2)
    assert tail["as_of_seq"] == 812
    assert "a-new" not in [row["thread_id"] for row in first["threads"] + tail["threads"]]

    from_first = events.get_deltas_since(since_seq=first["as_of_seq"], limit=500)
    from_last = events.get_deltas_since(since_seq=tail["as_of_seq"], limit=500)
    assert ("a-new", 741) in [(e["thread_id"], e["seq_id"]) for e in from_first["events"]]
    assert "a-new" not in [e["thread_id"] for e in from_last["events"]]


def _event(seq: int, thread_id: str) -> dict[str, Any]:
    return {
        "seq_id": seq,
        "op_id": f"op_{seq}",
        "email_account": "Support",
        "thread_id": thread_id,
        "event_type": "triage",
        "actor_user": "alice@acme.example",
        "via": "human_ui",
        "payload_json": "{}",
    }


def test_late_commit_below_overlap_is_recovered_by_next_full_walk(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, events, sync_history = env
    fake.tables["Mail Thread State"] = [thread_row(f"t{i:03d}", "Support", i) for i in range(3)]
    fake.tables["Mail Event Log"] = [_event(seq, "t000") for seq in range(1, 101)]
    first_walk = sync_history.list_sync_threads(limit=2)
    first_walk_tail = sync_history.list_sync_threads(after_thread_id=first_walk["next_after"], limit=2)
    assert first_walk["as_of_seq"] == 100
    assert first_walk_tail["next_after"] is None

    fake.tables["Mail Event Log"] += [_event(seq, "t000") for seq in range(102, 166)]
    caught_up = events.get_deltas_since(since_seq=first_walk["as_of_seq"], limit=500)
    assert (caught_up["latest_seq"], caught_up["has_more"]) == (165, False)

    # Seq 101 was allocated before 102..165 but its transaction commits only now.
    fake.tables["Mail Event Log"].append(_event(101, "t002"))
    fake.tables["Mail Thread State"][2].update(folder_state="trashed", thread_rev=2)
    after_late_commit = events.get_deltas_since(since_seq=caught_up["latest_seq"], limit=500)
    assert [e["seq_id"] for e in after_late_commit["events"]] == list(range(102, 166))

    rewalk = sync_history.list_sync_threads(limit=500)
    late_row = next(row for row in rewalk["threads"] if row["thread_id"] == "t002")
    assert (late_row["folder_state"], late_row["thread_rev"]) == ("trashed", 2)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("mail.list_sync_threads", {"limit": "many"}),
        ("mail.list_sync_threads", {"limit": 2.5}),
        ("mail.list_sync_threads", {"limit": True}),
        ("mail.get_deltas", {"since_seq": 0, "limit": "x"}),
        ("mail.get_deltas", {"since_seq": "abc"}),
        ("mail.get_deltas", {"since_seq": -1}),
        ("mail.get_deltas", {"since_seq": [1]}),
    ],
)
def test_mcp_rejects_malformed_sync_integers(env: tuple[FakeFrappe, Any, Any, Any], tool: str, args: dict[str, Any]) -> None:
    from mailclient.mail.mcp import server

    with pytest.raises(ValidationError):
        server._dispatch_tool(tool, args)


def test_http_reports_malformed_sync_integers_as_validation_errors(env: tuple[FakeFrappe, Any, Any, Any]) -> None:
    fake, _conversations, _events, _sync_history = env
    fake.tables["Mail Event Log"] = [_event(seq, "t000") for seq in range(1, 4)]
    from mailclient.mail.http import routes

    outcomes = [
        routes.list_sync_threads(limit="ten"),
        routes.get_deltas(since_seq="1.5"),
        routes.get_deltas(since_seq="0", limit="lots"),
        routes.get_deltas(since_seq="0", seen_op_ids="[not json"),
        routes.get_deltas(since_seq="0", seen_op_ids='{"op": 1}'),
    ]
    assert [(o["ok"], o["error"]["code"]) for o in outcomes] == [(False, "VALIDATION_ERROR")] * 5
    ok = routes.get_deltas(since_seq="1", limit="100", seen_op_ids='["op_2"]')
    assert [e["seq_id"] for e in ok["data"]["events"]] == [1, 3]


def test_detail_reuses_sanitized_message_body(
    env: tuple[FakeFrappe, Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, conversations, _, _ = env
    state = types.SimpleNamespace(
        **thread_row("T", "Support", 1), snooze_until=None, reply_reminder_at=None,
        reply_reminder_active=False, last_triage_op_id=None, claim_holder=None, claim_kind=None,
    )
    fake.module.db.exists = lambda *_: True
    fake.module.get_doc = lambda *_: state
    monkeypatch.setattr(conversations, "assert_account_access", lambda *_a, **_kw: None)
    comm = {"name": "C", "content": "<p>visible</p><script>unsafe()</script>"}
    monkeypatch.setattr(conversations, "get_thread_communications", lambda *_: [comm])

    detail = conversations.get_conversation_detail(thread_id="T", include_linked_context=False)
    [message] = detail["messages"]
    assert message["body_html"] == "<p>visible</p>"
    assert message["body_html"] is message["untrusted_content"]["body_html"]
