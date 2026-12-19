import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getBootPayload, setRuntimeBootPayload } from "@/client/api";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

const server = "https://mail.example.org";
const user = "alice@example.org";

function inbox() {
  const desktop = createTauriPlatformBridge();
  if (!desktop.offlineStore) throw new Error("Missing offline store");
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  vi.spyOn(desktop, "getSavedServerUrl").mockResolvedValue(server);
  vi.spyOn(desktop, "getRecentServerUrls").mockResolvedValue([server]);
  vi.spyOn(desktop, "clearActiveProfile").mockResolvedValue(undefined);
  vi.spyOn(desktop, "setUnreadBadge").mockResolvedValue(undefined);
  const activate = vi.spyOn(desktop, "setActiveProfile").mockResolvedValue(undefined);
  vi.spyOn(desktop.offlineStore, "loadSnapshot").mockResolvedValue({
    server_url: server, user, boot: { ...getBootPayload(), user }, accounts: [], conversations: [],
    details: {}, proposals: [], todos: [], imap_configs: {}, latest_seq: 42, updated_at: 1,
    pending_outbox_count: 0, conflict_outbox_count: 0,
  });
  const http = vi.spyOn(desktop, "httpFetch").mockRejectedValue(new Error("Offline"));
  const store = useMailStore(createPinia());
  return { store, http, activate };
}

afterEach(() => {
  vi.restoreAllMocks();
  setRuntimeBootPayload(null);
});

it.each(["online", "offline"])("cancels a late %s boot when switching servers", async (connection) => {
  const { store, http, activate } = inbox();
  http.mockImplementationOnce(async () => {
    store.switchServer();
    if (connection === "offline") throw new Error("Offline");
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data: { user } } }) };
  });
  await store.initializeDesktopSession();
  expect(store.authState).toBe("login_required");
  expect(store.latestSeq).toBe(0);
  expect(getBootPayload().user).toBe("Guest");
  expect(activate).not.toHaveBeenCalled();
});

it("clears profile state and ignores a late refresh failure after expiry", async () => {
  const { store, http } = inbox();
  await store.initializeDesktopSession();
  expect(getBootPayload().user).toBe(user);
  expect(store.latestSeq).toBe(42);
  http.mockImplementationOnce(async () => {
    store.handleSessionExpired();
    throw new Error("Offline");
  });
  await store.bootstrap();
  expect(store.isOffline).toBe(false);
  expect(store.loading).toBe(false);
  expect(store.latestSeq).toBe(0);
  expect(store.currentUser).toBe("Guest");
  expect(getBootPayload().user).toBe("Guest");
  expect(store.toast?.message).toContain("Session expired");
  store.dismissToast();
});
