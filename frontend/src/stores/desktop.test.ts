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
  server_url: server, user, boot: null, accounts: [], conversations: [{ thread_id: "work", subject }],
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
