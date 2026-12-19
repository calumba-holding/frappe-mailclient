import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function inbox(fail?: "triage" | "undo_triage") {
  const store = useMailStore(createPinia());
  store.conversations = ["first", "second", "third"].map((thread_id) => ({
    thread_id, email_account: thread_id, seen: false, folder_state: "inbox", split_category: "primary",
    thread_rev: 1, inbound_rev: 1, last_triage_op_id: null,
  } as ConversationRow));
  const undone: string[] = [];
  const http = vi.spyOn(getPlatform(), "httpFetch").mockImplementation(async (request) => {
    const url = new URL(request.url, "http://localhost");
    const op = url.pathname.split(".").at(-1);
    const { thread_id } = JSON.parse(request.body ?? "{}") as { thread_id: string };
    if (op === "undo_triage") undone.push(thread_id);
    if (op === fail && thread_id === "second") throw new Error("Conflict");
    const data = op === "get_conversation"
      ? { thread: store.conversations.find((row) => row.thread_id === url.searchParams.get("thread_id")) }
      : { status: op === "undo_triage" ? "undone" : "applied", thread_id };
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
  });
  store.toggleThreadMultiSelect("first");
  store.toggleThreadMultiSelect("second");
  return { store, http, undone };
}

afterEach(() => vi.restoreAllMocks());

it("warns about a partial undo and leaves the restored message unread", async () => {
  const { store, http } = inbox("undo_triage");
  await store.runBulkTriage("archive");
  await store.undoLastTriage();
  expect(store.toast).toMatchObject({ tone: "amber", message: "Undid triage on 1 of 2 conversations." });
  expect(store.conversations.map((row) => row.folder_state)).toEqual(["inbox", "archived", "inbox"]);
  expect(store.selectedThreadId).toBe("first");
  expect(store.totalInboxUnread).toBe(2);
  expect(http.mock.calls.some(([request]) => request.url.endsWith(".toggle_flag"))).toBe(false);
  store.dismissToast();
});

it("immediately undoes a pending batch but only submits inverses for accepted writes", async () => {
  const { store, undone } = inbox("triage");
  const archive = store.runBulkTriage("archive");
  const undo = store.undoLastTriage();
  expect(store.totalInboxUnread).toBe(3);
  expect(undone).toEqual([]);
  await Promise.all([archive, undo]);
  expect(undone).toEqual(["first"]);
  expect(store.totalInboxUnread).toBe(3);
  expect(store.toast?.undoable).toBeUndefined();
  store.dismissToast();
});

it.each(["archive", "undo"] as const)("a late %s cannot steal a newer Undo button", async (step) => {
  const { store, undone } = inbox(step === "archive" ? "triage" : undefined);
  const archive = store.runBulkTriage("archive");
  if (step === "undo") await archive;
  const earlier = step === "archive" ? archive : store.undoLastTriage();
  await Promise.all([earlier, store.runTriage("third", "trash")]);
  expect(store.toast?.undoable?.map((item) => item.threadId)).toEqual(["third"]);
  await store.undoLastTriage();
  expect(undone.at(-1)).toBe("third");
  expect(store.conversations[2]?.folder_state).toBe("inbox");
  store.dismissToast();
});

it.each(["filter", "selection"])("respects a new %s during undo", async (change) => {
  const { store } = inbox();
  await store.runBulkTriage("archive");
  const undo = store.undoLastTriage();
  if (change === "filter") store.selectedAccount = "third";
  else await store.selectThread("second", undefined, false);
  await undo;
  expect(store.selectedThreadId).toBe(change === "filter" ? "third" : "second");
  store.dismissToast();
});
