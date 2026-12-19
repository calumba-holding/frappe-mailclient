import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

const hits = (thread_ids: string[]) => ({ thread_ids, rows: [] });

function inbox() {
  const desktop = createTauriPlatformBridge();
  if (!desktop.offlineStore) throw new Error("Missing offline store");
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  const search = vi.spyOn(desktop.offlineStore, "searchRows").mockResolvedValue(hits([]));
  const http = vi.spyOn(desktop, "httpFetch").mockRejectedValue(new Error("Unexpected request"));
  const store = useMailStore(createPinia());
  store.serverUrl = "https://mail.example.org";
  store.currentUser = "alice@example.org";
  store.conversations = ["work", "personal"].map((id) => ({
    thread_id: id, email_account: id, subject: id, participants: [id], folder_state: "inbox",
  } as unknown as ConversationRow));
  return { store, search, http, visible: () => store.visibleConversations.map((row) => row.thread_id) };
}

const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
afterEach(() => vi.restoreAllMocks());

it("excludes previous full-text hits from bulk actions immediately on typing", async () => {
  const { store, search, http, visible } = inbox();
  search.mockResolvedValueOnce(hits(["work"])).mockResolvedValueOnce(hits(["personal"]));
  store.searchQuery = "invoice";
  await settle();
  expect(visible()).toEqual(["work"]);
  store.selectAllVisible();
  store.searchQuery = "receipt";
  expect(visible()).toEqual([]);
  await store.runBulkFlag("star");
  expect(http).not.toHaveBeenCalled();
  await settle();
  expect(visible()).toEqual(["personal"]);
  expect(store.selectedThreadIds).toEqual([]);
});

it.each(["query", "currentUser", "serverUrl"])("ignores an earlier search after changing %s", async (field) => {
  const { store, search, visible } = inbox();
  let resolve!: (ids: string[]) => void;
  search.mockReturnValueOnce(new Promise((done) => { resolve = (ids) => done(hits(ids)); })).mockResolvedValue(hits(["personal"]));
  store.searchQuery = "invoice";
  await settle();
  if (field === "query") {
    store.searchQuery = "receipt";
    store.searchQuery = "invoice";
  } else if (field === "currentUser") {
    store.currentUser = "bob@example.org";
  } else {
    store.serverUrl = "https://other.example.org";
  }
  await settle();
  expect(visible()).toEqual(["personal"]);
  resolve(["work"]);
  await settle();
  expect(visible()).toEqual(["personal"]);
});

it("keeps local subject matches when the offline index fails", async () => {
  const { store, search, visible } = inbox();
  search.mockResolvedValueOnce(hits(["work"])).mockRejectedValueOnce(new Error("Index unavailable"));
  store.searchQuery = "invoice";
  await settle();
  store.searchQuery = "personal";
  await settle();
  expect(visible()).toEqual(["personal"]);
});
