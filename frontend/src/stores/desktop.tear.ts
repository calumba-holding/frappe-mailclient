import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "retry" | "discard" | "expire" | "previous-profile";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    Object.assign(platform, {
      kind: "desktop",
      offlineStore: {
        retryConflicts: async () => 1,
        discardConflicts: async () => 1,
      },
    });
    const store = openInbox(["work"]);
    store.serverUrl = "https://mail.example.org";
    store.currentUser = "alice@example.org";
    store.authState = "authenticated";
    store.conflictSyncCount = 1;
    return { store, previous };
  },
  async act({ store }, action: Action) {
    if (action === "previous-profile") {
      store.applySyncStatus({
        authenticated: true, server_url: store.serverUrl, user: "bob@example.org",
        is_offline: true, syncing: true, pending_outbox_count: 7, conflict_outbox_count: 3, latest_seq: 42,
      });
    } else if (action === "expire") store.handleSessionExpired();
    else if (store.isAuthenticated && store.conflictSyncCount) {
      if (action === "retry") await store.retrySyncConflicts();
      else await store.discardSyncConflicts();
    }
  },
  observe: ({ store }) => ({
    latest: store.latestSeq, expired: !store.isAuthenticated, notice: store.toast?.message ?? "",
  }),
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "desktop-conflicts",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("retry"), choice("discard"), choice("expire"), choice("previous-profile")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots: { inbox: snapshot } }) {
    expect(snapshot.latest, "profile-local-cursor").toEqual(0);
    if (snapshot.expired) expect(snapshot.notice.startsWith("Session expired"), "expiry-notice-survives").toEqual(true);
  },
});
