import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "star" | "pin" | "unpin";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      if (!request.url.endsWith(".toggle_flag")) throw new Error(request.url);
      const { action } = JSON.parse(request.body ?? "{}") as { action: Action };
      const message = action === "star"
        ? { ok: false, error: { code: "VALIDATION_ERROR", message: "Star refused" } }
        : { ok: true, data: { status: "applied", thread_id: "work", pinned: action === "pin" } };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    await store.toggleFlag("work", action);
  },
  observe: ({ store }) => ({ pinned: store.conversations[0]?.pinned }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "inbox-flags",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: (w) => [choice("star"), choice(w.snapshots.inbox.pinned ? "unpin" : "pin")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    // Every pin request in one round has the same target, regardless of completion order.
    if (sent.action !== "star") {
      expect(w.snapshots.inbox.pinned, "confirmed-pin-survives").toEqual(sent.action === "pin");
    }
  },
});
