import { choice, expect, host, test } from "@anomaly/tear/mbt";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

type Action = "seal" | "send" | "undo" | "preview" | "send-expired" | "reply" | "drop-seal" | "check";

const inboxHost = host({
  open() {
    const platform = getPlatform();
    const previous = { ...platform };
    Object.assign(platform, { kind: "desktop" });
    const store = openInbox(["work"]);
    store.currentUser = "alice@example.org";
    store.authState = "authenticated";
    const rows = store.conversations.map((row) => ({ ...row, seen: false }));
    store.conversations = rows.slice();
    const network = { expire: false, dropSeal: false };
    let saved: unknown;
    let revision = 0;
    platform.httpFetch = async (request) => {
      const op = request.url.split("?")[0]?.split(".").at(-1);
      const draft = { name: "D", supports_send_revision: true, payload_sha256: "hash" };
      let data: unknown;
      switch (op) {
        case "upsert_draft":
        case "cancel_send":
          saved = { ...draft, draft_state: "editing", draft_revision: ++revision, base_thread_rev: 1 };
          data = saved;
          break;
        case "seal_and_send":
          if (network.dropSeal) throw new Error("Offline before commit");
          data = { ...draft, draft_state: "queued_undo", draft_revision: ++revision, sealed_by: store.currentUser, sealed_sha256: "hash" };
          break;
        case "release_send":
          saved = null;
          data = { status: "sent", draft: { ...draft, draft_state: "sent", draft_revision: ++revision } };
          break;
        case "list_accounts": data = store.accounts; break;
        case "list_conversations":
          if (network.expire) store.handleSessionExpired();
          data = { conversations: rows, latest_seq: revision };
          break;
        case "get_conversation": data = { thread: rows[0], context_lens: { linked_entities: [] }, drafts: saved ? [saved] : [] }; break;
        case "toggle_flag": data = { status: "applied" }; break;
        default: data = [];
      }
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
    };
    return { store, previous, network };
  },
  async act({ store, network }, action: Action) {
    if (!store.isAuthenticated) return;
    if (action === "preview") await store.selectThread("work", undefined, false);
    else if (action === "check") await store.checkSeal();
    else if (action === "send" || action === "send-expired") {
      network.expire = action === "send-expired";
      await store.sendNow();
    } else if (action === "undo") await store.undoSend();
    else {
      if (!store.showComposer) {
        if (action === "seal") store.openNewComposer();
        else if (!await store.openReplyComposer("work")) return;
      }
      if (store.composerSaving) return;
      network.dropSeal = action === "drop-seal";
      await store.sealAndSend({
        thread_id: store.composeSession?.threadId ?? null,
        draft_id: store.activeDraft?.name ?? null,
        email_account: "work", recipients: ["alice@example.org"], subject: "Hello", body_html: "Hi",
      });
    }
  },
  observe: ({ store }) => ({

    phase: store.composerSend.phase,
    draft: store.activeDraft?.draft_revision,
    cached: store.detailCache.work?.drafts[0]?.draft_revision,
    selected: store.selectedThreadId,
    unread: store.totalInboxUnread,
    expired: !store.isAuthenticated,
    notice: store.toast?.message ?? "",
  }),
  close({ store, previous }) {
    store.handleSessionExpired();
    store.dismissToast();
    store.$dispose();
    Object.assign(getPlatform(), previous);
    window.close();
  },
});

export const navigation = test<Action, undefined, { inbox: typeof inboxHost }>({
  id: "send-navigation",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox: inboxHost },
  choices: (w) => w.snapshots.inbox.phase === "queued" ? [choice("send"), choice("undo"), choice("preview")] : [choice("seal"), choice("preview")],
  act: (w, action) => { w.hosts.inbox.send(action); },
  reply({ snapshots: { inbox } }, sent) {
    if (sent.action === "seal" && !inbox.expired) expect(inbox.phase, "send-queued").toEqual("queued");
  },
  check({ snapshots }) {
    expect(snapshots.inbox.unread, "send-preserves-unread").toEqual(1);
  },
});

export default test<Action, undefined, { inbox: typeof inboxHost }>({
  ...navigation,
  id: "send-without-selection",
  choices: (w) => w.snapshots.inbox.phase === "queued" ? [choice("send"), choice("undo")] : [choice("seal")],
  check({ snapshots }) {
    expect(snapshots.inbox.selected, "send-keeps-empty-selection").toEqual(null);
  },
});

export const expiry = test<Action, undefined, { inbox: typeof inboxHost }>({
  ...navigation,
  id: "send-session-expiry",
  choices: (w) => w.snapshots.inbox.phase === "queued" ? [choice("send-expired"), choice("undo")] : [choice("seal")],
  check({ snapshots: { inbox } }) {
    if (inbox.expired) expect(inbox.notice.startsWith("Session expired"), "send-preserves-expiry").toEqual(true);
  },
});

export const recovery = test<Action, undefined, { inbox: typeof inboxHost }>({
  ...navigation,
  id: "send-recovery",
  choices({ snapshots: { inbox } }) {
    if (inbox.phase === "queued") return [choice("undo")];
    if (inbox.phase === "unconfirmed") return [choice("check")];
    return [choice("reply"), choice("drop-seal")];
  },
  reply({ snapshots: { inbox } }, sent) {
    if (sent.action === "check" || sent.action === "undo") {
      expect(inbox.phase, "return-to-editing").toEqual("editing");
      expect(inbox.draft, "restored-draft-cached").toEqual(inbox.cached);
    }
  },
});
