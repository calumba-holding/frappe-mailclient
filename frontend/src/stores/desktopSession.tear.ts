import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getBootPayload, setRuntimeBootPayload } from "@/client/api";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "restore" | "switch" | "expire";

const inbox = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    Object.assign(platform, {
      kind: "desktop",
      getSavedServerUrl: async () => "https://mail.example.org",
      httpFetch: async () => { throw new Error("Offline"); },
      offlineStore: {
        loadSnapshot: async () => ({
          boot: { ...getBootPayload(), user: "alice@example.org" },
          accounts: [], conversations: [], details: {}, proposals: [], todos: [], imap_configs: {},
          latest_seq: 42, pending_outbox_count: 0, conflict_outbox_count: 0,
        }),
      },
    });
    const store = openInbox([]);
    return { store, previous };
  },
  async act({ store }, action: Action) {
    if (action === "switch") store.switchServer();
    else if (action === "expire") store.handleSessionExpired();
    else if (store.authState === "checking") await store.initializeDesktopSession();
  },
  observe: ({ store }) => ({
    state: store.authState, latest: store.latestSeq, user: store.currentUser, boot: getBootPayload().user,
  }),
  close({ store, previous }) {
    Object.assign(getPlatform(), previous);
    setRuntimeBootPayload(null);
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  id: "desktop-session",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("restore"), choice("switch"), choice("expire")],
  act(w, action) { w.hosts.inbox.send(action); },
  reply(w, sent) {
    if (sent.action !== "restore") expect(w.snapshots.inbox.state, "restore-cancelled").toEqual("login_required");
  },
  check({ snapshots: { inbox: snapshot } }) {
    if (snapshot.state === "login_required") {
      expect([snapshot.latest, snapshot.user, snapshot.boot], "no-stale-profile").toEqual([0, "Guest", "Guest"]);
    }
  },
});
