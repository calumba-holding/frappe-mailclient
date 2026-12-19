import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "bulk" | "trash" | "undo" | "partial";

const inbox = host({
  open() {
    const store = openInbox(["first", "second", "third"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      const url = new URL(request.url, "http://localhost");
      const { thread_id, action } = JSON.parse(request.body ?? "{}") as { thread_id?: string; action?: string };
      if (thread_id === "first") await Promise.resolve();
      if (thread_id === "first" && action === "trash") throw new Error("Cannot trash first");
      const data = url.pathname.endsWith(".get_conversation")
        ? { thread: store.conversations.find((row) => row.thread_id === url.searchParams.get("thread_id")) }
        : { status: url.pathname.endsWith(".undo_triage") ? "undone" : "applied", thread_id };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    const canUndo = store.conversations[1]?.folder_state !== "inbox";
    if ((action === "bulk" || action === "partial") && store.visibleConversations.length === 3) {
      store.toggleThreadMultiSelect("first");
      store.toggleThreadMultiSelect("second");
      await store.runBulkTriage(action === "bulk" ? "archive" : "trash");
    } else if (action === "trash" && store.visibleConversations.some((row) => row.thread_id === "third")) {
      await store.runTriage("third", "trash");
    } else if (action === "undo") {
      await store.undoLastTriage();
      return canUndo;
    }
    return false;
  },
  observe: ({ store }) => ({
    moved: store.conversations[1]?.folder_state !== "inbox",
    trashed: store.conversations[2]?.folder_state === "trashed",
    undo: store.toast?.undoable?.map((item) => item.threadId),
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export const order = test<Action, undefined, { inbox: typeof inbox }>({
  id: "undo-order",
  hosts: { inbox },
  concurrency: 2,
  maxSteps: 10,
  choices: (w) => w.snapshots.inbox.trashed ? [choice("undo")] : [choice("bulk"), choice("trash"), choice("undo"), choice("partial")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    if (snapshots.inbox.trashed) expect(snapshots.inbox.undo, "undo-last-command").toEqual(["third"]);
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  ...order,
  id: "undo-pending",
  choices: (w) => w.snapshots.inbox.moved ? [choice("undo")] : [choice("bulk"), choice("undo"), choice("partial")],
  reply(w, sent, reply) {
    if (sent.action === "undo" && reply) expect(w.snapshots.inbox.moved, "undo-started-bulk").toEqual(false);
  },
});
