import { assert, choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "save" | "save-edit" | "save-lost-reply";

function open() {
  const store = openInbox(["Support"]);
  store.openNewComposer();

  const platform = getPlatform();
  const httpFetch = platform.httpFetch;
  const network = { loseReply: false };
  let creates = 0;
  platform.httpFetch = async (request) => {
    if (!request.url.endsWith(".upsert_draft")) throw new Error(request.url);
    // Frappe inserts a new Mail Draft for every upsert without a draft_id.
    const { draft_id } = JSON.parse(request.body ?? "{}") as { draft_id?: string | null };
    const name = draft_id ?? `draft-${++creates}`;
    if (network.loseReply) throw new Error("Response lost after commit");
    const bodyText = JSON.stringify({ message: { ok: true, data: { name } } });
    return { status: 200, ok: true, headers: {}, bodyText };
  };

  return {
    store,
    network,
    snapshot: () => ({ creates, saving: store.composerSaving }),
    close() {
      platform.httpFetch = httpFetch;
      store.dismissToast();
      store.$dispose();
      window.close();
    },
  };
}

const composer = host({
  open,
  async act({ store, network }, action: Action) {
    network.loseReply = action === "save-lost-reply";
    const saved = await store.saveDraft({
      draft_id: store.activeDraft?.name ?? null,
      email_account: "Support",
      recipients: ["alice@example.org"],
      subject: "Hello",
      body_html: action === "save-edit" ? "<p>Edited</p>" : "<p>Hi</p>",
    });
    return saved?.name ?? null;
  },
  observe: (app) => app.snapshot(),
  close: (app) => app.close(),
});

export const normal = test<Action, undefined, { composer: typeof composer }>({
  id: "composer-save",
  hosts: { composer },
  maxSteps: 10,
  concurrency: 2,
  choices: () => [choice("save"), choice("save-edit")],
  act(w, action) { w.hosts.composer.send(action); },
  check({ snapshots, step }) {
    const { creates, saving } = snapshots.composer;
    if (step > 0) assert(creates === 1, "one-draft-per-composer", `${creates} creates`);
    expect(saving, "save-settled").toEqual(false);
  },
});

export default test<Action, undefined, { composer: typeof composer }>({
  ...normal,
  id: "composer-retry",
  choices: () => [choice("save"), choice("save-lost-reply")],
});
