import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "navigate" | "replace" | "switch";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async () => {
      const data = { thread: store.conversations[0], context_lens: { linked_entities: [] }, drafts: [] };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    store.closeComposer();
    const load = store.selectThread("work", undefined, false);
    const open = store.openReplyComposer();
    if (action === "navigate") store.selectedThreadId = null;
    else if (action === "replace") store.openNewComposer();
    else store.currentUser += "-next";
    await Promise.all([load, open]);
  },
  observe: ({ store }) => ({ replying: store.showComposer && !!store.composeSession?.threadId }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "reply-switch",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("navigate"), choice("replace"), choice("switch")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  check({ snapshots }) { expect(snapshots.inbox.replying, "drop-obsolete-reply").toEqual(false); },
});
