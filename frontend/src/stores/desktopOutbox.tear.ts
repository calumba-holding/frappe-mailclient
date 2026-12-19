import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "reload" | "discard" | "conflict" | "flush";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    Object.assign(platform, { kind: "desktop" });
    const store = openInbox([]);
    store.serverUrl = "https://mail.example.org";
    store.currentUser = "alice@example.org";
    store.authState = "authenticated";
    let conflicts = 0;
    function notify(count: number) {
      conflicts = count;
      store.applySyncStatus({
        authenticated: true, server_url: store.serverUrl, user: store.currentUser,
        is_offline: true, syncing: false, pending_outbox_count: 1, conflict_outbox_count: conflicts, latest_seq: 5,
      });
    }
    Object.assign(platform, {
      async triggerSyncOutbox() {
        const result = { synced: 0, pending: 1, conflicts, is_offline: true };
        notify(conflicts);
        await Promise.resolve();
        return result;
      },
      offlineStore: {
        async loadSnapshot() {
          const conflict_outbox_count = conflicts;
          await Promise.resolve();
          return {
            accounts: [], conversations: [], details: {}, proposals: [], todos: [], imap_configs: {},
            latest_seq: 5, pending_outbox_count: 1, conflict_outbox_count,
          };
        },
        async discardConflicts() {
          const count = conflicts;
          notify(0);
          return count;
        },
      },
    });
    notify(1);
    return { store, previous, notify, count: () => conflicts };
  },
  async act({ store, notify, count }, action: Action) {
    if (action === "reload") await store.reloadFromSqlite();
    else if (action === "flush") await store.flushOutbox();
    else if (action === "conflict") notify(count() + 1);
    else if (store.conflictSyncCount) await store.discardSyncConflicts();
  },
  observe: ({ store, count }) => ({ stored: count(), visible: store.conflictSyncCount }),
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "desktop-outbox",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("reload"), choice("discard"), choice("conflict"), choice("flush")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots: { inbox: snapshot } }) {
    expect(snapshot.visible, "latest-conflict-count").toEqual(snapshot.stored);
  },
});
