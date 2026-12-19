import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "note" | "link" | "proposal" | "switch";

const inbox = host({
  open() {
    const store = openInbox(["work", "other"]);
    const rows = store.conversations.map((row) => ({ ...row, seen: false }));
    store.conversations = [...rows];
    store.selectedThreadId = "work";
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    let flags = 0;
    platform.httpFetch = async (request) => {
      const url = new URL(request.url, "http://localhost");
      const op = url.pathname.split(".").at(-1);
      if (op === "toggle_flag") flags++;
      const data = op === "get_conversation"
        ? { thread: rows.find((row) => row.thread_id === url.searchParams.get("thread_id")), context_lens: { linked_entities: [] } }
        : op === "list_conversations" ? { conversations: rows, latest_seq: 1 }
        : op === "decide_proposal" ? { proposal: { thread_id: "work" } }
        : op === "list_accounts" ? store.accounts : [];
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch, flags: () => flags };
  },
  async act({ store }, action: Action) {
    const id = store.selectedThreadId ?? "work";
    if (action === "switch") await store.selectThread("other", undefined, false);
    else if (action === "note") await store.addComment(id, "Review");
    else if (action === "link") await store.linkDocType(id, "Note", "N");
    else await store.decideProposal("P", "accept");
  },
  observe: ({ store, flags }) => ({ selected: store.selectedThreadId, flags: flags() }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "note-refresh",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("note"), choice("link"), choice("proposal"), choice("switch")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action === "switch") expect(w.snapshots.inbox.selected, "keep-new-selection").toEqual("other");
  },
  check({ snapshots }) {
    expect(snapshots.inbox.flags, "collaboration-does-not-mark-read").toEqual(0);
  },
});
