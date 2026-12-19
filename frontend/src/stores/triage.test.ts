import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function ok(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

function inbox(...ids: string[]) {
  const store = useMailStore(createPinia());
  store.conversations = ids.map((thread_id) => ({
    thread_id, email_account: "work", folder_state: "inbox", split_category: "primary",
    starred: false, pinned: false, seen: true, thread_rev: 1, inbound_rev: 1, last_triage_op_id: null,
  } as ConversationRow));
  const http = vi.spyOn(getPlatform(), "httpFetch").mockResolvedValue(ok({ status: "applied" }));
  return { store, http };
}

function pendingRequest() {
  let resolve!: (value: ReturnType<typeof ok>) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<ReturnType<typeof ok>>((pass, fail) => { resolve = pass; reject = fail; });
  return { promise, resolve, reject };
}

afterEach(() => vi.restoreAllMocks());

it("offers bulk undo only for accepted writes and reports the partial outcome", async () => {
  const { store, http } = inbox("a", "b");
  store.selectAllVisible();
  http.mockRejectedValueOnce(new Error("Refused"));
  await store.runBulkTriage("archive");
  expect(store.toast?.tone).toBe("amber");
  expect(store.toast?.message).toContain("1 of 2");
  expect(store.toast?.undoable?.map((item) => item.threadId)).toEqual(["b"]);
  expect(store.conversations.map((row) => row.folder_state)).toEqual(["inbox", "archived"]);
  store.dismissToast();
});

it("applies immediate Undo locally but never submits it for a rejected archive", async () => {
  const { store, http } = inbox("a");
  const pending = pendingRequest();
  http.mockReturnValueOnce(pending.promise);
  const archive = store.runTriage("a", "archive");
  const undo = store.undoLastTriage();
  expect(store.conversations[0]?.folder_state).toBe("inbox");
  pending.reject(new Error("Refused"));
  expect(await archive).toBeNull();
  await undo;
  expect(http).toHaveBeenCalledTimes(1);
  expect(store.conversations[0]).toMatchObject({ folder_state: "inbox", thread_rev: 1, last_triage_op_id: null });
  store.dismissToast();
});

it("undo failure preserves a concurrent pin and cannot undo the same token twice", async () => {
  const { store, http } = inbox("a");
  await store.runTriage("a", "archive");
  const pending = pendingRequest();
  http.mockReturnValueOnce(pending.promise);
  const undo = store.undoLastTriage();
  await store.undoLastTriage();
  await store.toggleFlag("a", "pin");
  pending.reject(new Error("Refused"));
  await undo;
  expect(store.conversations[0]).toMatchObject({ folder_state: "archived", pinned: true, thread_rev: 2 });
  expect(http.mock.calls.filter(([req]) => req.url.endsWith(".undo_triage"))).toHaveLength(1);
  store.dismissToast();
});

it("a late refusal cannot replace an inbound update", async () => {
  const { store, http } = inbox("a");
  const pending = pendingRequest();
  http.mockReturnValueOnce(pending.promise);
  const archive = store.runTriage("a", "archive");
  store.conversations = store.conversations.map((row) => ({
    ...row, inbound_rev: 2, thread_rev: 3, folder_state: "inbox", last_triage_op_id: "inbound",
  }));
  pending.reject(new Error("Refused"));
  await archive;
  expect(store.conversations[0]).toMatchObject({ inbound_rev: 2, thread_rev: 3, last_triage_op_id: "inbound" });
  store.dismissToast();
});

it("refreshes proposals before returning and never treats a proposal as an applied archive", async () => {
  const { store, http } = inbox("a");
  http.mockResolvedValueOnce(ok({ status: "proposed" })).mockResolvedValueOnce(ok([{ name: "pending" }]));
  expect(await store.runTriage("a", "archive", { via: "webmcp" })).toBeNull();
  expect(store.proposals).toEqual([{ name: "pending" }]);
  expect(store.conversations[0]).toMatchObject({ folder_state: "inbox", thread_rev: 1 });
  expect(store.toast?.undoable).toBeUndefined();
  store.dismissToast();
});

it("ignores an old profile's reply and does not send its pending undo as the new user", async () => {
  const { store, http } = inbox("a");
  const pending = pendingRequest();
  http.mockReturnValueOnce(pending.promise);
  const archive = store.runTriage("a", "archive");
  const undo = store.undoLastTriage();
  store.currentUser = "other@example.org";
  store.dismissToast();
  pending.resolve(ok({ status: "applied" }));
  expect(await archive).toBeNull();
  await undo;
  expect(http).toHaveBeenCalledTimes(1);
  expect(store.toast).toBeNull();
});
