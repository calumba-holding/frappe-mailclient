import type { DraftItem } from "@/client/types";

// A seal to confirm from the live thread: the queued draft at exactly `revision`, sealed by
// `sealedBy` with this hash. A later reseal of the same payload has a higher revision and never matches.
// `savedRevision` is the save this client sealed, one revision earlier; a draft still untouched there
// proves the seal never committed. It is null for a seal found already queued, whose prior revision
// is unknown (a server without revision fencing may have queued it at revision 1).
export interface SealedSave {
  readonly draftId: string;
  readonly threadId: string | null;
  readonly revision: number;
  readonly savedRevision: number | null;
  readonly payloadSha256: string;
  readonly sealedBy: string;
}

// Deadlines are local epoch milliseconds. The server re-checks its own undo deadline on every
// unforced release, so local clock error only shifts when the client asks, never what it may send.
// `revision` is the draft_revision the server returned for the seal. Undo and release send exactly
// that revision, so the server refuses them once the draft has changed since.
export type ComposerSend =
  | { readonly phase: "editing" }
  | { readonly phase: "sealing" }
  | { readonly phase: "queued"; readonly draftId: string; readonly revision: number; readonly deadline: number }
  | { readonly phase: "releasing"; readonly draftId: string; readonly revision: number; readonly forced: boolean }
  | { readonly phase: "canceling"; readonly draftId: string; readonly revision: number }
  | { readonly phase: "failed"; readonly draftId: string; readonly revision: number; readonly message: string }
  | { readonly phase: "unconfirmed"; readonly save: SealedSave }
  | { readonly phase: "checking"; readonly save: SealedSave }
  | { readonly phase: "stopped"; readonly message: string };

export type ComposerSendEvent =
  | { readonly type: "seal" }
  | { readonly type: "sealed"; readonly draftId: string; readonly revision: number; readonly deadline: number }
  | { readonly type: "sealFailed" }
  | { readonly type: "sealUnknown"; readonly save: SealedSave }
  | { readonly type: "check" }
  | { readonly type: "due" }
  | { readonly type: "sendNow" }
  | { readonly type: "waiting"; readonly deadline: number }
  | { readonly type: "sent" }
  | { readonly type: "undo" }
  | { readonly type: "canceled" }
  | { readonly type: "failed"; readonly message: string }
  | { readonly type: "stale"; readonly message: string };

export const EDITING: ComposerSend = { phase: "editing" };

export const STALE_MESSAGE = "This message changed after you sealed it. Close and reopen it to see where it stands.";
export const UNREADABLE_MESSAGE = "Couldn't read this message's send state. Close and reopen it.";
const GONE_MESSAGE = "This message is no longer a draft. Check Sent before writing it again.";
const FOREIGN_SEAL_MESSAGE = "Only the person who sealed this message can undo or send it.";
export const UPDATE_SERVER_MESSAGE =
  "The mail server needs an update before this app can send with Undo. Your draft is saved.";

/** The server's UTC send_after as epoch milliseconds, or null when it is missing or unreadable. */
function sendAfterMs(sendAfter: string | null | undefined): number | null {
  if (typeof sendAfter !== "string") return null;
  const timestamp = sendAfter.replace(" ", "T");
  const parsed = Date.parse(`${timestamp}Z`);
  // Date.parse otherwise accepts partial dates and normalizes impossible days.
  if (Number.isNaN(parsed) || new Date(parsed).toISOString().slice(0, 19) !== timestamp.slice(0, 19)) return null;
  const fraction = timestamp.slice(19);
  if (fraction && (!fraction.startsWith(".") || fraction.length < 2 || fraction.length > 7)) return null;
  for (const digit of fraction.slice(1)) {
    if (digit < "0" || digit > "9") return null;
  }
  return parsed;
}

export function isDraftRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

/** The revision of `draft` when it is the queued seal of `save` itself, else null. */
export function sealedRevision(draft: DraftItem | null | undefined, save: SealedSave): number | null {
  return isDraftRevision(save.revision) &&
    draft?.name === save.draftId &&
    draft.draft_state === "queued_undo" &&
    draft.sealed_by === save.sealedBy &&
    draft.sealed_sha256 === save.payloadSha256 &&
    draft.draft_revision === save.revision
    ? draft.draft_revision
    : null;
}

/** Whether `draft` is the seal at `revision`, still queued by `sealedBy` with a readable deadline. */
export function isWaitingSeal(
  draft: DraftItem | null | undefined,
  draftId: string,
  revision: number,
  sealedBy: string,
): boolean {
  return (
    draft?.name === draftId &&
    draft.draft_state === "queued_undo" &&
    draft.draft_revision === revision &&
    draft.sealed_by === sealedBy &&
    sendAfterMs(draft.send_after) !== null
  );
}

/** Whether `draft` is the send of the seal at `revision`: one transition later, sent. */
export function isReleasedSeal(draft: DraftItem | null | undefined, draftId: string, revision: number): boolean {
  return draft?.name === draftId && draft.draft_state === "sent" && draft.draft_revision === revision + 1;
}

/** Whether `draft` is the cancel of the seal at `revision`: one transition later, back in editing. */
export function isCanceledSeal(draft: DraftItem | null, draftId: string, revision: number): draft is DraftItem {
  return draft?.name === draftId && draft.draft_state === "editing" && draft.draft_revision === revision + 1;
}

// A listed queued draft may come from a cache, so it only names the seal to check. The live
// thread decides whether it is still queued and whether the server fences sends by revision.
// Only `user`, the signed-in user, may act on a seal, so a seal by anyone else stops here.
export function initialComposerSend(draft: DraftItem | null, threadId: string | null, user: string): ComposerSend {
  if (draft?.draft_state !== "queued_undo") return EDITING;
  const revision = draft.draft_revision;
  if (!isDraftRevision(revision) || !threadId || !draft.sealed_by || !draft.sealed_sha256) {
    return { phase: "stopped", message: UNREADABLE_MESSAGE };
  }
  if (draft.sealed_by !== user) return { phase: "stopped", message: FOREIGN_SEAL_MESSAGE };
  return {
    phase: "checking",
    save: {
      draftId: draft.name,
      threadId,
      revision,
      savedRevision: null,
      payloadSha256: draft.sealed_sha256,
      sealedBy: draft.sealed_by,
    },
  };
}

/** Decides a lost seal answer from the draft as the server lists it now; undefined means it is not listed. */
export function recheckedSeal(draft: DraftItem | undefined, save: SealedSave, now: number): ComposerSendEvent {
  if (!draft) return { type: "stale", message: GONE_MESSAGE };
  if (
    !save.draftId || draft.name !== save.draftId ||
    (draft.thread_id !== undefined && draft.thread_id !== save.threadId) ||
    (draft.payload_sha256 !== undefined && draft.payload_sha256 !== save.payloadSha256)
  ) return { type: "stale", message: STALE_MESSAGE };
  const revision = sealedRevision(draft, save);
  if (revision !== null) {
    if (draft.supports_send_revision !== true) return { type: "stale", message: UPDATE_SERVER_MESSAGE };
    const deadline = draft.send_after == null ? now : sendAfterMs(draft.send_after);
    if (deadline === null) return { type: "stale", message: UNREADABLE_MESSAGE };
    return { type: "sealed", draftId: save.draftId, revision, deadline };
  }
  const untouched =
    (draft.draft_state === "editing" || draft.draft_state === "proposed") &&
    draft.sealed_by == null && draft.sealed_sha256 == null && draft.send_after == null &&
    isDraftRevision(save.revision) &&
    isDraftRevision(save.savedRevision) &&
    save.savedRevision + 1 === save.revision &&
    draft.draft_revision === save.savedRevision;
  return untouched ? { type: "sealFailed" } : { type: "stale", message: STALE_MESSAGE };
}

/** Returns null for an event the state does not accept; callers then do nothing. */
export function nextComposerSend(state: ComposerSend, event: ComposerSendEvent): ComposerSend | null {
  switch (state.phase) {
    case "editing":
      return event.type === "seal" ? { phase: "sealing" } : null;
    case "sealing":
    case "checking":
      if (event.type === "sealed") {
        return { phase: "queued", draftId: event.draftId, revision: event.revision, deadline: event.deadline };
      }
      if (event.type === "sealFailed") return EDITING;
      if (event.type === "sealUnknown") return { phase: "unconfirmed", save: event.save };
      return event.type === "stale" ? { phase: "stopped", message: event.message } : null;
    case "unconfirmed":
      return event.type === "check" ? { phase: "checking", save: state.save } : null;
    case "queued":
    case "failed": {
      const { draftId, revision } = state;
      if (event.type === "sendNow") return { phase: "releasing", draftId, revision, forced: true };
      if (event.type === "undo") return { phase: "canceling", draftId, revision };
      return event.type === "due" && state.phase === "queued"
        ? { phase: "releasing", draftId, revision, forced: false }
        : null;
    }
    case "releasing":
      if (event.type === "sent") return EDITING;
      if (event.type === "waiting") {
        return { phase: "queued", draftId: state.draftId, revision: state.revision, deadline: event.deadline };
      }
      if (event.type === "stale") return { phase: "stopped", message: event.message };
      return event.type === "failed"
        ? { phase: "failed", draftId: state.draftId, revision: state.revision, message: event.message }
        : null;
    case "canceling":
      if (event.type === "canceled") return EDITING;
      if (event.type === "stale") return { phase: "stopped", message: event.message };
      return event.type === "failed"
        ? { phase: "failed", draftId: state.draftId, revision: state.revision, message: event.message }
        : null;
    case "stopped":
      return null;
  }
}
