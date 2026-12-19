import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "refresh" | "bootstrap" | "reject" | "accept" | "link";

const inbox = host({
  async open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    const proposal = { name: "P", thread_id: "work", status: "proposed" };
    let pending = true;
    const links: (typeof proposal)[] = [];
    const network = { failReload: false };
    platform.httpFetch = async (request) => {
      const op = request.url.split("?")[0]?.split(".").at(-1);
      let data: unknown;
      if (op === "decide_proposal") {
        await Promise.resolve();
        await Promise.resolve();
        if (!pending) throw new Error("Already decided");
        pending = false;
        const { decision } = JSON.parse(request.body ?? "{}") as { decision: string };
        data = { proposal: { ...proposal, status: decision === "accept" ? "applied" : "rejected" } };
      } else if (op === "link_doctype") {
        const link = { ...proposal, name: "L" + links.length };
        links.push(link);
        data = { status: "proposed", proposal: link };
      } else if (op === "list_proposals") {
        data = pending ? [proposal, ...links] : [...links];
        // The list captured before the decision arrives after its replacement.
        if (pending) for (let i = 0; i < 16; i++) await Promise.resolve();
      } else if (op === "list_conversations") {
        if (!pending && network.failReload) throw new Error("Offline");
        data = { conversations: store.conversations, latest_seq: pending ? 1 : 2 };
      } else if (op === "get_conversation") data = { thread: store.conversations[0], context_lens: { linked_entities: [] } };
      else data = [];
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    await store.refreshProposals();
    return { store, httpFetch, network, links, pending: () => pending };
  },
  async act({ store, network }, action: Action) {
    if (action === "refresh") await store.refreshProposals();
    else if (action === "link") await store.linkDocType("work", "Note", "N", "webmcp");
    else if (action === "bootstrap") {
      network.failReload = true;
      await store.bootstrap({ selectFirst: false });
    } else await store.decideProposal("P", action);
  },
  observe: ({ store, pending, links }) => ({
    pending: pending(),
    listed: store.proposals.some((item) => item.name === "P"),
    missing: links.filter((link) => !store.proposals.some((item) => item.name === link.name)).length,
  }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export const decision = test<Action, undefined, { inbox: typeof inbox }>({
  id: "proposal-decision",
  hosts: { inbox },
  maxSteps: 10,
  concurrency: 2,
  choices: (w) => w.snapshots.inbox.listed ? [choice("refresh"), choice("accept"), choice("reject")] : [choice("refresh")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    expect(snapshots.inbox.missing, "new-proposals-visible").toEqual(0);
    expect(snapshots.inbox.listed, "only-pending-proposals").toEqual(snapshots.inbox.pending);
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  ...decision,
  id: "proposal-refresh-offline",
  choices: (w) => w.snapshots.inbox.listed ? [choice("bootstrap"), choice("reject")] : [choice("refresh")],
});


export const links = test<Action, undefined, { inbox: typeof inbox }>({
  ...decision,
  id: "proposal-link",
  choices: (w) => w.snapshots.inbox.listed
    ? [choice("bootstrap"), choice("link"), choice("reject")]
    : [choice("refresh"), choice("link")],
});
