import { assert, choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "open" | "edit" | "inbox" | "archived" | "todos" | "proposals" | "range" | "next"
  | "sent" | "junk" | "back" | "all" | "cancel";

const inbox = host({
  open() {
    const store = openInbox(["work", "personal"]);
    store.updateSettings({ readerLayout: "modal", enableSplitInbox: true, customSplits: [{
      id: "vip", name: "VIP", enabled: true, senders: [], keywords: [],
      accounts: ["work"], unreadOnly: false, imapFolder: "",
    }] }, false);
    store.activeSplit = "custom:vip";
    store.setMobileViewport(true);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    platform.httpFetch = async (request) => {
      const id = new URL(request.url, "http://localhost").searchParams.get("thread_id");
      if (id === "personal") throw new Error("Offline");
      await Promise.resolve();
      const data = { thread: store.conversations.find((row) => row.thread_id === id) };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, httpFetch };
  },
  async act({ store }, action: Action) {
    if (action === "open") {
      const row = store.visibleConversations[0];
      if (row) await store.openThread(row.thread_id);
    } else if (action === "edit") {
      const account = store.settings.customSplits[0]?.accounts[0];
      store.updateCustomSplit("vip", { accounts: [account === "work" ? "personal" : "work"] });
    } else if (action === "range") store.extendSelectionBy(1);
    else if (action === "next") store.moveSelection(1);
    else if (action === "back") store.extendSelectionBy(-1);
    else if (action === "all") store.activeSplit = "all";
    else if (action === "cancel") store.mobileReaderOpen = false;
    else store.activeFolder = action;
  },
  observe: ({ store }) => ({
    selected: store.selectedThreadId,
    visible: store.activeFolder === "todos" || store.activeFolder === "proposals"
      ? [] : store.visibleConversations.map((row) => row.thread_id),
    checked: store.selectedThreadIds,
    anchor: store.selectionAnchorThreadId,
    mobile: store.mobileReaderOpen,
    detail: store.activeConversation?.thread.thread_id ?? null,
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "reader-navigation",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [
    choice("open"), choice("edit"), choice("inbox"), choice("archived"),
    choice("todos"), choice("proposals"), choice("range"), choice("next"),
    choice("sent"), choice("junk"), choice("back"), choice("all"), choice("cancel"),
  ],
  act: (w, action) => { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    const { selected, visible, checked, anchor, mobile, detail } = snapshots.inbox;
    assert(checked.every((id) => visible.includes(id)), "range-in-view", `${checked} outside [${visible}]`);
    assert(!anchor || visible.includes(anchor), "anchor-in-view", `${anchor} outside [${visible}]`);
    assert(!selected || visible.includes(selected), "reader-in-view", `${selected} outside [${visible}]`);
    if (mobile) expect(Boolean(detail), "mobile-reader-has-detail").toEqual(true);
  },
});
