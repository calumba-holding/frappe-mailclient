import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "forward" | "refresh" | "close";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    Object.assign(globalThis, { DOMParser: window.DOMParser, Node: window.Node, Element: window.Element });
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    let version = 0;
    platform.httpFetch = async (request) => {
      if (!request.url.includes(".get_conversation")) throw new Error(request.url);
      const name = "invoice-" + ++version;
      const data = {
        thread: store.conversations[0], context_lens: { linked_entities: [] },
        messages: [{ subject: name, sender: "alice@example.org", communication_date: "2026-04-02",
          recipients: "work@example.org", body_html: "<p>" + name + "</p>", attachments: [{ name }] }],
      };
      await Promise.resolve();
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    if (action === "close") return store.closeComposer();
    const load = store.selectThread("work", undefined, false);
    if (action === "forward") await store.openForwardComposer();
    await load;
  },
  observe: ({ store }) => ({
    open: store.showComposer,
    attachment: store.composeSession?.prefill?.attachments?.[0]?.name,
    latest: store.detailCache.work?.messages.at(-1)?.subject,
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "forward-loading",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: (w) => w.snapshots.inbox.open ? [choice("close")] : [choice("forward"), choice("refresh")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action !== "forward") return;
    const { open, attachment, latest } = w.snapshots.inbox;
    expect(open, "forward-opened").toEqual(true);
    expect(attachment, "forward-latest-attachment").toEqual(latest);
  },
});
