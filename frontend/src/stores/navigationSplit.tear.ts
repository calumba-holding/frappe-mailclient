import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { openInbox } from "./tearInbox";

type Action = "work" | "personal" | "both" | "other-folder" | "filter";

const inbox = host({
  open() {
    const store = openInbox(["work", "personal"]);
    store.conversations = store.conversations.map((row) => ({
      ...row, imap_folder: row.email_account === "work" ? "VIP" : "INBOX",
    }));
    store.updateSettings({ enableSplitInbox: true, customSplits: [{
      id: "vip", name: "VIP", enabled: true, senders: [], keywords: [],
      accounts: [], unreadOnly: false, imapFolder: "VIP",
    }] }, false);
    store.activeSplit = "custom:vip";
    return store;
  },
  act(store, action: Action) {
    if (action === "filter") store.selectedAccount = store.selectedAccount ? null : "personal";
    else if (action === "other-folder") store.updateCustomSplit("vip", {
      imapFolder: store.settings.customSplits[0]?.imapFolder === "VIP" ? "Billing" : "VIP",
    });
    else store.updateCustomSplit("vip", { accounts: action === "both" ? [] : [action] });
  },
  observe(store) {
    const [rule] = store.settings.customSplits;
    if (!rule) throw new Error("Missing VIP split");
    return {
      folder: rule.imapFolder,
      accounts: rule.accounts,
      filter: store.selectedAccount,
      visible: store.visibleConversations.map((row) => row.thread_id),
      count: store.countForCustomSplit(rule),
    };
  },
  close(store) {
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "folder-only-split",
  maxSteps: 10,
  hosts: { inbox },
  choices: () => [choice("work"), choice("personal"), choice("both"), choice("other-folder"), choice("filter")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    const { visible, accounts, filter, folder, count } = snapshots.inbox;
    const matches = folder === "VIP" && !filter && !accounts.includes("personal") ? ["work"] : [];
    expect(visible, "account-limit-preserves-folder").toEqual(matches);
    expect(count, "folder-count").toEqual(matches.length);
  },
});
