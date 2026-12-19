import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ImapSyncConfig } from "@/client/types";
import * as platform from "@/platform";
import { useMailStore } from "./mail";

const config: ImapSyncConfig = {
  mode: "full_with_splits", inbox_folder: "INBOX", archive_folder: "Archive", trash_folder: "Trash",
  snoozed_folder: "Snoozed", split_folders: { updates: "", forums: "", promotions: "" },
  delimiter: "/", last_synced_folders: [],
};

function ok(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

function deferred() {
  let resolve!: (value: ReturnType<typeof ok>) => void;
  const promise = new Promise<ReturnType<typeof ok>>((done) => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("debounces split preferences and waits for their POST before writing the IMAP mode", async () => {
  vi.useFakeTimers();
  const store = useMailStore(createPinia());
  store.currentUser = "work@example.org";
  const first = deferred();
  const http = vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockReturnValueOnce(first.promise)
    .mockResolvedValueOnce(ok(config));
  store.updateSettings({ showContextLens: false });
  await vi.advanceTimersByTimeAsync(100);
  store.updateSettings({ customSplits: [{
    id: "vip", name: "VIP", enabled: true, senders: ["@vip.example"], keywords: [],
    accounts: [], unreadOnly: false, imapFolder: "VIP",
  }] });
  expect(store.settings.customSplits[0]?.imapFolder).toBe("VIP");
  await vi.advanceTimersByTimeAsync(179);
  expect(http).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  const saving = store.saveImapSyncConfig("work", config);
  await vi.advanceTimersByTimeAsync(0);
  expect(http).toHaveBeenCalledTimes(1);
  expect(http.mock.calls[0]?.[0].url).toMatch(/\.save_user_settings$/);
  first.resolve(ok({}));
  expect(await saving).toEqual(config);
  expect(http.mock.calls[1]?.[0].url).toMatch(/\.save_imap_sync_config$/);
  store.dismissToast();
});

it("continues after an IMAP refusal and retains the next successful save", async () => {
  const store = useMailStore(createPinia());
  vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockRejectedValueOnce(new Error("Refused"))
    .mockResolvedValueOnce(ok(config));
  const discovery = store.discoverImapFolders("work");
  const save = store.saveImapSyncConfig("work", config);
  expect(await discovery).toBeNull();
  expect(await save).toEqual(config);
  expect(store.imapSyncConfigs.work).toEqual(config);
  store.dismissToast();
});

it("drops a timer, a queued write and an in-flight reply when a profile resets", async () => {
  vi.useFakeTimers();
  const desktop = { ...platform.getPlatform(), kind: "desktop" as const };
  vi.spyOn(platform, "getPlatform").mockReturnValue(desktop);
  const store = useMailStore(createPinia());
  store.currentUser = "work@example.org";
  const first = deferred();
  const http = vi.spyOn(desktop, "httpFetch").mockReturnValue(first.promise);
  store.updateSettings({ showKeyboardHints: false });
  const a = store.saveImapSyncConfig("work", config);
  const b = store.saveImapSyncConfig("work", config);
  await vi.advanceTimersByTimeAsync(0);
  store.handleSessionExpired();
  store.currentUser = "work@example.org";
  first.resolve(ok(config));
  expect(await Promise.all([a, b])).toEqual([null, null]);
  await vi.advanceTimersByTimeAsync(180);
  expect(http).toHaveBeenCalledTimes(1);
  expect(store.imapSyncConfigs).toEqual({});
  store.dismissToast();
});

it("keeps a confirmed IMAP save when an older bootstrap resolves late", async () => {
  const store = useMailStore(createPinia());
  const old = deferred();
  vi.spyOn(platform.getPlatform(), "httpFetch").mockImplementation(async (request) => {
    if (request.url.includes(".list_imap_sync_configs")) return old.promise;
    if (request.url.includes(".list_conversations")) return ok({ conversations: [], latest_seq: 0 });
    return ok(request.method === "POST" ? config : []);
  });
  const bootstrap = store.bootstrap();
  await store.saveImapSyncConfig("work", config);
  old.resolve(ok({ work: { ...config, mode: "flags_and_triage" } }));
  await bootstrap;
  expect(store.imapSyncConfigs.work).toEqual(config);
  store.dismissToast();
});
