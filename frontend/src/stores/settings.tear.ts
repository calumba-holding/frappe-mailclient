import { choice, expect, host, test } from "@anomaly/tear/mbt";
import type { ImapSyncConfig, ImapSyncMode } from "@/client/types";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

const inbox = host({
  open() {
    const store = openInbox(["work"]);
    const platform = getPlatform();
    const httpFetch = platform.httpFetch;
    let saved: ImapSyncMode | undefined;
    platform.httpFetch = async (request) => {
      if (!request.url.endsWith(".save_imap_sync_config")) throw new Error(request.url);
      const { config } = JSON.parse(request.body ?? "{}") as { config: ImapSyncConfig };
      saved = config.mode;
      if (config.mode === "full_with_splits") await Promise.resolve();
      const message = { ok: true, data: config };
      return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message }) };
    };
    return { store, httpFetch, saved: () => saved };
  },
  async act({ store }, mode: ImapSyncMode) {
    await store.saveImapSyncConfig("work", {
      mode, inbox_folder: "INBOX", archive_folder: "Archive", trash_folder: "Trash", snoozed_folder: "Snoozed",
      split_folders: { updates: "", forums: "", promotions: "" }, delimiter: "/", last_synced_folders: [],
    });
  },
  observe: ({ store, saved }) => ({ saved: saved(), shown: store.imapSyncConfigs.work?.mode }),
  close({ store, httpFetch }) {
    getPlatform().httpFetch = httpFetch;
    store.dismissToast();
    store.$dispose();
    window.close();
  },
});

export default test<ImapSyncMode, undefined, { inbox: typeof inbox }>({
  id: "imap-settings",
  maxSteps: 10,
  concurrency: 2,
  hosts: { inbox },
  choices: () => [choice("full_with_splits"), choice("flags_and_triage")],
  act: (w, mode) => { w.hosts.inbox.send(mode); },
  check({ snapshots }) {
    const { shown, saved } = snapshots.inbox;
    expect(shown, "imap-mode-matches-save").toEqual(saved);
  },
});
