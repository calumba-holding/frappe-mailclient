export type FolderState = "inbox" | "archived" | "snoozed" | "trashed";
export type SplitCategory = "primary" | "updates" | "forums" | "promotions";
export type TriageActionKind =
  | "archive"
  | "move_to_inbox"
  | "snooze"
  | "trash"
  | "set_reply_reminder"
  | "clear_reply_reminder"
  | "set_split";
export type FlagActionKind =
  | "mark_read"
  | "mark_unread"
  | "star"
  | "unstar"
  | "pin"
  | "unpin";

export interface ThreadStateModel {
  readonly thread_id: string;
  readonly email_account: string;
  readonly folder_state: FolderState;
  readonly split_category: SplitCategory;
  readonly snooze_until: string | null;
  readonly reply_reminder_at: string | null;
  readonly reply_reminder_active: boolean;
  readonly thread_rev: number;
  readonly inbound_rev: number;
  readonly last_triage_op_id: string | null;
  readonly seen: boolean;
  readonly starred: boolean;
  readonly pinned: boolean;
}

export interface TriageUndoToken {
  readonly op_id: string;
  readonly previous_folder_state: FolderState;
  readonly previous_snooze_until: string | null;
  readonly previous_reply_reminder_at: string | null;
  readonly previous_reply_reminder_active: boolean;
  readonly previous_split_category: SplitCategory;
  readonly expected_inbound_rev: number;
}

interface TriageOpInput {
  readonly op_id: string;
  readonly action: TriageActionKind;
  readonly snooze_until?: string | null;
  readonly reply_reminder_at?: string | null;
  readonly split_category?: SplitCategory | null;
  readonly expected_thread_rev?: number | null;
}

type TriageResult =
  | { readonly ok: true; readonly state: ThreadStateModel; readonly undo: TriageUndoToken }
  | { readonly ok: false; readonly code: "STALE_REVISION" | "VALIDATION_ERROR"; readonly message: string };

type UndoResult =
  | { readonly ok: true; readonly state: ThreadStateModel }
  | { readonly ok: false; readonly code: "UNDO_CONFLICT"; readonly message: string };

export function applyTriageOp(state: ThreadStateModel, input: TriageOpInput): TriageResult {
  if (
    input.expected_thread_rev !== undefined &&
    input.expected_thread_rev !== null &&
    input.expected_thread_rev !== state.thread_rev
  ) {
    return {
      ok: false,
      code: "STALE_REVISION",
      message: `Expected thread_rev ${input.expected_thread_rev}, actual ${state.thread_rev}.`,
    };
  }

  const undo: TriageUndoToken = {
    op_id: input.op_id,
    previous_folder_state: state.folder_state,
    previous_snooze_until: state.snooze_until,
    previous_reply_reminder_at: state.reply_reminder_at,
    previous_reply_reminder_active: state.reply_reminder_active,
    previous_split_category: state.split_category,
    expected_inbound_rev: state.inbound_rev,
  };

  const nextRev = state.thread_rev + 1;
  switch (input.action) {
    case "archive":
      return {
        ok: true,
        state: {
          ...state,
          folder_state: "archived",
          snooze_until: null,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "move_to_inbox":
      return {
        ok: true,
        state: {
          ...state,
          folder_state: "inbox",
          snooze_until: null,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "snooze":
      if (!input.snooze_until) {
        return {
          ok: false,
          code: "VALIDATION_ERROR",
          message: "Snooze requires a non-empty snooze_until timestamp.",
        };
      }
      return {
        ok: true,
        state: {
          ...state,
          folder_state: "snoozed",
          snooze_until: input.snooze_until,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "trash":
      return {
        ok: true,
        state: {
          ...state,
          folder_state: "trashed",
          snooze_until: null,
          reply_reminder_active: false,
          reply_reminder_at: null,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "set_reply_reminder":
      if (!input.reply_reminder_at) {
        return {
          ok: false,
          code: "VALIDATION_ERROR",
          message: "Reply reminder requires a non-empty reply_reminder_at timestamp.",
        };
      }
      return {
        ok: true,
        state: {
          ...state,
          reply_reminder_at: input.reply_reminder_at,
          reply_reminder_active: true,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "clear_reply_reminder":
      return {
        ok: true,
        state: {
          ...state,
          reply_reminder_at: null,
          reply_reminder_active: false,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
    case "set_split":
      if (!input.split_category) {
        return {
          ok: false,
          code: "VALIDATION_ERROR",
          message: "set_split requires split_category.",
        };
      }
      return {
        ok: true,
        state: {
          ...state,
          split_category: input.split_category,
          thread_rev: nextRev,
          last_triage_op_id: input.op_id,
        },
        undo,
      };
  }
}

export function applyFlagOp(state: ThreadStateModel, action: FlagActionKind): ThreadStateModel {
  switch (action) {
    case "mark_read":
      return { ...state, seen: true };
    case "mark_unread":
      return { ...state, seen: false };
    case "star":
      return { ...state, starred: true };
    case "unstar":
      return { ...state, starred: false };
    case "pin":
      return { ...state, pinned: true };
    case "unpin":
      return { ...state, pinned: false };
  }
}

export function applyInboundArrival(state: ThreadStateModel, opId: string): ThreadStateModel {
  const nextFolder: FolderState =
    state.folder_state === "archived" || state.folder_state === "snoozed"
      ? "inbox"
      : state.folder_state;
  return {
    ...state,
    folder_state: nextFolder,
    snooze_until: nextFolder === "inbox" ? null : state.snooze_until,
    reply_reminder_active: false,
    reply_reminder_at: null,
    seen: false,
    thread_rev: state.thread_rev + 1,
    inbound_rev: state.inbound_rev + 1,
    last_triage_op_id: opId,
  };
}

export function applyRevisionAwareUndo(
  state: ThreadStateModel,
  undo: TriageUndoToken,
  undoOpId: string,
): UndoResult {
  if (state.inbound_rev !== undo.expected_inbound_rev) {
    return {
      ok: false,
      code: "UNDO_CONFLICT",
      message: "Cannot undo: a new inbound reply arrived and reopened this conversation.",
    };
  }
  if (state.last_triage_op_id !== undo.op_id) {
    return {
      ok: false,
      code: "UNDO_CONFLICT",
      message: "Cannot undo: another team action modified this conversation after your action.",
    };
  }
  return {
    ok: true,
    state: {
      ...state,
      folder_state: undo.previous_folder_state,
      snooze_until: undo.previous_snooze_until,
      reply_reminder_at: undo.previous_reply_reminder_at,
      reply_reminder_active: undo.previous_reply_reminder_active,
      split_category: undo.previous_split_category,
      thread_rev: state.thread_rev + 1,
      last_triage_op_id: undoOpId,
    },
  };
}
