import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import type { ConversationRow, TodoItem } from "@/client/types";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function inbox() {
  const store = useMailStore(createPinia());
  store.conversations = ["VIP", "INBOX"].map((id) => ({
    thread_id: id, email_account: "work", imap_folder: id, folder_state: "inbox", seen: true,
  } as ConversationRow));
  store.updateSettings({ enableSplitInbox: true, readerLayout: "modal", customSplits: [{
    id: "vip", name: "VIP", enabled: true, senders: [], keywords: [],
    accounts: ["work"], unreadOnly: false, imapFolder: "VIP",
  }] }, false);
  return store;
}

afterEach(() => vi.restoreAllMocks());

it("keeps the IMAP folder constraint when an account is specified and closes a hidden reader on edit", async () => {
  const store = inbox();
  store.activeSplit = "custom:vip";
  store.toggleThreadMultiSelect("VIP");
  store.modalReaderOpen = true;
  await nextTick();
  expect(store.visibleConversations.map((row) => row.thread_id)).toEqual(["VIP"]);
  expect(store.settings.customSplits.map(store.countForCustomSplit)).toEqual([1]);
  store.updateCustomSplit("vip", { imapFolder: "INBOX" });
  await nextTick();
  expect(store.visibleConversations.map((row) => row.thread_id)).toEqual(["INBOX"]);
  expect(store.selectedThreadId).toBeNull();
  expect(store.selectedThreadIds).toEqual([]);
  expect(store.modalReaderOpen).toBe(false);
});

it.each(["archived", "todos", "proposals"] as const)("keeps hidden inbox mail out of empty %s keyboard navigation", async (folder) => {
  const store = inbox();
  const http = vi.spyOn(getPlatform(), "httpFetch").mockRejectedValue(new Error("Unexpected request"));
  store.toggleThreadMultiSelect("VIP");
  store.activeFolder = folder;
  await nextTick();
  expect(store.selectedThreadId).toBeNull();
  store.moveSelection(1);
  store.extendSelectionBy(1);
  expect(store.selectedThreadIds).toEqual([]);
  expect(store.selectedThreadId).toBeNull();
  expect(http).not.toHaveBeenCalled();
});

it("keeps a linked ToDo thread until the last matching item disappears", async () => {
  const store = inbox();
  store.todos = [{ name: "task", thread_id: "VIP" } as TodoItem];
  store.selectedThreadId = "VIP";
  store.activeFolder = "todos";
  await nextTick();
  expect(store.selectedThreadId).toBe("VIP");
  store.todos = [];
  await nextTick();
  expect(store.selectedThreadId).toBeNull();
});

it("restores mobile navigation after a cold failure but preserves a cached reader on refresh failure", async () => {
  const store = inbox();
  store.setMobileViewport(true);
  const success = { message: { ok: true, data: { thread: store.conversations[0] } } };
  vi.spyOn(getPlatform(), "httpFetch")
    .mockRejectedValueOnce(new Error("Offline"))
    .mockResolvedValueOnce({ status: 200, ok: true, headers: {}, bodyText: JSON.stringify(success) })
    .mockRejectedValue(new Error("Offline"));
  await store.openThread("VIP");
  expect(store.mobileReaderOpen).toBe(false);
  await store.openThread("VIP");
  await store.openThread("VIP");
  expect(store.mobileReaderOpen).toBe(true);
  expect(store.activeConversation?.thread.thread_id).toBe("VIP");
  store.dismissToast();
});
