import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getBootPayload, setRuntimeBootPayload } from "@/client/api";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

const offline = { synced: 0, pending: 0, conflicts: 0, is_offline: true };

function inbox(user = "bob@example.org") {
  const desktop = { ...platform.getPlatform(), kind: "desktop" as const, offlineStore: createTauriPlatformBridge().offlineStore };
  if (!desktop.offlineStore) throw new Error("Missing offline store");
  vi.spyOn(desktop.offlineStore, "saveSnapshot").mockResolvedValue(undefined);
  const sync = vi.spyOn(desktop, "triggerSyncOutbox").mockResolvedValue(offline);
  let started!: () => void;
  const bootStarted = new Promise<void>((resolve) => { started = resolve; });
  const http = vi.spyOn(desktop, "httpFetch").mockImplementation(async (request) => {
    if (request.url.endsWith(".get_boot_context")) started();
    const data = request.url.endsWith(".get_boot_context") ? { user }
      : request.url.includes(".list_conversations") ? { conversations: [], latest_seq: 7 } : [];
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
  });
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  const store = useMailStore(createPinia());
  store.serverUrl = "https://mail.example.org";
  store.currentUser = "alice@example.org";
  store.authState = "authenticated";
  return { store, sync, http, bootStarted };
}

afterEach(() => {
  vi.restoreAllMocks();
  setRuntimeBootPayload(null);
});

it("publishes the matching profile and refreshes the mailbox when back online", async () => {
  const { store } = inbox("alice@example.org");
  await store.flushOutbox();
  expect(store.authState).toBe("authenticated");
  expect(getBootPayload().user).toBe("alice@example.org");
  expect(store.isOffline).toBe(false);
  expect(store.latestSeq).toBe(7);
});

it("cannot sign the user back in after switching servers during a boot request", async () => {
  const { store, bootStarted } = inbox("alice@example.org");
  const flush = store.flushOutbox();
  await bootStarted;
  store.switchServer();
  await flush;
  expect(store.authState).toBe("login_required");
  expect(store.latestSeq).toBe(0);
});

it("expires the mailbox instead of adopting a different identity on reconnect", async () => {
  const { store, http } = inbox();
  store.commentDrafts.set("work", { text: "Private", sending: false });
  await store.flushOutbox();
  expect(store.authState).toBe("login_required");
  expect(store.currentUser).toBe("Guest");
  expect(store.commentDrafts.size).toBe(0);
  expect(http).toHaveBeenCalledTimes(1);
  expect(getBootPayload().user).not.toBe("bob@example.org");
  store.dismissToast();
});

it("ignores a delayed boot after signing back in as the same user", async () => {
  const { store, bootStarted } = inbox();
  const flush = store.flushOutbox();
  await bootStarted;
  store.handleSessionExpired();
  store.currentUser = "alice@example.org";
  store.authState = "authenticated";
  await flush;
  expect(store.currentUser).toBe("alice@example.org");
  expect(store.authState).toBe("authenticated");
  expect(getBootPayload().user).not.toBe("bob@example.org");
  store.dismissToast();
});

it("does not apply an old sync or clear the new session's busy flag", async () => {
  const { store, sync } = inbox();
  sync.mockResolvedValueOnce({ ...offline, pending: 4, conflicts: 1 });
  const flush = store.flushOutbox();
  store.handleSessionExpired();
  expect(store.syncingOutbox).toBe(false);
  store.currentUser = "alice@example.org";
  store.authState = "authenticated";
  store.syncingOutbox = true;
  await flush;
  expect(store.pendingSyncCount).toBe(0);
  expect(store.conflictSyncCount).toBe(0);
  expect(store.syncingOutbox).toBe(true);
  store.dismissToast();
});
