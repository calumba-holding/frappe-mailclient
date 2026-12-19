import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "star" | "mark_unread";

const inbox = host({
  open() {
    const store = openInbox(["work", "personal"]);
    store.selectAllVisible();
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      if (!request.url.endsWith(".toggle_flag")) throw new Error(request.url);
      const { thread_id } = JSON.parse(request.body ?? "{}") as { thread_id: string };
      const message = thread_id === "work"
        ? { ok: true, data: { status: "applied", thread_id } }
        : { ok: false, error: { code: "NOT_FOUND", message: "Conversation unavailable" } };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    await store.runBulkFlag(action);
  },
  observe: ({ store }) => ({
    tone: store.toast?.tone,
    starred: store.conversations.map((row) => row.starred),
    unread: store.conversations.map((row) => !row.seen),
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "bulk-flags",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("star"), choice("mark_unread")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    const { starred, unread, tone } = w.snapshots.inbox;
    expect(sent.action === "star" ? starred : unread, "only-accepted-flags-stick").toEqual([true, false]);
    expect(tone, "partial-flag-update-warns").toEqual("amber");
  },
});
