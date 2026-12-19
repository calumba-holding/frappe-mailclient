import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { nextTick } from "vue";
import { getPlatform } from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { openInbox } from "./tearInbox";

type Query = "invoice" | "receipt";
const matches = { invoice: "work", receipt: "personal" };

const inbox = host({
  open() {
    const store = openInbox(["work", "personal"]);
    const platform = getPlatform();
    const previous = platform.offlineStore;
    const sqlite = createTauriPlatformBridge().offlineStore;
    if (!sqlite) throw new Error("Missing offline store");
    sqlite.searchRows = async (_server, _user, query) => ({ thread_ids: [matches[query as Query]], rows: [] });
    Object.assign(platform, { offlineStore: sqlite });
    store.currentUser = "alice@example.org";
    store.serverUrl = "https://mail.example.org";
    return { store, previous };
  },
  async act({ store }, query: Query) {
    store.searchQuery = query;
    await nextTick();
    // What the user can act on before the full-text search returns.
    return store.visibleConversations.map((row) => row.thread_id);
  },
  observe: ({ store }) => ({
    query: store.searchQuery as Query,
    visible: store.visibleConversations.map((row) => row.thread_id),
  }),
  close({ store, previous }) {
    store.$dispose();
    Object.assign(getPlatform(), { offlineStore: previous });
    window.close();
  },
});

export default test<Query, undefined, { inbox: typeof inbox }>({
  id: "offline-search",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("invoice"), choice("receipt")],
  act: (w, query) => { w.hosts.inbox.send(query); },
  check({ snapshots }) {
    const { query, visible } = snapshots.inbox;
    if (query) expect(visible, "search-results-arrive").toEqual([matches[query]]);
  },
  reply({ snapshots }, _sent, rows) {
    for (const id of rows as string[]) {
      expect(id, "only-current-search-hits").toEqual(matches[snapshots.inbox.query]);
    }
  },
});
