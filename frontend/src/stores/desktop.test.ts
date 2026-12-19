import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import type { OfflineSnapshotData } from "@/platform/types";
import { useMailStore } from "./mail";

const server = "https://mail.example.org";
const user = "alice@example.org";

function inbox() {
  const desktop = createTauriPlatformBridge();
  const sqlite = desktop.offlineStore;
  if (!sqlite) throw new Error("Missing offline store");
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  vi.spyOn(desktop, "clearActiveProfile").mockResolvedValue(undefined);
  const sync = vi.spyOn(desktop, "triggerSyncOutbox").mockResolvedValue({
    synced: 0, pending: 0, conflicts: 0, is_offline: false,
  });
  const store = useMailStore(createPinia());
  store.serverUrl = server;
  store.currentUser = user;
  store.authState = "authenticated";
  return { store, sqlite, sync };
}

afterEach(() => { vi.restoreAllMocks(); });

it("only accepts sync events for the active desktop profile", () => {
  const { store } = inbox();
  const status = {
    authenticated: true, server_url: server, user, is_offline: true, syncing: true,
    pending_outbox_count: 7, conflict_outbox_count: 3, latest_seq: 42,
  };
  store.applySyncStatus({ ...status, server_url: "https://other.example.org" });
  store.applySyncStatus({ ...status, user: "other@example.org" });
  store.applySyncStatus({ ...status, authenticated: false });
  expect([store.latestSeq, store.pendingSyncCount, store.conflictSyncCount, store.syncingOutbox]).toEqual([0, 0, 0, false]);
  store.applySyncStatus(status);
  expect([store.latestSeq, store.pendingSyncCount, store.conflictSyncCount, store.syncingOutbox]).toEqual([42, 7, 3, true]);
});

it.each(["retry", "discard"] as const)("ignores late %s after signing back in as the same user", async (action) => {
  const { store, sqlite, sync } = inbox();
  vi.spyOn(sqlite, "retryConflicts").mockResolvedValue(1);
  vi.spyOn(sqlite, "discardConflicts").mockResolvedValue(1);
  const pending = action === "retry" ? store.retrySyncConflicts() : store.discardSyncConflicts();
  store.handleSessionExpired();
  store.currentUser = user;
  store.authState = "authenticated";
  store.conflictSyncCount = 3;
  await pending;
  expect(store.conflictSyncCount).toBe(3);
  expect(store.toast?.message).toContain("Session expired");
  expect(sync).not.toHaveBeenCalled();
  store.dismissToast();
});

const snapshot = (subject: string): OfflineSnapshotData => ({
  server_url: server, user, boot: null, accounts: [{ name: "ops", enabled_in_mailclient: true }], conversations: [{ thread_id: "work", email_account: "ops", subject }],
  details: {}, proposals: [], todos: [], imap_configs: {}, latest_seq: 12,
  pending_outbox_count: 0, conflict_outbox_count: 0, updated_at: 1,
});

it("keeps the newer SQLite rows at the same cursor and respects a cleared selection", async () => {
  const { store, sqlite } = inbox();
  let release!: (snap: OfflineSnapshotData) => void;
  vi.spyOn(sqlite, "loadSnapshot")
    .mockReturnValueOnce(new Promise((resolve) => { release = resolve; }))
    .mockResolvedValueOnce(snapshot("new"));
  vi.spyOn(sqlite, "getDetail").mockResolvedValue(null);
  store.selectedThreadId = "work";
  const first = store.reloadFromSqlite();
  store.selectedThreadId = null;
  await store.reloadFromSqlite();
  release(snapshot("old"));
  await first;
  expect(store.conversations[0]?.subject).toBe("new");
  expect(store.selectedThreadId).toBeNull();
});

it.each(["reload", "flush", "discard"] as const)("keeps a native status newer than a %s response", async (action) => {
  const { store, sqlite, sync } = inbox();
  vi.spyOn(sqlite, "loadSnapshot").mockResolvedValue(snapshot("new"));
  vi.spyOn(sqlite, "discardConflicts").mockResolvedValue(1);
  sync.mockResolvedValue({ synced: 0, pending: 1, conflicts: 1, is_offline: false });
  const pending = action === "reload" ? store.reloadFromSqlite()
    : action === "flush" ? store.flushOutbox() : store.discardSyncConflicts();
  store.applySyncStatus({
    authenticated: true, server_url: server, user, is_offline: true, syncing: false,
    pending_outbox_count: 7, conflict_outbox_count: 3, latest_seq: 12,
  });
  await pending;
  expect([store.pendingSyncCount, store.conflictSyncCount, store.isOffline]).toEqual([7, 3, true]);
  if (action === "reload") expect(store.conversations[0]?.subject).toBe("new");
  store.dismissToast();
});

it("purges revoked rows, the reader and cached details even when the last account disappears", async () => {
  const { store, sqlite } = inbox();
  const cached = snapshot("private");
  vi.spyOn(sqlite, "loadSnapshot")
    .mockResolvedValueOnce(cached)
    .mockResolvedValueOnce({ ...cached, accounts: [], details: { work: { thread: cached.conversations[0], drafts: [] } } });
  await store.reloadFromSqlite();
  expect(store.conversations).toHaveLength(1);
  store.selectedThreadId = "work";
  store.mobileReaderOpen = true;
  await store.reloadFromSqlite();
  expect(store.conversations).toEqual([]);
  expect(store.detailCache).toEqual({});
  expect(store.selectedThreadId).toBeNull();
  expect(store.mobileReaderOpen).toBe(false);
});

it("continues at the SQLite snapshot edge without duplicating or downgrading threads", async () => {
  const { store, sqlite } = inbox();
  const row = { email_account: "ops", folder_state: "inbox", last_message_at: "2026-12-01", thread_rev: 2 };
  const conversations = Array.from({ length: 500 }, (_, i) => ({ ...row, thread_id: String(999 - i) }));
  vi.spyOn(sqlite, "loadSnapshot").mockResolvedValue({ ...snapshot("recent"), conversations });
  const page = vi.spyOn(sqlite, "queryConversations").mockResolvedValue({
    rows: [
      { ...row, thread_id: "500", thread_rev: 1 },
      { ...row, thread_id: "499" },
      { ...row, thread_id: "498", email_account: "revoked" },
    ],
    next_before: null,
  });
  await store.reloadFromSqlite();
  expect(store.canLoadOlder).toBe(true);
  await Promise.all([store.loadOlderConversations(), store.loadOlderConversations()]);
  expect(page).toHaveBeenCalledTimes(1);
  expect(page).toHaveBeenCalledWith(server, user, expect.objectContaining({
    before: { thread_id: "500", last_message_at: row.last_message_at },
  }));
  expect(store.conversations).toHaveLength(501);
  expect(store.conversations.find((r) => r.thread_id === "500")?.thread_rev).toBe(2);
  expect(store.conversations.some((r) => r.thread_id === "499")).toBe(true);
  expect(store.canLoadOlder).toBe(false);
});
