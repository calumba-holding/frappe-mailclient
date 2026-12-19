import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { Window } from "happy-dom";
import { getPlatform } from "@/platform";
import { useImapMailbox } from "./useImapMailbox";

type Action = "older" | "expunge" | "refresh" | "preview" | "replace" | "open3" | "open4";

const inbox = host({
  async open() {
    Object.assign(globalThis, { window: new Window() });
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    const server = { uids: [1, 2, 3, 4], validity: "1" };
    platform.httpFetch = async (request) => {
      const { action, before, uid } = JSON.parse(request.body ?? "{}") as { action?: string; before?: number; uid?: number };
      if (uid === 4) await new Promise<void>((resolve) => setImmediate(resolve));
      // The server pages by IMAP sequence number, which shifts after EXPUNGE.
      const end = before ? Math.min(before - 1, server.uids.length) : server.uids.length;
      const start = Math.max(0, end - 2);
      const data = action ? { digest: server.validity, missing: 1, verified: 0 }
        : uid ? { body: String(uid), truncated: false }
        : {
          mailbox: "Sent", uidvalidity: server.validity, before: start ? start + 1 : 0,
          messages: server.uids.slice(start, end).toReversed().map((id) => ({ uid: id })),
        };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    const box = useImapMailbox("work", "sent");
    await box.load();
    return { box, server, httpFetch };
  },
  async act({ box, server }, action: Action) {
    if (action === "expunge") {
      if (server.uids.length === 4) server.uids.shift();
    } else if (action === "replace") server.validity = "2";
    else if (!box.loading.value && !box.checking.value) {
      if (action === "preview") await box.checkSent("preview");
      else if (action === "open3" || action === "open4") await box.toggle(action === "open3" ? 3 : 4);
      else if (action === "refresh") await box.load();
      else if (box.page.value?.before) await box.load(box.page.value.before);
    }
  },
  observe: ({ box }) => ({
    uids: box.page.value?.messages.map((message) => message.uid) ?? [],
    validity: box.page.value?.uidvalidity,
    digest: box.report.value?.digest,
    open: box.openUid.value,
    body: box.detail.value?.body,
  }),
  close({ httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    window.close();
  },
});

export const pages = test<Action, undefined, { inbox: typeof inbox }>({
  id: "imap-pages",
  hosts: { inbox },
  concurrency: 2,
  maxSteps: 10,
  choices: () => [choice("older"), choice("expunge"), choice("refresh")],
  act(w, action) { w.hosts.inbox.send(action); },
  check({ snapshots }) {
    const { uids } = snapshots.inbox;
    expect(new Set(uids).size, "unique-headers").toEqual(uids.length);
    expect(uids[0], "keep-newest").toEqual(4);
  },
});

export default test<Action, undefined, { inbox: typeof inbox }>({
  ...pages,
  id: "imap-preview",
  choices: () => [choice("preview"), choice("replace"), choice("refresh")],
  check({ snapshots }) {
    const { validity, digest } = snapshots.inbox;
    if (validity === "2") expect(digest === "1", "no-stale-restore").toEqual(false);
  },
});

export const reader = test<Action, undefined, { inbox: typeof inbox }>({
  ...pages,
  id: "imap-reader",
  choices: () => [choice("open3"), choice("open4"), choice("older"), choice("refresh")],
  check({ snapshots }) {
    const { open, body } = snapshots.inbox;
    if (open !== null) expect(body, "body-matches-header").toEqual(String(open));
  },
});
