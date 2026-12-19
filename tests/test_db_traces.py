import json

import pytest

from scripts.verify_db_traces import RAW_TRACE_PATH, verify_trace_invariants


def test_recorded_writes_satisfy_all_paths() -> None:
    assert not verify_trace_invariants([json.loads(line) for line in RAW_TRACE_PATH.read_text().splitlines()])


@pytest.mark.parametrize(
    ("gp", "action", "state"),
    [
        ("GP-01", "AuthorizeAccount", {"user": "bob@acme.example"}),
        ("GP-02", "UndoTriage", {"thread_rev": 0}),
        ("GP-03", "ReleaseSealedDraft", {"payload_sha256": None, "sealed_sha256": None}),
        ("GP-03", "ReleaseSealedDraft", {"sealed_sha256": "mismatch"}),
        ("GP-03", "ReleaseSealedDraft", {"email_queue": None}),
        ("GP-04", "AddInternalComment", {"internal_only": False}),
        ("GP-05", "LinkDocType", {"linked": False}),
        ("GP-06", "HandBackHandoff", {"lease_generation": 0}),
        ("GP-07", "DecideProposal", {"decided_by": "agent-triage@acme.example"}),
    ],
)
def test_trace_rejects_bad_and_missing_writes(gp: str, action: str, state: dict[str, object]) -> None:
    rows = [json.loads(line) for line in RAW_TRACE_PATH.read_text().splitlines()]
    index = next(i for i, row in enumerate(rows) if row["action"] == action)
    if gp == "GP-01":
        rows[index]["docname"] = "Executive"
    rows[index]["state"].update(state)
    assert any(v.startswith(f"Row {index}: {gp} violated") for v in verify_trace_invariants(rows))
    omitted = [row for row in rows if row["action"] != action]
    assert verify_trace_invariants(omitted) == [f"Missing {gp} {action} trace row."]
