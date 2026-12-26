from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from textwrap import indent
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RAW_TRACE_PATH = ROOT / "proof/db-traces/raw-writes.jsonl"
REPORT_PATH = ROOT / "proof/db-traces/trace-replay-report.json"

BENCH_RUNNER = r"""
import os, frappe
from mailclient import mail

os.environ["MAILCLIENT_DB_TRACE_FILE"] = "/home/frappe/frappe-bench/apps/mailclient/proof/db-traces/raw-writes.jsonl"

frappe.set_user("alice@acme.example")
mail.assert_account_access("Support")
try:
    mail.assert_account_access("Executive", user="bob@acme.example")
except mail.AccountAccessDeniedError:
    pass
else:
    raise AssertionError("GP-01 allowed Bob to access Executive.")

triage_res = mail.apply_triage(
    thread_id="msg-updates-ci@noreply.github.example",
    action="archive",
)
mail.undo_triage(
    thread_id="msg-updates-ci@noreply.github.example",
    target_op_id=triage_res["op_id"],
)

draft = mail.create_or_update_draft(
    email_account="Support",
    thread_id="msg-updates-ci@noreply.github.example",
    recipients=["noreply@github.example"],
    subject="Re: Nightly ERP backup",
    body_html="<p>Acknowledged.</p>",
)
mail.seal_and_queue_draft(draft_id=draft["name"], undo_window_seconds=0)
mail.cancel_queued_send(draft_id=draft["name"])
mail.seal_and_queue_draft(draft_id=draft["name"], undo_window_seconds=0)
release_res = mail.release_sealed_draft(draft_id=draft["name"], force_immediate=True)
assert release_res["status"] == "sent" and release_res.get("email_queue"), release_res

mail.acquire_claim(thread_id="msg-updates-ci@noreply.github.example", kind="drafting")
mail.add_internal_comment(
    thread_id="msg-updates-ci@noreply.github.example",
    content="Trace verification internal comment.",
)
mail.release_claim(thread_id="msg-updates-ci@noreply.github.example")

note_name = frappe.db.get_value("Note", {"title": "Order SO-1042 Late Shipment"}, "name")
link = mail.link_doctype_to_thread(
    thread_id="msg-updates-ci@noreply.github.example",
    link_doctype="Note",
    link_name=str(note_name),
)
mail.unlink_doctype_from_thread(
    thread_id="msg-updates-ci@noreply.github.example",
    link_doctype="Note",
    link_name=str(note_name),
)

try:
    mail.link_doctype_to_thread(
        thread_id="msg-updates-ci@noreply.github.example",
        link_doctype="User",
        link_name="Administrator",
    )
except mail.DocTypePermissionError:
    assert not frappe.db.exists(
        "Communication Link",
        {"parent": link["communication"], "link_doctype": "User", "link_name": "Administrator"},
    )
else:
    raise AssertionError("GP-05 allowed a link without write permission.")

todo = mail.create_thread_todo(
    thread_id="msg-updates-ci@noreply.github.example",
    allocated_to="agent-triage@acme.example",
    description="DB trace handoff check",
    priority="Low",
)
frappe.set_user("agent-triage@acme.example")
claimed = mail.claim_handoff(todo_name=todo["name"])
mail.hand_back_handoff(todo_name=todo["name"], lease_generation=claimed["lease_generation"])

prop = mail.create_proposal(
    thread_id="msg-updates-ci@noreply.github.example",
    op_kind="archive",
    args={"action": "archive"},
    rationale="Trace proposal check",
    via="mcp",
)
frappe.set_user("alice@acme.example")
mail.decide_proposal(proposal_id=prop["name"], decision="reject", note="Trace cleanup")
"""


def verify_trace_invariants(entries: list[dict[str, Any]]) -> list[str]:
    violations: list[str] = []
    required = {
        ("GP-01", "AuthorizeAccount"),
        ("GP-02", "UndoTriage"),
        ("GP-03", "ReleaseSealedDraft"),
        ("GP-04", "AddInternalComment"),
        ("GP-05", "LinkDocType"),
        ("GP-06", "HandBackHandoff"),
        ("GP-07", "DecideProposal"),
    }
    for idx, entry in enumerate(entries):
        gp = str(entry.get("golden_path", ""))
        action = str(entry.get("action", ""))
        state = dict(entry.get("state") or {})
        required.discard((gp, action))

        if (
            gp == "GP-01"
            and action == "AuthorizeAccount"
            and state.get("user") == "bob@acme.example"
            and entry.get("docname") == "Executive"
        ):
            violations.append(f"Row {idx}: GP-01 violated NoUnauthorizedAccess.")
        if (
            gp == "GP-02"
            and action == "UndoTriage"
            and int(state.get("thread_rev", 0)) < 1
        ):
            violations.append(f"Row {idx}: GP-02 violated thread_rev monotonic invariant.")
        if (
            gp == "GP-03"
            and action == "ReleaseSealedDraft"
            and (
                not state.get("sealed_by")
                or not state.get("payload_sha256")
                or state.get("sealed_sha256") != state.get("payload_sha256")
                or not state.get("email_queue")
            )
        ):
            violations.append(f"Row {idx}: GP-03 violated NoGhostSend or Email Queue enqueue.")
        if gp == "GP-04" and action == "AddInternalComment" and not state.get("internal_only"):
            violations.append(f"Row {idx}: GP-04 violated InternalCommentsNeverLeak.")
        if gp == "GP-05" and action == "LinkDocType" and not state.get("linked"):
            violations.append(f"Row {idx}: GP-05 violated LinkDocType invariant.")
        if gp == "GP-06" and action == "HandBackHandoff" and int(state.get("lease_generation", 0)) < 1:
            violations.append(f"Row {idx}: GP-06 violated HandoffSafe.")
        if (
            gp == "GP-07"
            and action == "DecideProposal"
            and state.get("decided_by") == "agent-triage@acme.example"
        ):
            violations.append(f"Row {idx}: GP-07 violated human proposal decision rule.")

    for gp, action in sorted(required):
        violations.append(f"Missing {gp} {action} trace row.")
    return violations


def main() -> int:
    RAW_TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if RAW_TRACE_PATH.exists():
        RAW_TRACE_PATH.unlink()

    script = f"""
try:
{indent(BENCH_RUNNER, "    ")}
finally:
    frappe.db.rollback()
print("\\nTRACE_CAPTURE_OK")
"""
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "docker/docker-compose.yml",
            "exec",
            "-T",
            "backend",
            "bench",
            "--site",
            "mailclient.localhost",
            "console",
        ],
        input=f"exec({script!r})\n",
        text=True,
        capture_output=True,
        cwd=str(ROOT),
        check=False,
    )
    if proc.returncode != 0 or "TRACE_CAPTURE_OK" not in proc.stdout.splitlines():
        print(proc.stdout, file=sys.stderr)
        print(proc.stderr, file=sys.stderr)
        return 1

    lines = [line for line in RAW_TRACE_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    entries = [json.loads(line) for line in lines]
    violations = verify_trace_invariants(entries)

    report = {
        "total_recorded_writes": len(entries),
        "golden_paths_covered": sorted({str(e["golden_path"]) for e in entries}),
        "violations": violations,
        "all_invariants_held": not violations,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if violations:
        for v in violations:
            print(v, file=sys.stderr)
        return 1
    print(f"Replayed {len(entries)} real Frappe MariaDB writes across GP-01..GP-07: 0 invariant violations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
