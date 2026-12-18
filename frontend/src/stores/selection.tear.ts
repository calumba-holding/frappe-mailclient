import { assert, choice, expect, host, test } from "@anomaly/tear/mbt";
import { openInbox } from "./tearInbox";

type Action = "select-all" | "clear" | "work" | "personal";
type Snapshot = { visible: string[]; selected: string[] };

const inbox = host<ReturnType<typeof openInbox>, Action, void, Snapshot>({
  open: () => openInbox(["work", "personal"]),
  act(store, action) {
    if (action === "select-all") store.selectAllVisible();
    else if (action === "clear") store.clearMultiSelection();
    else store.selectedAccount = action; // Same filter as NavRail, with no folder change.
  },
  observe: (store) => ({
    visible: store.visibleConversations.map((row) => row.thread_id),
    selected: [...store.selectedThreadIds],
  }),
  close(store) {
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "inbox-selection",
  maxSteps: 10,
  hosts: { inbox },
  choices: () => [choice("select-all"), choice("clear"), choice("work"), choice("personal")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action !== "select-all") return;
    const { visible, selected } = w.snapshots.inbox;
    expect(selected, "all-visible-selected").toEqual(visible);
  },
  check(w) {
    const { visible, selected } = w.snapshots.inbox;
    for (const id of selected) {
      assert(visible.includes(id), "bulk-target-visible", `${id} still selected in [${visible}]`);
    }
  },
});
