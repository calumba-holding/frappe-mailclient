import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getBootPayload, setRuntimeBootPayload } from "@/client/api";
import { getPlatform } from "@/platform";
import type { OfflineSnapshotData } from "@/platform/types";
import { openInbox } from "./tearInbox";

type Action = "read-error" | "flush-error" | "other-cache" | "expire";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    // The first refresh picks a cache condition. Later refreshes lose the connection after boot.
    const mode: { start?: Action } = {};
    const user = "alice@example.org";
    Object.assign(platform, {
      kind: "desktop",
      getSavedServerUrl: async () => "https://mail.example.org",
      triggerSyncOutbox: async () => ({ synced: 0, pending: 0, conflicts: 0, is_offline: true }),
      offlineStore: {
        loadSnapshot: async () => {
          if (mode.start === "read-error") return null;
          const cachedUser = mode.start === "other-cache" ? "bob@example.org" : user;
          return {
            server_url: "https://mail.example.org", updated_at: 0,
            user: cachedUser,
            boot: { ...getBootPayload(), user: cachedUser },
            accounts: [], conversations: [], details: {}, proposals: [], todos: [], imap_configs: {},
            latest_seq: 42, pending_outbox_count: 1, conflict_outbox_count: 0,
          } satisfies OfflineSnapshotData;
        },
        saveSnapshot: async () => {},
      },
    });
    platform.httpFetch = async (request) => {
      if (!request.url.endsWith(".get_boot_context")) throw new Error("Offline");
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data: { user } } }) };
    };
    const store = openInbox([]);
    return { store, previous, mode };
  },
  async act({ store, mode }, action: Action) {
    if (action === "expire") store.handleSessionExpired();
    else if (!mode.start && store.authState === "checking") {
      mode.start = action;
      await store.initializeDesktopSession();
    } else if (store.isAuthenticated) {
      await store.bootstrap();
    }
  },
  observe: ({ store, mode }) => ({
    state: store.authState, user: store.currentUser, offline: store.isOffline, loading: store.loading,
    latest: store.latestSeq, otherCache: mode.start === "other-cache",
  }),
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    setRuntimeBootPayload(null);
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "desktop-native-startup",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("read-error"), choice("flush-error"), choice("other-cache"), choice("expire")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots: { inbox: snapshot } }) {
    expect(snapshot.loading, "refresh-settled").toEqual(false);
    if (snapshot.otherCache) expect(snapshot.latest, "no-foreign-cache").toEqual(0);
    if (snapshot.state === "login_required") expect(snapshot.offline, "no-offline-after-expiry").toEqual(false);
    else if (snapshot.state === "authenticated") expect(snapshot.user, "live-user").toEqual("alice@example.org");
  },
});
