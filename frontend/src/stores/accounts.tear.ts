import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Account = "slow" | "fast" | "denied" | "partial";

const inbox = host({
  open() {
    const store = openInbox(["slow", "fast", "denied", "partial"]);
    store.conversations = [];
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    const accounts = store.accounts.map((account) => ({ ...account }));
    platform.httpFetch = async (request) => {
      const op = request.url.split("?")[0]?.split(".").at(-1);
      let data: unknown = [];
      if (op === "set_account_enabled") {
        const { email_account, enabled } = JSON.parse(request.body ?? "{}") as { email_account: Account; enabled: boolean };
        const target = accounts.find((account) => account.name === email_account);
        if (!target || email_account === "denied") throw new Error("Update refused");
        target.enabled_in_mailclient = enabled;
        data = accounts.map((account) => ({ ...account }));
        if (email_account === "slow") await Promise.resolve();
      } else if (op === "list_conversations") {
        if (accounts.some((a) => a.name === "partial" && !a.enabled_in_mailclient)) throw new Error("Refresh failed");
        data = { conversations: [], latest_seq: 1 };
      }
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, accounts, httpFetch };
  },
  async act({ store }, name: Account) {
    await store.toggleAccountEnabled(name);
  },
  observe: ({ store, accounts }) => ({
    actual: accounts.map((account) => store.isAccountEnabled(account.name)),
    saved: accounts.map((account) => account.enabled_in_mailclient),
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<Account, undefined, { inbox: typeof inbox }>({
  id: "account-toggles",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("slow"), choice("fast"), choice("denied"), choice("partial")],
  act: (w, name) => { w.hosts.inbox.send(name); },
  check({ snapshots }) {
    const { actual, saved } = snapshots.inbox;
    expect(actual[2], "refused-toggle-reverted").toEqual(true);
    expect(actual[3], "saved-toggle-survives-refresh-failure").toEqual(saved[3]);
    expect(actual, "saved-toggles-retained").toEqual(saved);
  },
});
