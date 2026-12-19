import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Thread = "slow" | "fast";

const inbox = host({
  open() {
    const store = openInbox(["slow", "fast"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      const { pathname, searchParams } = new URL(request.url, "http://localhost");
      const thread = searchParams.get("thread_id");
      const docname = searchParams.get("docname");
      if (thread === "slow") await Promise.resolve();
      const data = pathname.endsWith(".get_conversation")
        ? {
            thread: store.conversations.find((row) => row.thread_id === thread),
            context_lens: { linked_entities: [{ doctype: "Note", name: thread }] },
          }
        : [{ doctype: "Note", docname, verb: "open" }];
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, thread: Thread) {
    await store.selectThread(thread, undefined, false);
  },
  observe: ({ store }) => ({
    selected: store.selectedThreadId,
    targets: store.activeVerbs.map((verb) => verb.docname),
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.$dispose();
    window.close();
  },
});

export default test<Thread, undefined, { inbox: typeof inbox }>({
  id: "context-actions",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("slow"), choice("fast")],
  act: (w, thread) => { w.hosts.inbox.send(thread); },
  check({ snapshots }) {
    const { selected, targets } = snapshots.inbox;
    if (selected) expect(targets, "verbs-match-selection").toEqual([selected]);
  },
});
