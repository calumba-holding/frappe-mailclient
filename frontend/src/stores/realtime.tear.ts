import { assert, choice, expect, host, test } from "@anomaly/tear/mbt";
import { MailRealtimeClient } from "@/client/realtime";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "selected-delta" | "other-delta" | "clear-selection";

function open() {
  const store = openInbox(["work"]);
  store.selectedThreadId = "work";
  const client = new MailRealtimeClient(store);
  const platform = getPlatform();
  const httpFetch = platform.httpFetch;
  const rows = store.conversations.map((row) => ({ ...row, seen: false }));
  store.conversations = [...rows];
  let writes = 0;
  platform.httpFetch = async (request) => {
    if (request.method !== "GET") writes++;
    const operation = request.url.split("?")[0]?.split(".").at(-1);
    const data = operation === "list_conversations"
      ? { conversations: rows, latest_seq: 1, total: rows.length }
      : operation === "get_conversation"
        ? { thread: rows[0], context_lens: { linked_entities: [] } }
        : operation === "list_accounts" ? store.accounts : [];
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
  };
  return {
    store, client,
    snapshot: () => ({ writes, latest: store.latestSeq, selected: store.selectedThreadId }),
    close() {
      platform.httpFetch = httpFetch;
      client.disconnect();
      store.$dispose();
      window.close();
    },
  };
}

const inbox = host({
  open,
  async act({ store, client }, action: Action) {
    if (action === "clear-selection") {
      store.selectedThreadId = null;
      return;
    }
    await client.handleDeltaEvent({
      seq_id: action === "selected-delta" ? 1 : 2,
      event_type: "comment_added",
      thread_id: action === "selected-delta" ? "work" : "other",
    });
  },
  observe: (app) => app.snapshot(),
  close: (app) => app.close(),
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "realtime-refresh",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("clear-selection"), choice("selected-delta"), choice("other-delta")],
  act(w, action) { w.hosts.inbox.send(action); },
  reply(w, sent) {
    const { latest, selected } = w.snapshots.inbox;
    if (sent.action === "clear-selection") expect(selected, "selection-stays-clear").toEqual(null);
    if (sent.action === "other-delta") assert(latest >= 2, "delta-cursor-retained", `latest: ${latest}`);
  },
  check({ snapshots }) {
    expect(snapshots.inbox.writes, "refresh-is-read-only").toEqual(0);
  },
});
