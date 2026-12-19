import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function pendingFailure() {
  let reject!: (err: Error) => void;
  const promise = new Promise<never>((_, fail) => { reject = fail; });
  return { promise, reject };
}

function inbox() {
  const store = useMailStore(createPinia());
  store.conversations = [{
    thread_id: "work", folder_state: "inbox", starred: false, pinned: false, seen: true,
  } as ConversationRow];
  const http = vi.spyOn(getPlatform(), "httpFetch").mockResolvedValue({
    status: 200, ok: true, headers: {}, bodyText: '{"message":{"ok":true,"data":{}}}',
  });
  const first = pendingFailure();
  http.mockReturnValueOnce(first.promise);
  return { store, http, first };
}

afterEach(() => vi.restoreAllMocks());

it("only rolls back the failed flag, preserving newer flags and row updates", async () => {
  const { store, first } = inbox();
  const star = store.toggleFlag("work", "star");
  await store.toggleFlag("work", "pin");
  await store.toggleFlag("work", "mark_unread");
  store.conversations = store.conversations.map((row) => ({ ...row, thread_rev: 9 }));
  first.reject(new Error("Refused"));
  await star;
  expect(store.conversations[0]).toMatchObject({ starred: false, pinned: true, seen: false, thread_rev: 9 });
  store.dismissToast();
});

it("keeps a confirmed repeat of the same flag when the first request fails", async () => {
  const { store, first } = inbox();
  const star = store.toggleFlag("work", "star");
  await store.toggleFlag("work", "star");
  first.reject(new Error("Refused"));
  await star;
  expect(store.conversations[0]?.starred).toBe(true);
  store.dismissToast();
});

it("rolls back both rejected changes to the same flag", async () => {
  const { store, first, http } = inbox();
  const star = store.toggleFlag("work", "star");
  const second = pendingFailure();
  http.mockReturnValueOnce(second.promise);
  const unstar = store.toggleFlag("work", "unstar");
  first.reject(new Error("Refused"));
  await star;
  second.reject(new Error("Refused"));
  await unstar;
  expect(store.conversations[0]?.starred).toBe(false);
  store.dismissToast();
});
