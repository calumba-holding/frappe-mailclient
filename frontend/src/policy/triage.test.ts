import { assert, boolean, constantFrom, property } from "fast-check";
import { describe, expect, it } from "vitest";
import {
  applyFlagOp,
  applyInboundArrival,
  applyRevisionAwareUndo,
  applyTriageOp,
  type FolderState,
  type SplitCategory,
  type ThreadStateModel,
} from "@/policy/triage";

function makeBaseThread(folder: FolderState = "inbox", split: SplitCategory = "primary"): ThreadStateModel {
  return {
    thread_id: "thread-001",
    email_account: "Support",
    folder_state: folder,
    split_category: split,
    snooze_until: null,
    reply_reminder_at: null,
    reply_reminder_active: false,
    thread_rev: 1,
    inbound_rev: 1,
    last_triage_op_id: null,
    seen: false,
    starred: false,
    pinned: false,
  };
}

describe("triage policy state machine (property-based)", () => {
  it("revision-aware undo restores exact prior state iff no inbound reply or later op intervened", () => {
    assert(
      property(
        constantFrom<FolderState>("inbox", "archived", "snoozed", "trashed"),
        constantFrom<"archive" | "move_to_inbox" | "snooze" | "trash">(
          "archive",
          "move_to_inbox",
          "snooze",
          "trash",
        ),
        boolean(),
        (initialFolder, action, inboundIntervened) => {
          const initial = makeBaseThread(initialFolder);
          const applied = applyTriageOp(initial, {
            op_id: "op-1",
            action,
            snooze_until: action === "snooze" ? "2026-12-10 09:00:00" : null,
          });
          expect(applied.ok).toBe(true);
          if (!applied.ok) return;

          expect(applied.state.thread_rev).toBe(initial.thread_rev + 1);

          if (inboundIntervened) {
            const woken = applyInboundArrival(applied.state, "op-inbound");
            expect(woken.inbound_rev).toBe(initial.inbound_rev + 1);
            if (applied.state.folder_state === "archived" || applied.state.folder_state === "snoozed") {
              expect(woken.folder_state).toBe("inbox");
            }
            const undoAttempt = applyRevisionAwareUndo(woken, applied.undo, "op-undo");
            expect(undoAttempt.ok).toBe(false);
            if (!undoAttempt.ok) {
              expect(undoAttempt.code).toBe("UNDO_CONFLICT");
            }
          } else {
            const undoAttempt = applyRevisionAwareUndo(applied.state, applied.undo, "op-undo");
            expect(undoAttempt.ok).toBe(true);
            if (undoAttempt.ok) {
              expect(undoAttempt.state.folder_state).toBe(initial.folder_state);
              expect(undoAttempt.state.snooze_until).toBe(initial.snooze_until);
            }
          }
        },
      ),
      { numRuns: 100 },
    );
  });

  it("per-user flags never mutate team-wide folder_state or thread_rev", () => {
    assert(
      property(
        constantFrom("mark_read", "mark_unread", "star", "unstar", "pin", "unpin"),
        (flagAction) => {
          const base = makeBaseThread("inbox");
          const next = applyFlagOp(base, flagAction);
          expect(next.folder_state).toBe(base.folder_state);
          expect(next.thread_rev).toBe(base.thread_rev);
          expect(next.inbound_rev).toBe(base.inbound_rev);
        },
      ),
    );
  });

  it("stale expected_thread_rev is always rejected with STALE_REVISION", () => {
    const base = makeBaseThread("inbox");
    const result = applyTriageOp(base, {
      op_id: "op-stale",
      action: "archive",
      expected_thread_rev: base.thread_rev + 5,
    });
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.code).toBe("STALE_REVISION");
    }
  });
});
