import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "archive" | "undo" | "personal" | "all";

const inbox = host({
  open() {
    const store = openInbox(["work", "personal"]);
    store.conversations = store.conversations.map((row) => ({ ...row, seen: false, starred: true }));
    store.activeFolder = "starred";
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      const op = request.url.split("?")[0]?.split(".").at(-1);
      const { thread_id } = JSON.parse(request.body ?? "{}") as { thread_id?: string };
      const data = op === "get_conversation"
        ? { thread: store.conversations[0], context_lens: { linked_entities: [] } }
        : { status: op === "undo_triage" ? "undone" : "applied", thread_id };
      const message = op === "undo_triage" && thread_id === "personal"
        ? { ok: false, error: { code: "UNDO_CONFLICT", message: "Newer mail" } }
        : { ok: true, data };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    if (action === "undo") await store.undoLastTriage();
    else if (action === "personal" || action === "all") store.selectedAccount = action === "personal" ? action : null;
    else {
      store.selectAllVisible();
      await store.runBulkTriage("archive");
    }
  },
  observe: ({ store }) => ({
    folders: store.conversations.map((row) => row.folder_state),
    seen: store.conversations.some((row) => row.seen),
    tone: store.toast?.tone,
    selected: store.selectedThreadId,
    account: store.selectedAccount,
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export const bulk = test<Action, undefined, { inbox: typeof inbox }>({
  id: "bulk-undo",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: (w) => w.snapshots.inbox.folders[0] === "inbox" ? [choice("archive")] : [choice("undo")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    if (snapshots.inbox.folders[0] === "inbox" && snapshots.inbox.folders[1] === "archived") {
      expect(snapshots.inbox.tone, "partial-undo-warns").toEqual("amber");
    }
    expect(snapshots.inbox.seen, "undo-preserves-unread").toEqual(false);
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  ...bulk,
  id: "undo-filter",
  choices: (w) => w.snapshots.inbox.folders[0] === "inbox"
    ? [choice("archive"), choice("all")]
    : [choice("undo"), choice("personal")],
  check({ snapshots }) {
    const { selected, account } = snapshots.inbox;
    if (account && selected) expect(selected, "reader-matches-account").toEqual(account);
  },
});
