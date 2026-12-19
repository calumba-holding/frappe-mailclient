"""Draft lifecycle: exhaustive transition table and fake-Frappe race traces for every draft writer."""

from __future__ import annotations

import copy
import json
import sys
import types
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    MailClientError,
    TransactionLostError,
)
from mailclient.mail._core.triage_policy import (
    DRAFT_EVENTS,
    DRAFT_STATES,
    DRAFT_STATES_INVALIDATED_BY_INBOUND,
    transition_draft,
)

V = "VALIDATION_ERROR"
H = "HUMAN_SEAL_REQUIRED"
S = "STALE_REVISION"

STATE_COLUMNS = ("editing", "proposed", "queued_undo", "sending", "sent", "stale", "discarded")
EXPECTED_MATRIX: dict[str, tuple[str, ...]] = {
    "human_save": ("editing", "editing", S, V, V, "editing", V),
    "agent_save": ("proposed", "proposed", H, V, V, "proposed", V),
    "agent_propose": ("editing", "proposed", "queued_undo", V, V, "stale", V),
    "human_patch": ("editing", "proposed", S, V, V, "stale", V),
    "agent_patch": ("editing", "proposed", H, V, V, "stale", V),
    "seal": ("queued_undo", "queued_undo", V, V, V, V, V),
    "cancel": (V, V, "editing", V, V, V, V),
    "inbound": ("stale", "stale", "stale", V, V, "stale", V),
    "release": (V, V, "sent", V, "sent", V, V),
    "block": (V, V, "stale", V, V, V, V),
}


def _outcome(state: object, event: Any) -> str:
    try:
        return transition_draft(state, event)
    except MailClientError as exc:
        return exc.code


def test_transition_table_is_exhaustive_over_every_state_and_event() -> None:
    assert DRAFT_STATES == STATE_COLUMNS
    assert set(DRAFT_EVENTS) == set(EXPECTED_MATRIX)
    actual = {event: tuple(_outcome(s, event) for s in STATE_COLUMNS) for event in DRAFT_EVENTS}
    assert actual == EXPECTED_MATRIX


@pytest.mark.parametrize("raw", ["", None, "Queued_Undo", "deleted", 3])
def test_unknown_state_is_rejected_for_every_event(raw: object) -> None:
    for event in DRAFT_EVENTS:
        assert _outcome(raw, event) == V


def test_queued_undo_only_leaves_by_cancel_inbound_release_or_block() -> None:
    exits = {e for e in DRAFT_EVENTS if _outcome("queued_undo", e) not in ("queued_undo", V, H, S)}
    assert exits == {"cancel", "inbound", "release", "block"}


def test_inbound_db_filter_is_derived_from_the_table() -> None:
    assert DRAFT_STATES_INVALIDATED_BY_INBOUND == ("editing", "proposed", "queued_undo")


# --- fake Frappe with snapshot reads, locking reads, commit and rollback ---

ALICE = "alice@acme.example"
ACCOUNT = "Alice Inbox"
THREAD = "THREAD-1"
DRAFT = "DRAFT-1"


class FakeDoc:
    def __init__(self, store: FakeStore, doctype: str, data: dict[str, Any]) -> None:
        self.__dict__["_store"] = store
        self.__dict__["doctype"] = doctype
        self.__dict__.update(data)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def _fields(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_") and k != "doctype"}

    def update(self, fields: dict[str, Any]) -> None:
        self.__dict__.update(fields)

    def insert(self, *, ignore_permissions: bool = False) -> FakeDoc:
        _ = ignore_permissions
        store: FakeStore = self.__dict__["_store"]
        if "name" not in self.__dict__:
            if self.client_draft_key and any(
                d["client_draft_key"] == self.client_draft_key for d in store.latest.get("Mail Draft", {}).values()
            ):
                raise sys.modules["frappe"].UniqueValidationError()
            prefix = {"Mail Draft": "DRAFT", "Communication": "COMM", "Email Queue": "EQ"}[self.doctype]
            self.__dict__["name"] = f"{prefix}-{len(store.latest.get(self.doctype, {})) + 1}"
        store.write(self.doctype, self._fields())
        return self

    def save(self, *, ignore_permissions: bool = False) -> FakeDoc:
        return self.insert(ignore_permissions=ignore_permissions)


class FakeStore:
    """`latest` is what locking reads and writes see; `snapshot` is what plain reads see.

    Like InnoDB REPEATABLE READ, the snapshot is taken by the first plain read of a transaction, and
    locking reads neither take it nor see it.
    """

    def __init__(self) -> None:
        self.committed: dict[str, dict[str, dict[str, Any]]] = {}
        self.latest: dict[str, dict[str, dict[str, Any]]] = {}
        self._snapshot: dict[str, dict[str, dict[str, Any]]] | None = None
        self.locked: list[str] = []
        self.errors: list[str] = []
        self.fail_on_insert: str | None = None
        self.while_waiting_for_lock: list[Callable[[], None]] = []
        self.savepoints: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}

    @property
    def snapshot(self) -> dict[str, dict[str, dict[str, Any]]]:
        if self._snapshot is None:
            self._snapshot = copy.deepcopy(self.committed)
        return self._snapshot

    def lock(self, name: str) -> None:
        """Commits other transactions make while this one waits for its first lock."""
        while self.while_waiting_for_lock:
            self.while_waiting_for_lock.pop(0)()
        self.locked.append(name)

    def write(self, doctype: str, row: dict[str, Any]) -> None:
        if doctype == self.fail_on_insert:
            raise RuntimeError(f"{doctype} insert failed")
        self.latest.setdefault(doctype, {})[str(row["name"])] = copy.deepcopy(row)

    def begin(self) -> None:
        self._snapshot = None

    def commit(self) -> None:
        self.committed = copy.deepcopy(self.latest)
        self._snapshot = None

    def savepoint(self, name: str) -> None:
        self.savepoints[name] = copy.deepcopy(self.latest)

    def rollback(self, *, save_point: str | None = None) -> None:
        if save_point is not None:
            self.latest = copy.deepcopy(self.savepoints[save_point])
            return
        self.latest = copy.deepcopy(self.committed)
        self._snapshot = None

    def concurrent_commit(self, doctype: str, name: str, **fields: Any) -> None:
        """Another transaction commits after this one took its snapshot."""
        self.committed[doctype][name].update(fields)
        self.latest[doctype][name].update(fields)

    def concurrent_grant(self, user: str, granted: bool) -> None:
        for db in (self.committed, self.latest):
            grants = db.setdefault("Grant", {})
            if granted:
                grants[user] = {"name": user}
            else:
                grants.pop(user, None)

    def row(self, doctype: str, name: str) -> dict[str, Any]:
        return self.latest[doctype][name]


class Grants:
    """Account grants live in the store, so a stale snapshot sees a stale grant."""

    def __init__(self, store: FakeStore) -> None:
        self.store = store

    def add(self, user: str) -> None:
        self.store.concurrent_grant(user, True)

    def discard(self, user: str) -> None:
        self.store.concurrent_grant(user, False)


def _install_frappe(monkeypatch: pytest.MonkeyPatch, store: FakeStore) -> Any:
    fake: Any = types.ModuleType("frappe")
    fake.session = types.SimpleNamespace(user=ALICE)
    fake.UniqueValidationError = type("UniqueValidationError", (Exception,), {})

    class DB:
        @staticmethod
        def exists(doctype: str, name: Any = None) -> bool:
            return str(name) in store.latest.get(doctype, {})

        @staticmethod
        def get_value(doctype: str, filters: Any, fieldname: Any = None, **_kw: Any) -> Any:
            if doctype == "Mail Draft" and isinstance(filters, dict):
                return next(
                    (
                        row[fieldname]
                        for row in store.snapshot["Mail Draft"].values()
                        if row["client_draft_key"] == filters["client_draft_key"]
                    ),
                    None,
                )
            if doctype == "Communication" and fieldname == "message_id":
                return "root@example.com"
            return store.snapshot.get(doctype, {}).get(str(filters), {}).get(fieldname)

        @staticmethod
        def set_value(doctype: str, filters: dict[str, Any] | str, fieldname: str, value: Any, **kw: Any) -> None:
            if isinstance(filters, str):
                filters = {"name": filters}
            for name, row in store.latest.get(doctype, {}).items():
                if all(row.get(k) == v for k, v in filters.items()):
                    store.lock(name)
                    row[fieldname] = value

        @staticmethod
        def sql(query: str, values: Any = None, **_kw: Any) -> Any:
            assert "FOR UPDATE" in query
            assert query.count("%s") == len(values), "one scalar per placeholder, no driver tuple expansion"
            if "thread_id = %s" in query:
                thread_id, *states = values
                rows = sorted(
                    name
                    for name, row in store.latest.get("Mail Draft", {}).items()
                    if row["thread_id"] == thread_id and row["draft_state"] in states
                )
            else:
                doctype = "Mail Thread State" if "tabMail Thread State" in query else "Mail Draft"
                rows = [name for name in values if name in store.latest.get(doctype, {})]
            for name in rows:
                store.lock(name)
            return [(name,) for name in rows]

        commit = staticmethod(store.commit)
        rollback = staticmethod(store.rollback)
        savepoint = staticmethod(store.savepoint)

    def get_doc(arg: Any, name: str | None = None, *, for_update: bool = False) -> FakeDoc:
        if isinstance(arg, dict):
            data = dict(arg)
            return FakeDoc(store, str(data.pop("doctype")), data)
        if for_update:
            store.lock(str(name))
            return FakeDoc(store, arg, copy.deepcopy(store.latest[arg][str(name)]))
        return FakeDoc(store, arg, copy.deepcopy(store.snapshot[arg][str(name)]))

    def matches(row: dict[str, Any], field: str, op: str, value: Any) -> bool:
        if op == "is":
            return bool(row.get(field)) is (value == "set")
        if op == "<=":
            return row.get(field) is not None and bool(row[field] <= value)
        if op == "in":
            return row.get(field) in value
        assert op == "=", op
        return bool(row.get(field) == value)

    def get_all(doctype: str, **kw: Any) -> list[Any]:
        conditions = [(f, *(v if isinstance(v, list) else ["=", v])) for f, v in kw["filters"].items()]
        alternatives = kw.get("or_filters") or []
        rows = sorted(
            (
                row
                for row in store.snapshot.get(doctype, {}).values()
                if all(matches(row, *c) for c in conditions)
                and (not alternatives or any(matches(row, *c) for c in alternatives))
            ),
            key=lambda row: str(row["name"]),
        )
        if kw.get("pluck"):
            return [row[kw["pluck"]] for row in rows]
        return [{f: row.get(f) for f in kw["fields"]} for row in rows]

    fake.db = DB()
    fake.get_doc = get_doc
    fake.get_all = get_all
    fake.log_error = lambda title=None, message=None: store.errors.append(str(title))
    monkeypatch.setitem(sys.modules, "frappe", fake)
    return fake


class World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = FakeStore()
        _install_frappe(monkeypatch, self.store)
        for mod in ("mailclient.mail._core.compose", "mailclient.mail._core.proposals"):
            sys.modules.pop(mod, None)
        import mailclient.mail._core.compose as compose
        import mailclient.mail._core.proposals as proposals

        self.compose = compose
        self.events: list[dict[str, Any]] = []
        self.proposals: list[dict[str, Any]] = []
        self.agents = {"agent@acme.example"}
        self.granted = Grants(self.store)
        self.policy = "apply"

        def access(acct: str, *, user: str | None = None, require_outgoing: bool = False) -> dict[str, Any]:
            _ = require_outgoing
            if str(user) not in self.store.snapshot.get("Grant", {}):
                raise AccountAccessDeniedError(f"{user} lost access to {acct}.")
            return {"email_id": "alice@acme.example", "signature": ""}

        monkeypatch.setattr(compose, "assert_account_access", access)
        monkeypatch.setattr(compose, "is_agent_user", lambda u: u in self.agents)
        monkeypatch.setattr(compose, "check_op_policy", lambda **_kw: self.policy)
        monkeypatch.setattr(compose, "record_event", lambda **kw: self.events.append(kw))
        monkeypatch.setattr(compose, "record_db_write", lambda **_kw: None)
        monkeypatch.setattr(
            proposals, "create_proposal", lambda **kw: self.proposals.append(kw) or {"name": "P-1"}
        )
        monkeypatch.setattr(compose, "_now_utc", lambda: self.now)
        from datetime import UTC, datetime

        self.now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
        self.store.latest = {
            "Grant": {ALICE: {"name": ALICE}},
            "Mail Thread State": {
                THREAD: {
                    "name": THREAD,
                    "email_account": ACCOUNT,
                    "thread_rev": 1,
                    "inbound_rev": 1,
                    "root_communication": "COMM-ROOT",
                    "claim_holder": None,
                    "claim_kind": None,
                    "claim_expires_at": None,
                    "subject": "Hello",
                }
            },
            "Mail Draft": {},
        }
        self.store.commit()
        self.store.begin()

    def tx(self) -> None:
        self.store.commit()
        self.store.begin()

    def draft(self) -> dict[str, Any]:
        return self.store.row("Mail Draft", DRAFT)

    def sent_rows(self, doctype: str) -> list[dict[str, Any]]:
        return list(self.store.latest.get(doctype, {}).values())

    def save(self, body: str = "<p>v1</p>", **kw: Any) -> dict[str, Any]:
        result = self.compose.create_or_update_draft(
            email_account=ACCOUNT,
            thread_id=THREAD,
            recipients=["bob@example.com"],
            subject="Re: Hello",
            body_html=body,
            **kw,
        )
        self.tx()
        return result

    def sealed_draft(self) -> dict[str, Any]:
        assert self.save()["name"] == DRAFT
        sealed = self.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
        self.tx()
        assert sealed["draft_state"] == "queued_undo"
        return sealed

    def due(self) -> None:
        from datetime import timedelta

        self.now = self.now + timedelta(seconds=30)

    def run_scheduler(self) -> int:
        self.store.begin()
        released = self.compose.process_due_sealed_drafts()
        self.tx()
        return int(released)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    yield World(monkeypatch)
    sys.modules.pop("mailclient.mail._core.compose", None)
    sys.modules.pop("mailclient.mail._core.proposals", None)


SEAL_FIELDS = ("sealed_by", "sealed_at", "sealed_sha256", "send_after")
CLIENT_ID = "81a98a49-de4a-45b1-b591-cb996597d851"


def test_retry_creates_once_and_preserves_newer_edits(world: World) -> None:
    def save(revision: int, body: str = "first") -> dict[str, Any]:
        return world.save(body, client_draft_id=CLIENT_ID, client_draft_revision=revision)

    original = save(1)
    assert save(1) == save(3) == original
    assert len(world.events) == 1
    for rev in (2, 3):
        with pytest.raises(MailClientError, match="newer edit"):
            save(rev, "out of order")
    changed = save(4, "changed")
    assert changed["name"] == original["name"]
    assert changed["body_html"] == "changed" and changed["draft_revision"] == 2
    world.save("manual edit", draft_id=original["name"])
    with pytest.raises(MailClientError, match="has changed"):
        save(5, "old queued create")
    assert world.draft()["body_html"] == "manual edit"
    assert len(world.sent_rows("Mail Draft")) == 1


def test_racing_client_draft_creation_recovers_unique_index_winner(world: World) -> None:
    stale = copy.deepcopy(world.store.snapshot)
    original = world.save(client_draft_id=CLIENT_ID, client_draft_revision=1)
    world.store._snapshot = stale
    with pytest.raises(MailClientError, match="Save again") as error:
        world.save(client_draft_id=CLIENT_ID, client_draft_revision=1)
    assert error.value.http_status == 409
    world.tx()
    assert world.save(client_draft_id=CLIENT_ID, client_draft_revision=1) == original
    assert len(world.sent_rows("Mail Draft")) == len(world.events) == 1


def test_client_draft_identity_is_scoped_and_closes_at_seal(world: World) -> None:
    first = world.save(client_draft_id=CLIENT_ID, client_draft_revision=1)
    world.granted.add("other@example.org")
    other = world.save(client_draft_id=CLIENT_ID, client_draft_revision=1, user="other@example.org")
    assert other["name"] != first["name"]
    world.compose.seal_and_queue_draft(draft_id=first["name"])
    world.tx()
    with pytest.raises(MailClientError):
        world.save(client_draft_id=CLIENT_ID, client_draft_revision=2)
    assert world.draft()["draft_state"] == "queued_undo"
    assert len(world.sent_rows("Mail Draft")) == 2


@pytest.mark.parametrize("client_id, revision", [(CLIENT_ID, None), (None, 1), ("bad-id", 1), (CLIENT_ID, 0), (CLIENT_ID, True)])
def test_invalid_client_draft_token_cannot_create_a_draft(world: World, client_id: str | None, revision: int | None) -> None:
    with pytest.raises(MailClientError):
        world.save(client_draft_id=client_id, client_draft_revision=revision)
    assert not world.sent_rows("Mail Draft")


def _seal(row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(row.get(f) for f in SEAL_FIELDS)


def test_delayed_offline_resave_cannot_touch_a_queued_draft(world: World) -> None:
    world.sealed_draft()
    before = copy.deepcopy(world.draft())
    with pytest.raises(MailClientError) as exc:
        world.save("<p>offline edit from an hour ago</p>", draft_id=DRAFT, user=ALICE)
    assert exc.value.code == S
    world.store.rollback()
    assert world.draft() == before
    assert world.run_scheduler() == 0
    world.due()
    assert world.run_scheduler() == 1
    assert world.draft()["draft_state"] == "sent"


def test_human_and_agent_patches_and_agent_saves_are_rejected_on_queued_draft(world: World) -> None:
    world.sealed_draft()
    world.granted.add("agent@acme.example")
    before = copy.deepcopy(world.draft())
    attempts = [
        (
            S,
            lambda: world.compose.patch_draft_block(
                draft_id=DRAFT, target_block_id="b1", new_html="<p>x</p>"
            ),
        ),
        (
            H,
            lambda: world.compose.patch_draft_block(
                draft_id=DRAFT,
                target_block_id="b1",
                new_html="<p>x</p>",
                user="agent@acme.example",
                via="mcp",
            ),
        ),
        (H, lambda: world.save("<p>agent</p>", draft_id=DRAFT, user="agent@acme.example", via="mcp")),
    ]
    for code, attempt in attempts:
        with pytest.raises(MailClientError) as exc:
            attempt()
        assert exc.value.code == code
        world.store.rollback()
        assert world.draft() == before


def test_agent_proposal_on_queued_draft_does_not_mutate_it(world: World) -> None:
    world.sealed_draft()
    before = copy.deepcopy(world.draft())
    world.policy = "propose"
    out = world.compose.patch_draft_block(
        draft_id=DRAFT, target_block_id="b1", new_html="<p>x</p>", user="agent@acme.example", via="mcp"
    )
    assert out["status"] == "proposed"
    assert world.draft() == before


def test_accepted_proposal_replay_against_queued_draft_is_rejected(world: World) -> None:
    world.sealed_draft()
    before = copy.deepcopy(world.draft())
    with pytest.raises(MailClientError) as exc:
        world.compose.patch_draft_block(
            draft_id=DRAFT, target_block_id="b1", new_html="<p>p</p>", expected_block_sha256=None, user=ALICE
        )
    assert exc.value.code == S
    world.store.rollback()
    assert world.draft() == before


def test_cancel_then_edit_then_reseal_is_the_only_way_to_change_a_sealed_draft(world: World) -> None:
    world.sealed_draft()
    cancelled = world.compose.cancel_queued_send(draft_id=DRAFT, user=ALICE)
    world.tx()
    assert cancelled["draft_state"] == "editing"
    assert _seal(world.draft()) == (None, None, None, None)
    world.save("<p>v2</p>", draft_id=DRAFT, user=ALICE)
    resealed = world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    assert resealed["draft_state"] == "queued_undo"
    world.due()
    assert world.run_scheduler() == 1
    assert [c["content"] for c in world.sent_rows("Communication")] == ["<p>v2</p>"]


def test_only_the_sealing_human_may_cancel(world: World) -> None:
    world.sealed_draft()
    world.granted.add("carol@acme.example")
    with pytest.raises(MailClientError) as exc:
        world.compose.cancel_queued_send(draft_id=DRAFT, user="carol@acme.example")
    assert exc.value.code == H
    with pytest.raises(MailClientError) as exc:
        world.compose.cancel_queued_send(draft_id=DRAFT, user="agent@acme.example", via="mcp")
    assert exc.value.code == H
    assert world.draft()["draft_state"] == "queued_undo"


@pytest.mark.parametrize(
    ("defect", "code"),
    [
        ("lost_grant", "ACCOUNT_ACCESS_DENIED"),
        ("hash", "SEAL_MISMATCH"),
        ("agent_sealer", H),
        ("inbound_drift", "COLLISION_BLOCKED"),
    ],
)
def test_scheduler_blocks_permanent_seal_defects_to_stale(world: World, defect: str, code: str) -> None:
    world.sealed_draft()
    if defect == "lost_grant":
        world.granted.discard(ALICE)
    elif defect == "hash":
        world.store.concurrent_commit("Mail Draft", DRAFT, body_html="<p>tampered</p>")
    elif defect == "agent_sealer":
        world.agents.add(ALICE)
    else:
        world.store.concurrent_commit("Mail Thread State", THREAD, inbound_rev=2)
    world.due()
    assert world.run_scheduler() == 0
    row = world.draft()
    assert row["draft_state"] == "stale"
    assert _seal(row) == (None, None, None, None)
    assert world.sent_rows("Communication") == []
    assert world.sent_rows("Email Queue") == []
    blocked = [e for e in world.events if e["payload"].get("blocked_reason")]
    assert [
        (e["event_type"], e["payload"]["blocked_reason"], e["payload"]["draft_state"]) for e in blocked
    ] == [("draft_updated", code, "stale")]
    assert world.store.errors == []
    world.events.clear()
    assert world.run_scheduler() == 0
    assert world.events == []


def test_transient_send_failure_rolls_back_and_stays_queued(world: World) -> None:
    world.sealed_draft()
    before = copy.deepcopy(world.draft())
    world.store.fail_on_insert = "Email Queue"
    world.due()
    assert world.run_scheduler() == 0
    assert world.draft() == before
    assert world.sent_rows("Communication") == []
    assert world.store.errors == ["Mailclient sealed draft release failed"]
    world.store.fail_on_insert = None
    assert world.run_scheduler() == 1
    assert world.draft()["draft_state"] == "sent"
    assert len(world.sent_rows("Email Queue")) == 1


def test_foreign_drafting_claim_is_transient_not_a_block(world: World) -> None:
    world.sealed_draft()
    world.store.concurrent_commit(
        "Mail Thread State",
        THREAD,
        claim_holder="carol@acme.example",
        claim_kind="drafting",
        claim_expires_at="2099-01-01 00:00:00",
    )
    world.due()
    assert world.run_scheduler() == 0
    assert world.draft()["draft_state"] == "queued_undo"
    assert world.draft()["sealed_by"] == ALICE


def test_stale_scheduler_snapshot_cannot_invalidate_a_newer_seal(world: World) -> None:
    world.sealed_draft()
    world.due()
    world.store.begin()
    due = world.compose.frappe.get_all(
        "Mail Draft",
        filters={"draft_state": "queued_undo"},
        or_filters=[
            ["send_after", "<=", world.compose._format_dt(world.now)],
            ["send_after", "is", "not set"],
        ],
        pluck="name",
    )
    assert due == [DRAFT]
    # Alice undoes, edits and re-seals with a fresh deadline after the scheduler listed the draft.
    world.store.concurrent_commit(
        "Mail Draft", DRAFT, draft_state="editing", sealed_by=None, sealed_sha256=None
    )
    world.store.concurrent_commit("Mail Draft", DRAFT, body_html="<p>v2</p>", blocks_json=json.dumps([]))
    doc = FakeDoc(world.store, "Mail Draft", copy.deepcopy(world.draft()))
    new_sha = world.compose._recompute_payload_hash(doc)
    later = world.compose._format_dt(world.now.replace(hour=11))
    world.store.concurrent_commit(
        "Mail Draft",
        DRAFT,
        draft_state="queued_undo",
        sealed_by=ALICE,
        sealed_sha256=new_sha,
        payload_sha256=new_sha,
        send_after=later,
    )
    world.granted.discard(ALICE)
    outcome = world.compose.release_sealed_draft(draft_id=DRAFT, via="system")
    assert outcome["status"] == "waiting_undo_window"
    assert world.draft()["draft_state"] == "queued_undo"
    assert world.draft()["sealed_sha256"] == new_sha


def test_release_reads_the_row_fresh_under_its_lock(world: World) -> None:
    world.sealed_draft()
    world.due()
    world.store.begin()
    world.store.concurrent_commit(
        "Mail Draft", DRAFT, draft_state="stale", sealed_by=None, sealed_sha256=None
    )
    with pytest.raises(MailClientError) as exc:
        world.compose.release_sealed_draft(draft_id=DRAFT, via="system")
    assert exc.value.code == V
    assert world.sent_rows("Communication") == []
    assert DRAFT in world.store.locked


def test_sent_replay_is_idempotent(world: World) -> None:
    world.sealed_draft()
    world.due()
    assert world.run_scheduler() == 1
    first = world.draft()["sent_communication"]
    again = world.compose.release_sealed_draft(draft_id=DRAFT, user=ALICE, force_immediate=True)
    assert again["status"] == "already_sent"
    assert again["communication"] == first
    assert len(world.sent_rows("Communication")) == 1
    assert len(world.sent_rows("Email Queue")) == 1


def test_human_release_permanent_defect_raises_without_blocking(world: World) -> None:
    world.sealed_draft()
    world.store.concurrent_commit("Mail Thread State", THREAD, inbound_rev=2)
    world.store.begin()
    with pytest.raises(MailClientError) as exc:
        world.compose.release_sealed_draft(draft_id=DRAFT, user=ALICE, force_immediate=True)
    assert exc.value.code == "COLLISION_BLOCKED"
    assert world.draft()["draft_state"] == "queued_undo"


def test_non_sealer_cannot_release_or_block(world: World) -> None:
    world.sealed_draft()
    world.granted.add("carol@acme.example")
    with pytest.raises(MailClientError) as exc:
        world.compose.release_sealed_draft(draft_id=DRAFT, user="carol@acme.example", force_immediate=True)
    assert exc.value.code == H
    assert world.draft()["draft_state"] == "queued_undo"


def test_inbound_invalidation_clears_live_seal_and_surfaces_block(world: World) -> None:
    world.sealed_draft()
    world.store.latest["Mail Draft"]["DRAFT-2"] = {**copy.deepcopy(world.draft()), "name": "DRAFT-2"}
    world.store.latest["Mail Draft"]["DRAFT-2"].update(
        draft_state="editing", sealed_by=None, sealed_at=None, sealed_sha256=None, send_after=None
    )
    world.store.latest["Mail Draft"]["DRAFT-3"] = {**copy.deepcopy(world.draft()), "name": "DRAFT-3"}
    world.store.latest["Mail Draft"]["DRAFT-3"].update(draft_state="sent", sent_communication="COMM-OLD")
    sent_before = copy.deepcopy(world.store.latest["Mail Draft"]["DRAFT-3"])
    world.tx()
    world.events.clear()
    world.compose.invalidate_thread_drafts(thread_id=THREAD)
    world.tx()
    assert world.draft()["draft_state"] == "stale"
    assert _seal(world.draft()) == (None, None, None, None)
    assert world.store.row("Mail Draft", "DRAFT-2")["draft_state"] == "stale"
    assert world.store.row("Mail Draft", "DRAFT-3") == sent_before
    assert [(e["payload"]["draft_id"], e["payload"]["blocked_reason"]) for e in world.events] == [
        (DRAFT, "COLLISION_BLOCKED")
    ]
    world.due()
    assert world.run_scheduler() == 0
    assert world.sent_rows("Communication") == []


def test_stale_draft_needs_explicit_resave_before_seal(world: World) -> None:
    world.sealed_draft()
    world.store.concurrent_commit("Mail Thread State", THREAD, inbound_rev=2)
    world.compose.invalidate_thread_drafts(thread_id=THREAD)
    world.tx()
    with pytest.raises(MailClientError) as exc:
        world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    assert exc.value.code == V
    world.store.rollback()
    resaved = world.save("<p>reviewed</p>", draft_id=DRAFT, user=ALICE)
    assert (resaved["draft_state"], resaved["base_inbound_rev"]) == ("editing", 2)
    assert world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)["draft_state"] == "queued_undo"


def test_agent_cannot_seal_and_seal_needs_a_deadline(world: World) -> None:
    world.save()
    name = DRAFT
    with pytest.raises(MailClientError) as exc:
        world.compose.seal_and_queue_draft(draft_id=name, user="agent@acme.example", via="mcp")
    assert exc.value.code == H
    sealed = world.compose.seal_and_queue_draft(draft_id=name, user=ALICE, undo_window_seconds=0)
    assert sealed["send_after"] is not None


def test_scheduler_scans_and_blocks_a_queued_draft_without_deadline(world: World) -> None:
    world.sealed_draft()
    world.store.concurrent_commit("Mail Draft", DRAFT, send_after=None)
    assert world.run_scheduler() == 0
    assert world.draft()["draft_state"] == "stale"
    assert [e["payload"]["blocked_reason"] for e in world.events if e["payload"].get("blocked_reason")] == [H]
    assert world.sent_rows("Communication") == []


def test_release_reads_inbound_rev_under_the_thread_lock_not_an_old_snapshot(world: World) -> None:
    world.sealed_draft()
    world.store.concurrent_commit("Mail Thread State", THREAD, inbound_rev=2)
    world.compose.invalidate_thread_drafts(thread_id=THREAD)
    world.tx()
    world.save("<p>rebased</p>", draft_id=DRAFT, user=ALICE)
    world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    world.due()
    world.store.snapshot["Mail Thread State"][THREAD]["inbound_rev"] = 1
    assert world.compose.release_sealed_draft(draft_id=DRAFT, via="system")["status"] == "sent"
    assert world.draft()["base_inbound_rev"] == 2


def test_seal_cancel_and_release_bump_revision_while_hash_stays_content_only(world: World) -> None:
    assert world.save()["draft_revision"] == 1
    first = world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    cancelled = world.compose.cancel_queued_send(
        draft_id=DRAFT, expected_draft_revision=first["draft_revision"], user=ALICE
    )
    world.tx()
    second = world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    assert (first["draft_revision"], cancelled["draft_revision"], second["draft_revision"]) == (2, 3, 4)
    assert second["sealed_sha256"] == first["sealed_sha256"] == second["payload_sha256"]
    world.due()
    assert world.run_scheduler() == 1
    assert (world.draft()["draft_state"], world.draft()["draft_revision"]) == ("sent", 5)


def test_delayed_undo_and_send_now_from_an_identical_earlier_seal_are_rejected(world: World) -> None:
    old = world.sealed_draft()
    world.compose.cancel_queued_send(
        draft_id=DRAFT, expected_draft_revision=old["draft_revision"], user=ALICE
    )
    world.tx()
    world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    current = copy.deepcopy(world.draft())
    assert current["sealed_sha256"] == old["sealed_sha256"]
    for stale in (
        lambda: world.compose.cancel_queued_send(
            draft_id=DRAFT, expected_draft_revision=old["draft_revision"], user=ALICE
        ),
        lambda: world.compose.release_sealed_draft(
            draft_id=DRAFT, expected_draft_revision=old["draft_revision"], force_immediate=True, user=ALICE
        ),
    ):
        with pytest.raises(MailClientError) as exc:
            stale()
        assert (exc.value.code, exc.value.http_status) == (S, 409)
        assert exc.value.details == {
            "expected_draft_revision": old["draft_revision"],
            "actual_draft_revision": current["draft_revision"],
        }
        world.store.rollback()
        assert world.draft() == current
    assert world.sent_rows("Communication") == []
    sent = world.compose.release_sealed_draft(
        draft_id=DRAFT, expected_draft_revision=current["draft_revision"], force_immediate=True, user=ALICE
    )
    assert sent["status"] == "sent"


def test_commands_captured_before_inbound_invalidation_and_reseal_are_rejected(world: World) -> None:
    old = world.sealed_draft()
    world.store.concurrent_commit("Mail Thread State", THREAD, inbound_rev=2)
    world.compose.invalidate_thread_drafts(thread_id=THREAD)
    world.tx()
    world.save("<p>v1</p>", draft_id=DRAFT, user=ALICE)
    world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    with pytest.raises(MailClientError) as exc:
        world.compose.cancel_queued_send(
            draft_id=DRAFT, expected_draft_revision=old["draft_revision"], user=ALICE
        )
    assert exc.value.code == S
    world.store.rollback()
    assert world.draft()["draft_state"] == "queued_undo"


def test_early_send_now_waits_with_current_revision_and_conflicts_with_stale_one(world: World) -> None:
    sealed = world.sealed_draft()
    before = copy.deepcopy(world.draft())
    waiting = world.compose.release_sealed_draft(
        draft_id=DRAFT, expected_draft_revision=sealed["draft_revision"], user=ALICE
    )
    assert waiting["status"] == "waiting_undo_window"
    assert world.draft() == before
    with pytest.raises(MailClientError) as exc:
        world.compose.release_sealed_draft(
            draft_id=DRAFT, expected_draft_revision=sealed["draft_revision"] - 1, user=ALICE
        )
    assert exc.value.code == S
    assert world.draft() == before


def test_retry_of_a_successful_send_now_stays_already_sent(world: World) -> None:
    sealed = world.sealed_draft()
    command = {"draft_id": DRAFT, "expected_draft_revision": sealed["draft_revision"], "user": ALICE}
    first = world.compose.release_sealed_draft(force_immediate=True, **command)
    world.tx()
    again = world.compose.release_sealed_draft(force_immediate=True, **command)
    assert (first["status"], again["status"]) == ("sent", "already_sent")
    assert again["communication"] == first["communication"]
    assert len(world.sent_rows("Communication")) == 1
    assert len(world.sent_rows("Email Queue")) == 1


@pytest.mark.parametrize("raw", ["2", True, 0, -1, 2.0])
def test_malformed_expected_revision_is_a_validation_error(world: World, raw: Any) -> None:
    world.sealed_draft()
    before = copy.deepcopy(world.draft())
    for command in (world.compose.cancel_queued_send, world.compose.release_sealed_draft):
        with pytest.raises(MailClientError) as exc:
            command(draft_id=DRAFT, expected_draft_revision=raw, user=ALICE)
        assert exc.value.code == V
        assert world.draft() == before


def test_callers_without_expected_revision_keep_legacy_cancel_and_release(world: World) -> None:
    world.sealed_draft()
    assert world.compose.cancel_queued_send(draft_id=DRAFT, user=ALICE)["draft_state"] == "editing"
    world.tx()
    world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)
    world.tx()
    released = world.compose.release_sealed_draft(draft_id=DRAFT, force_immediate=True, user=ALICE)
    assert released["status"] == "sent"


PROPOSAL = "PROP-1"


def _open_proposal(world: World) -> None:
    world.store.latest["Mail Proposal"] = {
        PROPOSAL: {
            "name": PROPOSAL,
            "thread_id": THREAD,
            "email_account": ACCOUNT,
            "proposer_user": "agent@acme.example",
            "via": "mcp",
            "op_kind": "draft_patch",
            "status": "proposed",
            "base_thread_rev": 1,
            "target_draft": DRAFT,
            "target_block_id": "b1",
            "args_json": json.dumps({"draft_id": DRAFT, "target_block_id": "b1", "new_html": "<p>agent</p>"}),
        }
    }


def _fail_blocked_notices(world: World, monkeypatch: pytest.MonkeyPatch, *, aborts: bool = False) -> None:
    """The event log write half-succeeds, then raises; `aborts` is a deadlock that also drops the savepoint."""

    def notify(**kw: Any) -> None:
        if kw["payload"].get("blocked_reason"):
            world.store.write("Mail Event Log", {"name": f"PARTIAL-{kw['payload']['draft_id']}"})
            if aborts:
                world.store.rollback()
                world.store.savepoints.clear()
            raise RuntimeError("event log insert failed")
        world.events.append(kw)

    monkeypatch.setattr(world.compose, "record_event", notify)


NOTICE_FAILED = "Mailclient blocked draft notification failed"


@pytest.mark.parametrize("aborts", [False, True], ids=["contained", "aborts_transaction"])
@pytest.mark.parametrize("defect", ["lost_grant", "no_deadline"])
def test_scheduler_block_is_committed_before_a_failing_notice_and_never_sends_later(
    world: World, monkeypatch: pytest.MonkeyPatch, defect: str, aborts: bool
) -> None:
    world.sealed_draft()
    if defect == "lost_grant":
        world.granted.discard(ALICE)
    else:
        world.store.concurrent_commit("Mail Draft", DRAFT, send_after=None)
    _fail_blocked_notices(world, monkeypatch, aborts=aborts)
    world.due()
    assert world.run_scheduler() == 0
    committed = world.store.committed["Mail Draft"][DRAFT]
    assert (committed["draft_state"], _seal(committed)) == ("stale", (None, None, None, None))
    assert "Mail Event Log" not in world.store.committed
    assert world.store.errors == ["Mailclient sealed draft release failed" if aborts else NOTICE_FAILED]
    world.granted.add(ALICE)
    world.due()
    assert world.run_scheduler() == 0
    assert world.draft()["draft_state"] == "stale"
    assert world.sent_rows("Communication") == []
    assert world.sent_rows("Email Queue") == []


def test_scheduler_failing_notice_does_not_skip_the_next_due_draft(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.sealed_draft()
    second = _second_queued_draft(world)
    world.store.concurrent_commit("Mail Draft", DRAFT, body_html="<p>tampered</p>")
    _fail_blocked_notices(world, monkeypatch)
    world.due()
    assert world.run_scheduler() == 1
    assert world.draft()["draft_state"] == "stale"
    assert world.store.row("Mail Draft", second)["draft_state"] == "sent"
    assert world.store.errors == [NOTICE_FAILED]


def test_user_release_by_system_keeps_its_block_when_the_notice_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.sealed_draft()
    world.granted.discard(ALICE)
    _fail_blocked_notices(world, monkeypatch)
    world.due()
    commits: list[None] = []
    monkeypatch.setattr(sys.modules["frappe"].db, "commit", lambda: commits.append(None))
    outcome = world.compose.release_sealed_draft(draft_id=DRAFT, via="system")
    assert (outcome["status"], outcome["reason"]) == ("blocked", "ACCOUNT_ACCESS_DENIED")
    assert commits == []
    assert world.draft()["draft_state"] == "stale"
    assert "Mail Event Log" not in world.store.latest
    assert world.store.errors == [NOTICE_FAILED]


def _decide(world: World, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    proposals = sys.modules["mailclient.mail._core.proposals"]
    monkeypatch.setattr(proposals, "assert_account_access", lambda *_a, **_kw: None)
    monkeypatch.setattr(proposals, "is_agent_user", lambda u: u in world.agents)
    monkeypatch.setattr(proposals, "record_event", lambda **_kw: None)
    monkeypatch.setattr(proposals, "record_db_write", lambda **_kw: None)
    result: dict[str, Any] = proposals.decide_proposal(proposal_id=PROPOSAL, decision="accept", user=ALICE)
    return result


@pytest.mark.parametrize("target_source", ["target_draft", "args_draft_id"])
def test_accepting_a_draft_patch_proposal_locks_thread_then_draft_then_proposal(
    world: World, monkeypatch: pytest.MonkeyPatch, target_source: str
) -> None:
    world.save()
    _open_proposal(world)
    if target_source == "args_draft_id":
        world.store.latest["Mail Proposal"][PROPOSAL]["target_draft"] = None
    world.tx()
    world.store.locked.clear()
    assert _decide(world, monkeypatch)["proposal"]["status"] == "applied"
    assert list(dict.fromkeys(world.store.locked)) == [THREAD, DRAFT, PROPOSAL]
    assert world.draft()["body_html"] == "<p>agent</p>"


def test_accept_sees_a_supersede_committed_after_its_first_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save()
    _open_proposal(world)
    world.tx()
    world.store.while_waiting_for_lock.append(
        lambda: world.store.concurrent_commit("Mail Proposal", PROPOSAL, status="superseded")
    )
    with pytest.raises(MailClientError) as exc:
        _decide(world, monkeypatch)
    assert exc.value.code == V
    world.store.rollback()
    assert world.draft()["body_html"] == "<p>v1</p>"


def test_accept_rejects_a_target_that_changed_after_its_first_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.save()
    other = world.save("<p>other</p>")["name"]
    _open_proposal(world)
    world.tx()
    world.store.while_waiting_for_lock.append(
        lambda: world.store.concurrent_commit("Mail Proposal", PROPOSAL, target_draft=other)
    )
    with pytest.raises(MailClientError) as exc:
        _decide(world, monkeypatch)
    assert exc.value.code == S
    world.store.rollback()
    assert world.draft()["body_html"] == "<p>v1</p>"
    assert world.store.row("Mail Draft", other)["body_html"] == "<p>other</p>"
    assert world.store.row("Mail Proposal", PROPOSAL)["status"] == "proposed"


def _second_queued_draft(world: World) -> str:
    second = world.save("<p>second</p>")["name"]
    assert second != DRAFT
    world.compose.seal_and_queue_draft(draft_id=second, user=ALICE)
    world.tx()
    return str(second)


@pytest.mark.parametrize("aborts", [False, True], ids=["contained", "aborts_transaction"])
def test_inbound_hook_failing_blocked_notice_still_routes_and_announces_the_message(
    world: World, monkeypatch: pytest.MonkeyPatch, aborts: bool
) -> None:
    world.sealed_draft()
    second = _second_queued_draft(world)
    _open_proposal(world)
    world.tx()
    world.store.locked.clear()
    for mod in ("mailclient.mail._core.conversations", "mailclient.mail.framework"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    import mailclient.mail._core.conversations as conversations
    import mailclient.mail.framework as framework

    monkeypatch.setattr(conversations, "extract_thread_id", lambda **_kw: THREAD)
    monkeypatch.setattr(conversations, "next_op_id", lambda: "OP-2")
    monkeypatch.setattr(conversations, "get_imap_sync_config", lambda *_a, **_kw: {})
    monkeypatch.setattr(conversations, "count_thread_communications", lambda *_a: 2)
    monkeypatch.setattr(conversations, "record_db_write", lambda **_kw: None)
    announced: list[str] = []
    monkeypatch.setattr(conversations, "record_event", lambda **kw: announced.append(kw["event_type"]))
    monkeypatch.setattr(conversations, "match_inbound_split_folder", lambda *_a, **_kw: "Updates")
    routed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        conversations,
        "enqueue_imap_inbound_split_move",
        lambda **kw: routed.append((kw["comm_name"], kw["target_folder"])),
    )
    monkeypatch.setattr(framework, "sync_communication_to_thread", conversations.sync_communication_to_thread)
    _fail_blocked_notices(world, monkeypatch, aborts=aborts)
    inbound = types.SimpleNamespace(
        name="COMM-IN",
        flags={},
        communication_medium="Email",
        email_account=ACCOUNT,
        in_reply_to=None,
        message_id="reply@example.com",
        subject="Re: Hello",
        sender="bob@example.com",
        content="<p>new reply</p>",
        communication_date="2026-12-15 10:00:10",
        sent_or_received="Received",
        imap_folder="",
        uid=7,
        seen=0,
        owner=None,
    )
    if aborts:
        with pytest.raises(TransactionLostError):
            framework.on_communication_after_insert(inbound)
        assert world.store.errors == []
        world.store.rollback()
        announced.clear()
        routed.clear()
        world.store.locked.clear()
        _fail_blocked_notices(world, monkeypatch)
    framework.on_communication_after_insert(inbound)
    world.tx()
    assert world.store.errors == [NOTICE_FAILED, NOTICE_FAILED]
    assert announced == ["message_inserted"]
    assert routed == [("COMM-IN", "Updates")]
    assert "Mail Event Log" not in world.store.committed
    assert world.store.row("Mail Thread State", THREAD)["inbound_rev"] == 2
    assert list(dict.fromkeys(world.store.locked)) == [THREAD, DRAFT, second, PROPOSAL]
    assert world.store.row("Mail Proposal", PROPOSAL)["status"] == "superseded"
    for name in (DRAFT, second):
        row = world.store.row("Mail Draft", name)
        assert (row["draft_state"], _seal(row)) == ("stale", (None, None, None, None))
    world.due()
    assert world.run_scheduler() == 0
    assert world.sent_rows("Communication") == []


def _scan_then(world: World, change: Callable[[], None]) -> int:
    """Another transaction commits `change` after the scheduler's scan, while it waits for its first lock."""
    world.due()
    world.store.while_waiting_for_lock.append(change)
    return world.run_scheduler()


def test_scheduler_sees_a_grant_revoked_after_its_scan(world: World) -> None:
    world.sealed_draft()
    assert _scan_then(world, lambda: world.granted.discard(ALICE)) == 0
    assert world.draft()["draft_state"] == "stale"
    assert [e["payload"]["blocked_reason"] for e in world.events if e["payload"].get("blocked_reason")] == [
        "ACCOUNT_ACCESS_DENIED"
    ]
    assert world.sent_rows("Communication") == []


def test_scheduler_sees_a_grant_restored_after_its_scan(world: World) -> None:
    world.sealed_draft()
    world.granted.discard(ALICE)
    assert _scan_then(world, lambda: world.granted.add(ALICE)) == 1
    assert world.draft()["draft_state"] == "sent"


def test_scheduler_sees_a_foreign_claim_taken_after_its_scan(world: World) -> None:
    world.sealed_draft()
    claim = {"claim_holder": "carol@acme.example", "claim_kind": "drafting", "claim_expires_at": "2099-01-01 00:00:00"}
    assert _scan_then(world, lambda: world.store.concurrent_commit("Mail Thread State", THREAD, **claim)) == 0
    assert (world.draft()["draft_state"], world.draft()["sealed_by"]) == ("queued_undo", ALICE)
    assert world.sent_rows("Communication") == []


def test_scheduler_locks_thread_before_draft(world: World) -> None:
    world.sealed_draft()
    world.due()
    world.store.locked.clear()
    assert world.run_scheduler() == 1
    assert list(dict.fromkeys(world.store.locked))[:2] == [THREAD, DRAFT]


def test_scheduler_draft_failure_keeps_timer_work_from_the_same_job(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.sealed_draft()
    monkeypatch.delitem(sys.modules, "mailclient.mail.jobs", raising=False)
    import mailclient.mail.jobs as jobs

    def wake() -> dict[str, int]:
        world.store.latest["Mail Thread State"][THREAD]["folder_state"] = "inbox"
        return {"woken": 1}

    monkeypatch.setattr(jobs, "process_due_timers", wake)
    monkeypatch.setattr(jobs, "process_due_sealed_drafts", world.compose.process_due_sealed_drafts)
    world.store.fail_on_insert = "Email Queue"
    world.due()
    world.store.begin()
    assert jobs.process_due_snoozes_and_reminders() == {"woken": 1, "released_drafts": 0}
    assert world.store.committed["Mail Thread State"][THREAD].get("folder_state") == "inbox"
    assert world.draft()["draft_state"] == "queued_undo"


def _sent_after_reseal(world: World) -> tuple[int, int]:
    """Seal at r2, undo at r3, reseal identical content at r4, send at r5."""
    old = world.sealed_draft()["draft_revision"]
    world.compose.cancel_queued_send(draft_id=DRAFT, expected_draft_revision=old, user=ALICE)
    world.tx()
    current = world.compose.seal_and_queue_draft(draft_id=DRAFT, user=ALICE)["draft_revision"]
    world.tx()
    sent = world.compose.release_sealed_draft(
        draft_id=DRAFT, expected_draft_revision=current, force_immediate=True, user=ALICE
    )
    world.tx()
    assert (old, current, sent["status"], world.draft()["draft_revision"]) == (2, 4, "sent", 5)
    return old, current


def test_sent_retry_with_the_sending_seal_revision_is_idempotent(world: World) -> None:
    _old, current = _sent_after_reseal(world)
    for expected in (current, None):
        again = world.compose.release_sealed_draft(
            draft_id=DRAFT, expected_draft_revision=expected, force_immediate=True, user=ALICE
        )
        assert (again["status"], again["communication"]) == ("already_sent", world.draft()["sent_communication"])
    assert len(world.sent_rows("Communication")) == 1


def test_commands_from_an_older_seal_do_not_claim_the_later_send(world: World) -> None:
    old, _current = _sent_after_reseal(world)
    before = copy.deepcopy(world.draft())
    for stale in (
        lambda: world.compose.release_sealed_draft(
            draft_id=DRAFT, expected_draft_revision=old, force_immediate=True, user=ALICE
        ),
        lambda: world.compose.cancel_queued_send(draft_id=DRAFT, expected_draft_revision=old, user=ALICE),
    ):
        with pytest.raises(MailClientError) as exc:
            stale()
        assert (exc.value.code, exc.value.details) == (
            S,
            {"expected_draft_revision": old, "actual_draft_revision": 5},
        )
        world.store.rollback()
        assert world.draft() == before


SEND_REVISION_FIELDS = ("draft_revision", "payload_sha256", "sealed_sha256", "sealed_by", "send_after")


def _conversation_draft(world: World, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sys.modules.pop("mailclient.mail._core.conversations", None)
    import mailclient.mail._core.conversations as conversations

    monkeypatch.setattr(conversations, "assert_account_access", lambda *_a, **_kw: None)
    monkeypatch.setattr(conversations, "get_thread_communications", lambda *_a: [])
    monkeypatch.setattr(conversations, "get_user_flags", lambda *_a: {})
    detail = conversations.get_conversation_detail(thread_id=THREAD, user=ALICE, include_linked_context=False)
    sys.modules.pop("mailclient.mail._core.conversations", None)
    [draft] = detail["drafts"]
    return dict(draft)


def test_both_draft_serializers_advertise_send_revision_with_the_seal_state(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = world.save()
    assert saved["supports_send_revision"] is True
    assert _conversation_draft(world, monkeypatch)["supports_send_revision"] is True

    sealed = world.compose.seal_and_queue_draft(draft_id=saved["name"], user=ALICE)
    world.tx()
    detail = _conversation_draft(world, monkeypatch)
    assert sealed["supports_send_revision"] is detail["supports_send_revision"] is True
    assert {f: detail[f] for f in SEND_REVISION_FIELDS} == {f: sealed[f] for f in SEND_REVISION_FIELDS}
    assert (sealed["draft_state"], sealed["draft_revision"], sealed["sealed_by"]) == ("queued_undo", 2, ALICE)
    assert sealed["send_after"] is not None
    assert sealed["sealed_sha256"] == sealed["payload_sha256"] == saved["payload_sha256"] != ""


def test_seal_with_an_older_save_revision_rejects_even_when_the_hash_matches(world: World) -> None:
    first = world.save()
    second = world.save(draft_id=DRAFT, user=ALICE)
    assert (first["draft_revision"], second["draft_revision"]) == (1, 2)
    assert first["payload_sha256"] == second["payload_sha256"]
    before = copy.deepcopy(world.draft())
    with pytest.raises(MailClientError) as exc:
        world.compose.seal_and_queue_draft(
            draft_id=DRAFT, expected_payload_sha256=first["payload_sha256"], expected_draft_revision=1, user=ALICE
        )
    assert (exc.value.code, exc.value.http_status, exc.value.details) == (
        S,
        409,
        {"expected_draft_revision": 1, "actual_draft_revision": 2},
    )
    world.store.rollback()
    assert world.draft() == before
    sealed = world.compose.seal_and_queue_draft(draft_id=DRAFT, expected_draft_revision=2, user=ALICE)
    assert (sealed["draft_state"], sealed["draft_revision"]) == ("queued_undo", 3)


def test_seal_revision_keeps_actor_policy_and_rejects_malformed(world: World) -> None:
    world.save()
    for kwargs, code in (
        ({"user": "agent@acme.example", "via": "mcp", "expected_draft_revision": 1}, H),
        ({"user": ALICE, "expected_draft_revision": 0}, V),
        ({"user": ALICE, "expected_draft_revision": True}, V),
    ):
        with pytest.raises(MailClientError) as exc:
            world.compose.seal_and_queue_draft(draft_id=DRAFT, **kwargs)
        assert exc.value.code == code
        world.store.rollback()
    assert world.draft()["draft_state"] == "editing"
