"""Cross-language differential proof: Python _core/triage_policy.py == TS frontend/src/policy/triage.ts."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from mailclient.mail._core.triage_policy import (
    FolderState,
    ThreadStateModel,
    TriageActionKind,
    apply_flag_op,
    apply_inbound_arrival,
    apply_revision_aware_undo,
    apply_triage_op,
)

ROOT = Path(__file__).resolve().parent.parent

TS_HARNESS = r"""
import { applyFlagOp, applyInboundArrival, applyRevisionAwareUndo, applyTriageOp } from "./frontend/src/policy/triage.ts";

const input = JSON.parse(await new Promise((resolve) => {
  let buf = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => { buf += chunk; });
  process.stdin.on("end", () => resolve(buf));
}));

const outputs = [];
for (const scenario of input.scenarios) {
  let state = scenario.initial;
  let lastUndo = null;
  let undoOutcome = null;
  for (const step of scenario.steps) {
    if (step.kind === "triage") {
      const res = applyTriageOp(state, {
        op_id: step.op_id,
        action: step.action,
        snooze_until: step.action === "snooze" ? "2026-12-10 09:00:00" : null,
      });
      if (res.ok) {
        state = res.state;
        lastUndo = res.undo;
      }
    } else if (step.kind === "flag") {
      state = applyFlagOp(state, step.action);
    } else if (step.kind === "inbound") {
      state = applyInboundArrival(state, step.op_id);
    } else if (step.kind === "undo" && lastUndo) {
      const res = applyRevisionAwareUndo(state, lastUndo, step.op_id);
      undoOutcome = res.ok ? "ok" : res.code;
      if (res.ok) {
        state = res.state;
        lastUndo = null;
      }
    }
  }
  outputs.push({ state, undoOutcome });
}
process.stdout.write(JSON.stringify(outputs));
"""


def _run_python_scenario(initial: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    state = ThreadStateModel(**initial)
    last_undo = None
    undo_outcome: str | None = None
    for step in steps:
        kind = step["kind"]
        if kind == "triage":
            action: TriageActionKind = step["action"]
            state, last_undo = apply_triage_op(
                state,
                op_id=step["op_id"],
                action=action,
                snooze_until="2026-12-10 09:00:00" if action == "snooze" else None,
            )
        elif kind == "flag":
            state = apply_flag_op(state, action=step["action"])
        elif kind == "inbound":
            state = apply_inbound_arrival(state, op_id=step["op_id"])
        elif kind == "undo" and last_undo is not None:
            try:
                state = apply_revision_aware_undo(state, undo=last_undo, undo_op_id=step["op_id"])
                undo_outcome = "ok"
                last_undo = None
            except Exception:
                undo_outcome = "UNDO_CONFLICT"
    return {
        "state": {
            "thread_id": state.thread_id,
            "email_account": state.email_account,
            "folder_state": state.folder_state,
            "split_category": state.split_category,
            "snooze_until": state.snooze_until,
            "reply_reminder_at": state.reply_reminder_at,
            "reply_reminder_active": state.reply_reminder_active,
            "thread_rev": state.thread_rev,
            "inbound_rev": state.inbound_rev,
            "last_triage_op_id": state.last_triage_op_id,
            "seen": state.seen,
            "starred": state.starred,
            "pinned": state.pinned,
        },
        "undoOutcome": undo_outcome,
    }


def test_python_and_typescript_reducers_converge_identically() -> None:
    scenarios: list[dict[str, Any]] = []

    @settings(max_examples=40)
    @given(
        folder=st.sampled_from(["inbox", "archived", "snoozed", "trashed"]),
        actions=st.lists(
            st.one_of(
                st.fixed_dictionaries(
                    {
                        "kind": st.just("triage"),
                        "action": st.sampled_from(["archive", "move_to_inbox", "snooze", "trash"]),
                    }
                ),
                st.fixed_dictionaries(
                    {
                        "kind": st.just("flag"),
                        "action": st.sampled_from(["mark_read", "mark_unread", "star", "unstar", "pin", "unpin"]),
                    }
                ),
                st.fixed_dictionaries({"kind": st.just("inbound")}),
                st.fixed_dictionaries({"kind": st.just("undo")}),
            ),
            min_size=1,
            max_size=8,
        ),
    )
    def collect(folder: FolderState, actions: list[dict[str, Any]]) -> None:
        indexed_steps = [{**step, "op_id": f"op-{i}"} for i, step in enumerate(actions)]
        scenarios.append(
            {
                "initial": {
                    "thread_id": "t-diff",
                    "email_account": "Support",
                    "folder_state": folder,
                    "split_category": "primary",
                    "snooze_until": None,
                    "reply_reminder_at": None,
                    "reply_reminder_active": False,
                    "thread_rev": 1,
                    "inbound_rev": 1,
                    "last_triage_op_id": None,
                    "seen": False,
                    "starred": False,
                    "pinned": False,
                },
                "steps": indexed_steps,
            }
        )

    collect()

    py_outputs = [_run_python_scenario(s["initial"], s["steps"]) for s in scenarios]

    proc = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", TS_HARNESS],
        input=json.dumps({"scenarios": scenarios}),
        text=True,
        capture_output=True,
        cwd=str(ROOT),
        check=True,
    )
    ts_outputs = json.loads(proc.stdout)

    assert len(py_outputs) == len(ts_outputs)
    for idx, (py_out, ts_out) in enumerate(zip(py_outputs, ts_outputs, strict=True)):
        assert py_out == ts_out, f"Differential mismatch in scenario {idx}: py={py_out} ts={ts_out}"
