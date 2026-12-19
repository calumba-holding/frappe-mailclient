import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "reply" | "refresh" | "close";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    let revision = 0;
    platform.httpFetch = async (request) => {
      if (!request.url.includes(".get_conversation")) throw new Error(request.url);
      const data = {
        thread: store.conversations[0],
        context_lens: { linked_entities: [] },
        drafts: [{ name: "D", draft_state: "editing", draft_revision: ++revision }],
      };
      // The refresh started while opening the composer can carry a newer edit.
      if (revision % 2 === 0) await Promise.resolve();
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    if (action === "reply") await store.openReplyComposer("work", "webmcp");
    else if (action === "refresh") await store.selectThread("work", undefined, false);
    else store.closeComposer();
  },
  observe: ({ store }) => ({
    open: store.showComposer,
    editing: store.activeDraft?.draft_revision,
    latest: store.detailCache.work?.drafts[0]?.draft_revision,
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "reply-open",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: (w) => w.snapshots.inbox.open ? [choice("close")] : [choice("reply"), choice("refresh")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action !== "reply") return;
    const { open, editing, latest } = w.snapshots.inbox;
    expect(open, "reply-opened").toEqual(true);
    expect(editing, "open-latest-draft").toEqual(latest);
  },
});
