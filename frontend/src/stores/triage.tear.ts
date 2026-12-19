import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "archive" | "undo" | "star";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    let undoRequests = 0;
    platform.httpFetch = async (request) => {
      const operation = request.url.split(".").at(-1);
      if (operation !== "triage" && operation !== "undo_triage" && operation !== "toggle_flag") {
        throw new Error(request.url);
      }
      if (operation === "undo_triage") undoRequests++;
      const message = operation === "toggle_flag"
        ? { ok: true, data: { status: "applied", thread_id: "work", starred: true } }
        : { ok: false, error: { code: "VALIDATION_ERROR", message: "Triage refused" } };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message }) };
    };
    return { store, httpFetch, undoRequests: () => undoRequests };
  },
  async act({ store }, action: Action) {
    if (action === "archive") await store.runTriage("work", "archive");
    else if (action === "undo") await store.undoLastTriage();
    else await store.toggleFlag("work", "star");
  },
  observe: ({ store, undoRequests }) => {
    const row = store.conversations[0];
    return { undoRequests: undoRequests(), folder: row?.folder_state, revision: row?.thread_rev, starred: row?.starred };
  },
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "triage-refused",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("archive"), choice("undo"), choice("star")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action === "star") expect(w.snapshots.inbox.starred, "star-survives-triage").toEqual(true);
  },
  check({ snapshots }) {
    const { inbox: row } = snapshots;
    expect(row.undoRequests, "no-undo-of-refused-triage").toEqual(0);
    expect([row.folder, row.revision], "refused-archive-stays-undone").toEqual(["inbox", 1]);
  },
});
