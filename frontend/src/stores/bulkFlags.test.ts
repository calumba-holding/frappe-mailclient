import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

const applied = { status: 200, ok: true, headers: {}, bodyText: '{"message":{"ok":true,"data":{"status":"applied"}}}' };
const refused = { ...applied, bodyText: '{"message":{"ok":false,"error":{"code":"NOT_FOUND","message":"Unavailable"}}}' };

function inbox() {
  const store = useMailStore(createPinia());
  store.conversations = ["work", "personal"].map((thread_id) => ({
    thread_id, email_account: thread_id, folder_state: "inbox", split_category: "primary", starred: false,
  } as ConversationRow));
  store.selectAllVisible();
  const http = vi.spyOn(platform.getPlatform(), "httpFetch").mockResolvedValue(applied);
  return { store, http };
}

afterEach(() => vi.restoreAllMocks());

it("keeps the original error when all bulk flag updates fail", async () => {
  const { store, http } = inbox();
  http.mockResolvedValue(refused);
  await store.runBulkFlag("star");
  expect(store.toast).toMatchObject({ tone: "error", message: "Unavailable" });
  expect(store.conversations.map((row) => row.starred)).toEqual([false, false]);
  store.dismissToast();
});

it("does not replace a newer partial result with a superseded bulk success", async () => {
  const { store, http } = inbox();
  let resolve!: (value: typeof applied) => void;
  http.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const first = store.runBulkFlag("star");
  http.mockResolvedValueOnce(applied).mockResolvedValueOnce(refused);
  await store.runBulkFlag("unstar");
  resolve(applied);
  await first;
  expect(store.toast).toMatchObject({ tone: "amber", message: "Updated 1 of 2 conversations." });
  expect(store.conversations.map((row) => row.starred)).toEqual([false, true]);
  store.dismissToast();
});

it("distinguishes local queued flags from server confirmations", async () => {
  const desktop = createTauriPlatformBridge();
  if (!desktop.offlineStore) throw new Error("Missing desktop queue");
  const enqueue = vi.spyOn(desktop.offlineStore, "enqueueOp").mockResolvedValue(1);
  vi.spyOn(desktop.offlineStore, "saveSnapshot").mockResolvedValue(undefined);
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  const { store, http } = inbox();
  store.currentUser = "a@example.org";
  store.serverUrl = "https://mail.example.org";
  http.mockRejectedValueOnce(new Error("Offline"));
  await store.runBulkFlag("star");
  expect(enqueue).toHaveBeenCalledTimes(1);
  expect(store.toast?.message).toContain("1 pending sync");
  expect(store.conversations.map((row) => row.starred)).toEqual([true, true]);
  store.dismissToast();
});
