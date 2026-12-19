import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "refresh" | "clear-selection";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    const store = openInbox(["work"]);
    store.serverUrl = "https://mail.example.org";
    store.currentUser = "alice@example.org";
    store.authState = "authenticated";
    store.selectedThreadId = "work";
    const rows = [...store.conversations];
    let version = 0;
    Object.assign(platform, {
      kind: "desktop",
      offlineStore: {
        async loadSnapshot() {
          const latest_seq = ++version;
          if (latest_seq % 2) await Promise.resolve();
          return {
            accounts: store.accounts, conversations: rows.map(row => ({ ...row, thread_rev: latest_seq })),
            details: {}, proposals: [], todos: [], imap_configs: {}, latest_seq,
            pending_outbox_count: 0, conflict_outbox_count: 0,
          };
        },
        getDetail: async () => null,
      },
    });
    return { store, previous };
  },
  async act({ store }, action: Action) {
    if (action === "refresh") await store.reloadFromSqlite();
    else store.selectedThreadId = null;
  },
  observe: ({ store }) => ({
    latest: store.latestSeq, version: store.conversations[0]?.thread_rev, selected: store.selectedThreadId,
  }),
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "desktop-snapshots",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("refresh"), choice("clear-selection")],
  act(w, action) { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action === "clear-selection") expect(w.snapshots.inbox.selected, "keep-cleared-selection").toEqual(null);
  },
  check({ snapshots: { inbox: snapshot } }) {
    if (snapshot.latest) expect(snapshot.version, "latest-snapshot-visible").toEqual(snapshot.latest);
  },
});
