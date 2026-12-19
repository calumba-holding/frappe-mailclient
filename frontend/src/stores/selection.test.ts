import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import type { ConversationRow } from "@/client/types";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function inbox() {
  const store = useMailStore(createPinia());
  store.conversations = ["work", "personal"].map((id) => ({
    thread_id: id, email_account: id, subject: id, participants: [id], folder_state: "inbox",
    split_category: id === "work" ? "primary" : "updates",
  } as unknown as ConversationRow));
  return store;
}

afterEach(() => vi.restoreAllMocks());

it("filters bulk targets before dispatch and rebases a hidden range anchor", async () => {
  const store = inbox();
  const http = vi.spyOn(getPlatform(), "httpFetch").mockResolvedValue({
    status: 200, ok: true, headers: {}, bodyText: '{"message":{"ok":true,"data":{}}}',
  });
  store.selectAllVisible();
  store.selectedAccount = "personal";
  await store.runBulkFlag("star");
  expect(http).toHaveBeenCalledTimes(1);
  expect(http.mock.calls[0]?.[0].body).toContain('"thread_id":"personal"');
  expect(store.selectedThreadIds).toEqual(["personal"]);
  expect(store.selectionAnchorThreadId).toBe("personal");
  store.selectedAccount = null;
  await nextTick();
  expect(store.selectedThreadIds).toEqual(["personal"]);
});

it.each(["account", "search", "split"])("cannot fall back to a hidden conversation after changing %s", async (filter) => {
  const store = inbox();
  const http = vi.spyOn(getPlatform(), "httpFetch").mockRejectedValue(new Error("Unexpected request"));
  store.toggleThreadMultiSelect("personal");
  if (filter === "account") store.selectedAccount = "work";
  if (filter === "search") store.searchQuery = "work";
  if (filter === "split") {
    store.updateSettings({ enableSplitInbox: true }, false);
    store.activeSplit = "primary";
  }
  await nextTick();
  expect(store.selectedThreadIds).toEqual([]);
  expect(store.selectedThreadId).toBeNull();
  expect(store.selectionAnchorThreadId).toBeNull();
  await store.runBulkFlag("pin");
  await store.runBulkTriage("archive");
  expect(http).not.toHaveBeenCalled();
});

it("clears a deselected range anchor when the last selected row disappears", async () => {
  const store = inbox();
  store.toggleThreadMultiSelect("work");
  store.toggleThreadMultiSelect("personal");
  store.toggleThreadMultiSelect("work");
  store.selectedAccount = "work";
  await nextTick();
  expect(store.selectedThreadIds).toEqual([]);
  expect(store.selectionAnchorThreadId).toBeNull();
});
