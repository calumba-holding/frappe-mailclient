import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { openLive } from "./liveSocket";

type Action = "work" | "clear" | "reconnect" | "disable" | "enable" | "offline" | "resume";

const inbox = host({
  open: () => openLive(false),
  async act({ store, wire, resume }, action: Action) {
    if (action === "reconnect") {
      wire.disconnect();
      resume();
    } else if (action === "offline") {
      wire.disconnect();
    } else if (action === "resume") {
      if (!wire.connected) resume();
    } else if (action === "disable" || action === "enable") {
      store.accounts = store.accounts.map((account) => ({ ...account, enabled_in_mailclient: action === "enable" }));
    } else store.selectedThreadId = action === "clear" ? null : "work";
    await new Promise<void>((resolve) => setImmediate(resolve));
  },
  observe: ({ address, rooms, store, wire }) => ({
    address, online: wire.connected, account: rooms.has("mailclient_account:work"), enabled: !!store.enabledAccounts.length,
    thread: rooms.has("mailclient_thread:work"), selected: !!store.selectedThreadId && !!store.enabledAccounts.length,
  }),
  close: (app) => app.close(),
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "live-rooms",
  hosts: { inbox },
  concurrency: 2,
  maxSteps: 10,
  choices: () => [choice("work"), choice("clear"), choice("reconnect"), choice("disable"), choice("enable"), choice("offline"), choice("resume")],
  act(w, action) { w.hosts.inbox.send(action); },
  reply({ snapshots }) {
    const { address, online, account, enabled, thread, selected } = snapshots.inbox;
    expect(address.endsWith("/mail.example.org"), "boot-selects-site").toEqual(true);
    expect(account, "enabled-room").toEqual(online && enabled);
    expect(thread, "selected-room").toEqual(online && selected);
  },
});
