import { describe, expect, it } from "vitest";
import type { DraftItem } from "@/client/types";
import {
  initialComposerSend,
  nextComposerSend,
  recheckedSeal,
  type ComposerSend,
  type ComposerSendEvent,
  type SealedSave,
} from "@/policy/composerSend";

const save: SealedSave = {
  draftId: "DR-1",
  threadId: "THREAD-A",
  revision: 4,
  savedRevision: 3,
  payloadSha256: "sha-1",
  sealedBy: "a@x.example",
};

const states: Record<ComposerSend["phase"], ComposerSend> = {
  editing: { phase: "editing" },
  sealing: { phase: "sealing" },
  queued: { phase: "queued", draftId: "DR-1", revision: 4, deadline: 5000 },
  releasing: { phase: "releasing", draftId: "DR-1", revision: 4, forced: false },
  canceling: { phase: "canceling", draftId: "DR-1", revision: 4 },
  failed: { phase: "failed", draftId: "DR-1", revision: 4, message: "Not sent. Inbound changed." },
  unconfirmed: { phase: "unconfirmed", save },
  checking: { phase: "checking", save },
  stopped: { phase: "stopped", message: "Changed." },
};

const events: Record<ComposerSendEvent["type"], ComposerSendEvent> = {
  seal: { type: "seal" },
  sealed: { type: "sealed", draftId: "DR-1", revision: 4, deadline: 9000 },
  sealFailed: { type: "sealFailed" },
  sealUnknown: { type: "sealUnknown", save },
  check: { type: "check" },
  due: { type: "due" },
  sendNow: { type: "sendNow" },
  waiting: { type: "waiting", deadline: 7000 },
  sent: { type: "sent" },
  undo: { type: "undo" },
  canceled: { type: "canceled" },
  failed: { type: "failed", message: "Undo failed. Already sent." },
  stale: { type: "stale", message: "Changed." },
};

const queuedAt9000: ComposerSend = { phase: "queued", draftId: "DR-1", revision: 4, deadline: 9000 };
const allowed: Record<string, ComposerSend> = {
  "editing+seal": { phase: "sealing" },
  "sealing+sealed": queuedAt9000,
  "sealing+sealFailed": { phase: "editing" },
  "sealing+sealUnknown": { phase: "unconfirmed", save },
  "sealing+stale": { phase: "stopped", message: "Changed." },
  "unconfirmed+check": { phase: "checking", save },
  "checking+sealed": queuedAt9000,
  "checking+sealFailed": { phase: "editing" },
  "checking+sealUnknown": { phase: "unconfirmed", save },
  "checking+stale": { phase: "stopped", message: "Changed." },
  "queued+due": { phase: "releasing", draftId: "DR-1", revision: 4, forced: false },
  "queued+sendNow": { phase: "releasing", draftId: "DR-1", revision: 4, forced: true },
  "queued+undo": { phase: "canceling", draftId: "DR-1", revision: 4 },
  "releasing+waiting": { phase: "queued", draftId: "DR-1", revision: 4, deadline: 7000 },
  "releasing+sent": { phase: "editing" },
  "releasing+failed": { phase: "failed", draftId: "DR-1", revision: 4, message: "Undo failed. Already sent." },
  "releasing+stale": { phase: "stopped", message: "Changed." },
  "canceling+canceled": { phase: "editing" },
  "canceling+failed": { phase: "failed", draftId: "DR-1", revision: 4, message: "Undo failed. Already sent." },
  "canceling+stale": { phase: "stopped", message: "Changed." },
  "failed+sendNow": { phase: "releasing", draftId: "DR-1", revision: 4, forced: true },
  "failed+undo": { phase: "canceling", draftId: "DR-1", revision: 4 },
};

const listed = (fields: Partial<DraftItem>): DraftItem =>
  ({
    name: "DR-1",
    draft_state: "editing",
    draft_revision: 3,
    sealed_by: null,
    sealed_sha256: null,
    send_after: null,
    ...fields,
  }) as DraftItem;
const queuedSeal = (fields: Partial<DraftItem>): DraftItem =>
  listed({ draft_state: "queued_undo", draft_revision: 4, sealed_by: "a@x.example", sealed_sha256: "sha-1", supports_send_revision: true, ...fields });

describe("composer send transitions", () => {
  for (const [phase, state] of Object.entries(states)) {
    for (const [type, event] of Object.entries(events)) {
      const key = `${phase}+${type}`;
      it(`${key} -> ${allowed[key]?.phase ?? "rejected"}`, () => {
        expect(nextComposerSend(state, event)).toEqual(allowed[key] ?? null);
      });
    }
  }

  it("checks a stored queued draft against the live thread before it may send", () => {
    const draft = queuedSeal({ name: "DR-9", draft_revision: 7, send_after: "2026-12-15 10:00:05" });
    expect(initialComposerSend(draft, "THREAD-A", "a@x.example")).toEqual({
      phase: "checking",
      save: {
        draftId: "DR-9",
        threadId: "THREAD-A",
        revision: 7,
        savedRevision: null,
        payloadSha256: "sha-1",
        sealedBy: "a@x.example",
      },
    });
  });

  it("checks a queued draft at revision 1, which an older server may have sealed, at that same revision", () => {
    const draft = queuedSeal({ draft_revision: 1 });
    const checking = initialComposerSend(draft, "THREAD-A", "a@x.example");
    expect(checking).toMatchObject({ phase: "checking", save: { revision: 1, savedRevision: null } });
    if (checking.phase !== "checking") throw new Error("expected checking");
    expect(recheckedSeal(draft, checking.save, 0)).toEqual({ type: "sealed", draftId: "DR-1", revision: 1, deadline: 0 });
    expect(recheckedSeal(queuedSeal({ draft_revision: 2 }), checking.save, 0)).toMatchObject({ type: "stale" });
  });

  it.each([
    ["an unreadable revision", queuedSeal({ draft_revision: undefined } as unknown as Partial<DraftItem>), "THREAD-A"],
    ["revision 0", queuedSeal({ draft_revision: 0 }), "THREAD-A"],
    ["a fractional revision", queuedSeal({ draft_revision: 2.5 }), "THREAD-A"],
    ["no sealer", queuedSeal({ sealed_by: null }), "THREAD-A"],
    ["no sealed hash", queuedSeal({ sealed_sha256: null }), "THREAD-A"],
    ["no thread to check", queuedSeal({}), null],
  ])("stops a queued draft with %s", (_label, draft, threadId) => {
    expect(initialComposerSend(draft, threadId, "a@x.example")).toEqual({
      phase: "stopped",
      message: "Couldn't read this message's send state. Close and reopen it.",
    });
  });

  it("stops a queued draft sealed by someone other than the signed-in user", () => {
    expect(initialComposerSend(queuedSeal({}), "THREAD-A", "b@x.example")).toEqual({
      phase: "stopped",
      message: "Only the person who sealed this message can undo or send it.",
    });
  });

  it("opens any other draft for editing", () => {
    const draft = { name: "DR-9", draft_state: "stale", send_after: null } as DraftItem;
    expect(initialComposerSend(draft, "THREAD-A", "a@x.example")).toEqual({ phase: "editing" });
    expect(initialComposerSend(null, null, "a@x.example")).toEqual({ phase: "editing" });
  });
});

describe("rechecking a lost seal answer", () => {

  it("adopts the seal when the queued draft carries the sealed payload", () => {
    const draft = queuedSeal({ send_after: "1970-01-01 00:00:05" });
    expect(recheckedSeal(draft, save, 0)).toEqual({ type: "sealed", draftId: "DR-1", revision: 4, deadline: 5000 });
  });

  it.each([{}, { supports_send_revision: false }])("stops when the server does not fence sends by revision (%o)", (flag) => {
    const { supports_send_revision: _omitted, ...legacy } = queuedSeal({});
    const draft = { ...legacy, ...flag } as DraftItem;
    expect(recheckedSeal(draft, save, 0)).toEqual({
      type: "stale",
      message: "The mail server needs an update before this app can send with Undo. Your draft is saved.",
    });
  });

  it("returns to editing when the draft is still the unsealed save", () => {
    expect(recheckedSeal(listed({}), save, 0)).toEqual({ type: "sealFailed" });
  });

  it.each(["editing", "proposed"] as const)("reopens sparse and fully identified %s saves", (draft_state) => {
    const sparse = listed({ draft_state });
    const live = { ...sparse, thread_id: save.threadId, payload_sha256: save.payloadSha256, supports_send_revision: true };
    expect(recheckedSeal(sparse, save, 0)).toEqual({ type: "sealFailed" });
    expect(recheckedSeal(live, save, 0)).toEqual({ type: "sealFailed" });
  });

  it.each([{ name: "DR-2" }, { thread_id: "THREAD-B" }, { payload_sha256: "other" }])(
    "stops when live identity contradicts the saved draft (%o)", (fields) => {
      expect(recheckedSeal(listed(fields), save, 0).type).toBe("stale");
      expect(recheckedSeal(queuedSeal(fields), save, 0).type).toBe("stale");
    },
  );

  it.each([{ sealed_by: save.sealedBy }, { sealed_sha256: save.payloadSha256 }, { send_after: "1970-01-01 00:00:05" }])(
    "rejects residual seal data on an editable draft (%o)", (fields) => {
      expect(recheckedSeal(listed(fields), save, 0).type).toBe("stale");
    },
  );

  it.each([[3, 3], [3, 5], [0, 1], [1.5, 2.5], [Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER + 1]])(
    "rejects invalid saved and intended seal revisions (%s, %s)", (savedRevision, revision) => {
      const live = listed({ draft_revision: savedRevision });
      expect(recheckedSeal(live, { ...save, savedRevision, revision }, 0).type).toBe("stale");
    },
  );

  it.each(["", "soon", "2026-02-30 00:00:00", "2026-01-01", 123])(
    "never schedules an immediate release for a malformed deadline (%s)", (value) => {
      const live = queuedSeal({ send_after: value as string });
      expect(recheckedSeal(live, save, 123).type).toBe("stale");
    },
  );

  it("uses the current time only for a null or omitted deadline", () => {
    const { send_after: _unused, ...sparse } = queuedSeal({});
    for (const draft of [sparse as DraftItem, queuedSeal({})]) {
      expect(recheckedSeal(draft, save, 123)).toMatchObject({ type: "sealed", deadline: 123 });
    }
  });

  it.each([
    ["sealed with another payload", queuedSeal({ sealed_sha256: "sha-2" })],
    ["resealed with the same payload after a cancel", queuedSeal({ draft_revision: 6 })],
    ["sealed by another human", queuedSeal({ sealed_by: "b@x.example" })],
    ["sealed without a readable revision", queuedSeal({ draft_revision: undefined } as unknown as Partial<DraftItem>)],
    ["edited since", listed({ draft_revision: 5 })],
    ["blocked by an inbound reply", listed({ draft_state: "stale" })],
  ])("stops when the draft was %s", (_label, draft) => {
    expect(recheckedSeal(draft, save, 0)).toEqual({
      type: "stale",
      message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
    });
  });

  it.each([undefined, 0, Number.NaN])("never adopts or reopens a save without a readable revision (%s)", (revision) => {
    const unreadable = { ...save, revision, savedRevision: revision } as unknown as SealedSave;
    const message = "This message changed after you sealed it. Close and reopen it to see where it stands.";
    expect(recheckedSeal(queuedSeal({ draft_revision: Number.NaN }), unreadable, 0)).toEqual({ type: "stale", message });
    expect(recheckedSeal(listed({ draft_revision: revision } as unknown as Partial<DraftItem>), unreadable, 0)).toEqual({ type: "stale", message });
  });

  it("never treats a draft found already queued as unsealed when it is back in editing", () => {
    expect(recheckedSeal(listed({ draft_revision: 3 }), { ...save, savedRevision: null }, 0)).toEqual({
      type: "stale",
      message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
    });
  });

  it("stops and points to Sent when the draft is no longer listed", () => {
    expect(recheckedSeal(undefined, save, 0)).toEqual({
      type: "stale",
      message: "This message is no longer a draft. Check Sent before writing it again.",
    });
  });
});
