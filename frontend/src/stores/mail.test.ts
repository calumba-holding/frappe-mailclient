import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MailApiError } from "@/client/api";
import type { ConversationDetail, ConversationRow, DraftItem } from "@/client/types";

const api = vi.hoisted(() => ({ callMailApi: vi.fn() }));
const tauri = vi.hoisted(() => ({ invoke: vi.fn() }));
const offline = vi.hoisted(() => ({
  store: null as Record<string, ReturnType<typeof vi.fn>> | null,
}));

vi.mock("@/client/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/api")>()),
  callMailApi: api.callMailApi,
}));

vi.mock("@tauri-apps/api/core", () => ({ invoke: tauri.invoke, isTauri: () => true }));

vi.mock("@/platform", async (importOriginal) => {
  const { createWebPlatformBridge } = await import("@/platform/web");
  const desktop = {
    ...createWebPlatformBridge(),
    kind: "desktop",
    get offlineStore() {
      return offline.store;
    },
  };
  return { ...(await importOriginal<typeof import("@/platform")>()), getPlatform: () => desktop };
});

const { useMailStore } = await import("@/stores/mail");
const { createTauriPlatformBridge } = await import("@/platform/tauri");

function detailWithDraft(name: string): ConversationDetail {
  return {
    thread: { thread_id: "THREAD-A", email_account: "ops" },
    messages: [],
    comments: [],
    drafts: [{ name }],
    context_lens: { linked_entities: [] },
  } as unknown as ConversationDetail;
}

  function draftDetail(revision: number, body: string): ConversationDetail {
    return {
      thread: { thread_id: "THREAD-A", email_account: "ops" },
      messages: [],
      comments: [],
      drafts: [{ name: "DR-1", draft_revision: revision, body_html: body }],
      context_lens: { linked_entities: [] },
    } as unknown as ConversationDetail;
  }

function withEntity(threadId: string, entity: string): ConversationDetail {
  return {
    thread: { thread_id: threadId, email_account: "ops" },
    messages: [],
    drafts: [],
    context_lens: { linked_entities: [{ doctype: "Issue", name: entity }] },
  } as unknown as ConversationDetail;
}

function row(threadId: string): ConversationRow {
  return { thread_id: threadId, email_account: "ops", folder_state: "inbox", seen: true } as unknown as ConversationRow;
}

function offlineSnapshot(details: Record<string, ConversationDetail>) {
  return {
    accounts: [{ name: "ops", enabled_in_mailclient: true }],
    conversations: Object.keys(details).map(row),
    details,
    proposals: [],
    todos: [],
    imap_configs: {},
    latest_seq: 0,
    pending_outbox_count: 0,
  };
}

function signedInStore(): ReturnType<typeof useMailStore> {
  const store = useMailStore();
  store.serverUrl = "https://a.example";
  store.currentUser = "a@x.example";
  return store;
}

const payload = { email_account: "ops", recipients: ["a@x.example"], subject: "Hi", body_html: "<p>Hi</p>" };

describe("composer sessions", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    api.callMailApi.mockReset();
    offline.store = null;
  });

  it("refuses a second save and a close while the first save is in flight", async () => {
    let resolveSave: ((draft: DraftItem) => void) | undefined;
    api.callMailApi.mockReturnValueOnce(new Promise<DraftItem>((resolve) => (resolveSave = resolve)));
    const store = useMailStore();
    expect(store.openNewComposer()).toBe(true);

    const first = store.saveDraft(payload);
    expect(await store.saveDraft(payload)).toBeNull();
    store.closeComposer();
    expect(store.showComposer).toBe(true);
    expect(api.callMailApi).toHaveBeenCalledTimes(1);

    resolveSave?.({ name: "DR-1" } as DraftItem);
    expect((await first)?.name).toBe("DR-1");
    expect(store.activeDraft?.name).toBe("DR-1");
    store.closeComposer();
    expect(store.showComposer).toBe(false);
  });

  it("retries an unconfirmed create under one identity and gives the next composer a new one", async () => {
    api.callMailApi
      .mockRejectedValueOnce(new MailApiError("NETWORK_ERROR", "Response lost"))
      .mockResolvedValue({ name: "DR-1" });
    const store = signedInStore();
    store.openNewComposer();
    expect(await store.saveDraft(payload)).toBeNull();
    const edited = { ...payload, body_html: "<p>Revised</p>" };
    expect((await store.saveDraft(edited))?.name).toBe("DR-1");
    await store.saveDraft({ ...edited, draft_id: "DR-1" });
    store.closeComposer();
    store.openNewComposer();
    await store.saveDraft(payload);

    const id = api.callMailApi.mock.calls[0]?.[1].client_draft_id;
    expect(id).toEqual(expect.any(String));
    expect(callsTo("upsert_draft")).toEqual([
      { ...payload, client_draft_id: id, client_draft_revision: 1 },
      { ...edited, client_draft_id: id, client_draft_revision: 2 },
      { ...edited, draft_id: "DR-1" },
      { ...payload, client_draft_id: expect.any(String), client_draft_revision: 1 },
    ]);
    expect(api.callMailApi.mock.calls[3]?.[1].client_draft_id).not.toBe(id);
  });

  it("reports a blocked open without navigating to the requested thread", async () => {
    const store = useMailStore();
    store.openNewComposer();

    expect(store.openNewComposer()).toBe(false);
    expect(await store.openReplyComposer("THREAD-B", "webmcp")).toBe(false);
    expect(store.selectedThreadId).toBeNull();
    expect(store.composeSession?.threadId).toBeNull();
    expect(api.callMailApi).not.toHaveBeenCalled();
  });

  it("refreshes a selected cached thread before an agent reply so it opens the latest draft", async () => {
    api.callMailApi.mockResolvedValue(detailWithDraft("DR-NEW"));
    const store = useMailStore();
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": detailWithDraft("DR-OLD") };

    expect(await store.openReplyComposer("THREAD-A", "webmcp")).toBe(true);
    expect(api.callMailApi).toHaveBeenCalledWith(
      "get_conversation",
      { thread_id: "THREAD-A", include_linked_context: true },
      "GET",
    );
    expect(store.activeDraft?.name).toBe("DR-NEW");
    expect(store.composeSession?.threadId).toBe("THREAD-A");
  });

  it("refuses an agent reply when the refresh fails instead of opening the cached draft", async () => {
    api.callMailApi.mockRejectedValueOnce(new Error("boom"));
    const store = useMailStore();
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": detailWithDraft("DR-OLD") };

    expect(await store.openReplyComposer("THREAD-A", "webmcp")).toBe(false);
    expect(store.showComposer).toBe(false);
    expect(store.activeDraft).toBeNull();
  });

  it("drops an agent reply superseded by a composer opened while the thread loaded", async () => {
    let resolveDetail: ((detail: ConversationDetail) => void) | undefined;
    api.callMailApi.mockReturnValueOnce(new Promise<ConversationDetail>((resolve) => (resolveDetail = resolve)));
    const store = useMailStore();
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": detailWithDraft("DR-OLD") };

    const agentOpen = store.openReplyComposer("THREAD-A", "webmcp");
    expect(store.openNewComposer({ to: "b@x.example", subject: "Mine", body: "" })).toBe(true);
    resolveDetail?.(detailWithDraft("DR-NEW"));

    expect(await agentOpen).toBe(false);
    expect(store.composeSession?.prefill?.subject).toBe("Mine");
    expect(store.activeDraft).toBeNull();
  });

  it("opens a human reply from the cached conversation when the desktop is offline", async () => {
    api.callMailApi.mockRejectedValue(new MailApiError("NETWORK_ERROR", "Offline"));
    const store = useMailStore();
    store.selectedThreadId = "THREAD-B";
    store.detailCache = { "THREAD-A": detailWithDraft("DR-CACHED") };

    expect(await store.openReplyComposer("THREAD-A")).toBe(true);
    expect(store.isOffline).toBe(true);
    expect(store.activeDraft?.name).toBe("DR-CACHED");
    expect(store.composeSession?.threadId).toBe("THREAD-A");
  });

  it("refuses an agent reply from the cached conversation when the desktop is offline", async () => {
    api.callMailApi.mockRejectedValue(new MailApiError("NETWORK_ERROR", "Offline"));
    const store = useMailStore();
    store.detailCache = { "THREAD-A": detailWithDraft("DR-CACHED") };

    expect(await store.openReplyComposer("THREAD-A", "webmcp")).toBe(false);
    expect(store.showComposer).toBe(false);
  });

  it("drops an offline human reply when the user switches during the load", async () => {
    let rejectDetail: ((err: Error) => void) | undefined;
    api.callMailApi.mockReturnValueOnce(new Promise((_, reject) => (rejectDetail = reject)));
    const store = useMailStore();
    store.detailCache = { "THREAD-A": detailWithDraft("DR-CACHED") };

    const open = store.openReplyComposer("THREAD-A");
    store.currentUser = "other@x.example";
    rejectDetail?.(new MailApiError("NETWORK_ERROR", "Offline"));

    expect(await open).toBe(false);
    expect(store.showComposer).toBe(false);
    expect(store.isOffline).toBe(false);
  });

  it("opens a human reply on a selected cached thread from the refresh still in flight", async () => {
    let resolveDetail: ((detail: ConversationDetail) => void) | undefined;
    api.callMailApi
      .mockReturnValueOnce(new Promise<ConversationDetail>((resolve) => (resolveDetail = resolve)))
      .mockResolvedValue(undefined);
    const store = useMailStore();
    store.detailCache = { "THREAD-A": detailWithDraft("DR-OLD") };

    const refresh = store.selectThread("THREAD-A", undefined, false);
    const open = store.openReplyComposer();
    await Promise.resolve();
    expect(store.showComposer).toBe(false);
    resolveDetail?.(detailWithDraft("DR-NEW"));

    expect(await refresh).toBe("fresh");
    expect(await open).toBe(true);
    expect(store.activeDraft?.name).toBe("DR-NEW");
    expect(store.composeSession?.threadId).toBe("THREAD-A");
  });

  it("keeps the newer conversation when an older overlapping load answers last", async () => {
    let resolveOlder: ((detail: ConversationDetail) => void) | undefined;
    api.callMailApi
      .mockReturnValueOnce(new Promise<ConversationDetail>((resolve) => (resolveOlder = resolve)))
      .mockResolvedValueOnce(detailWithDraft("DR-NEW"));
    const store = useMailStore();

    const older = store.selectThread("THREAD-A", undefined, false);
    expect(await store.selectThread("THREAD-A", undefined, false)).toBe("fresh");
    resolveOlder?.(detailWithDraft("DR-OLD"));
    await older;

    expect(store.detailCache["THREAD-A"]?.drafts[0]?.name).toBe("DR-NEW");
  });

  it("opens a human reply from a newer refresh when the older refresh it waited on fails", async () => {
    let rejectOlder: ((err: Error) => void) | undefined;
    api.callMailApi
      .mockReturnValueOnce(new Promise((_, reject) => (rejectOlder = reject)))
      .mockResolvedValueOnce(detailWithDraft("DR-NEW"))
      .mockResolvedValue(undefined);
    const store = useMailStore();
    store.detailCache = { "THREAD-A": detailWithDraft("DR-OLD") };

    const older = store.selectThread("THREAD-A", undefined, false);
    const open = store.openReplyComposer();
    expect(await store.selectThread("THREAD-A", undefined, false)).toBe("fresh");
    rejectOlder?.(new Error("boom"));

    expect(await older).toBe("fresh");
    expect(await open).toBe(true);
    expect(store.activeDraft?.name).toBe("DR-NEW");
    expect(store.toast).toBeNull();
  });

  it("loads actions for a selected thread whose neighbor prefetch answers first", async () => {
    const pending = new Map<string, (detail: ConversationDetail) => void>();
    let prefetched = false;
    api.callMailApi.mockImplementation((method: string, params: { thread_id?: string; docname?: string }) => {
      if (method === "list_doctype_verbs") return Promise.resolve([{ name: `verb-${params.docname}` }]);
      const id = params.thread_id ?? "";
      if (pending.has(id)) {
        prefetched = true;
        return Promise.resolve(withEntity(id, "PREFETCH"));
      }
      return new Promise((resolve) => pending.set(id, resolve));
    });
    const store = useMailStore();
    store.conversations = [row("THREAD-A"), row("THREAD-B")];

    const loadA = store.selectThread("THREAD-A", undefined, false);
    const loadB = store.selectThread("THREAD-B", undefined, false);
    const [resolveA, resolveB] = [pending.get("THREAD-A"), pending.get("THREAD-B")];
    resolveA?.(withEntity("THREAD-A", "A"));
    await loadA;
    await vi.waitFor(() => expect(prefetched).toBe(true));
    resolveB?.(withEntity("THREAD-B", "B"));

    expect(await loadB).toBe("fresh");
    expect(store.detailCache["THREAD-B"]?.context_lens.linked_entities[0]?.name).toBe("B");
    await vi.waitFor(() => expect(store.activeVerbs).toEqual([{ name: "verb-B" }]));
  });

  describe("SQLite detail fallback", () => {
    const getDetail = vi.fn();

    beforeEach(() => {
      getDetail.mockReset();
      offline.store = { getDetail, saveDetail: vi.fn().mockResolvedValue(undefined) };
    });

    it("keeps a newer live draft when an older load's SQLite read answers last", async () => {
      let resolveSqlite: ((detail: ConversationDetail) => void) | undefined;
      getDetail
        .mockReturnValueOnce(new Promise((resolve) => (resolveSqlite = resolve)))
        .mockResolvedValueOnce(null);
      let resolveOlderLive: ((detail: ConversationDetail) => void) | undefined;
      api.callMailApi
        .mockResolvedValueOnce(detailWithDraft("DR-NEW"))
        .mockReturnValueOnce(new Promise((resolve) => (resolveOlderLive = resolve)));
      const store = signedInStore();

      const older = store.selectThread("THREAD-A", undefined, false);
      expect(await store.selectThread("THREAD-A", undefined, false)).toBe("fresh");
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.name).toBe("DR-NEW");
      resolveSqlite?.(detailWithDraft("DR-SQLITE"));
      await vi.waitFor(() => expect(resolveOlderLive).toBeDefined());
      resolveOlderLive?.(detailWithDraft("DR-OLD"));

      expect(await older).toBe("fresh");
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.name).toBe("DR-NEW");
    });

    it("opens the SQLite detail when the desktop is offline", async () => {
      getDetail.mockResolvedValueOnce(detailWithDraft("DR-SQLITE"));
      api.callMailApi.mockRejectedValue(new MailApiError("NETWORK_ERROR", "Offline"));
      const store = signedInStore();

      expect(await store.selectThread("THREAD-A", undefined, false)).toBe("cached");
      expect(store.isOffline).toBe(true);
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.name).toBe("DR-SQLITE");
    });

    it("imports a newer synced detail for an unselected thread whose own write was pending when the reload started", async () => {
      const local = { ...withEntity("THREAD-B", "LOCAL"), comments: [] };
      const synced = { ...withEntity("THREAD-B", "SYNCED"), comments: [] };
      let stored: ConversationDetail | null = null;
      const write = deferred<undefined>();
      getDetail.mockImplementation(() => Promise.resolve(stored));
      offline.store = {
        getDetail,
        saveDetail: vi.fn(() => write.promise),
        loadSnapshot: vi.fn(() => Promise.resolve(offlineSnapshot({ "THREAD-B": synced }))),
      };
      api.callMailApi.mockImplementation((op: string) => Promise.resolve(op === "get_conversation" ? local : []));
      const store = signedInStore();
      expect(await store.selectThread("THREAD-B", undefined, false)).toBe("fresh");
      store.selectedThreadId = "THREAD-A";
      stored = synced;
      getDetail.mockClear();

      const reload = store.reloadFromSqlite();
      await vi.waitFor(() => expect(offline.store?.loadSnapshot).toHaveBeenCalled());
      expect(store.detailCache["THREAD-B"]).toEqual(local);
      write.resolve(undefined);
      await reload;

      expect(store.detailCache["THREAD-B"]).toEqual(synced);
      expect(getDetail.mock.calls.filter(([, , tid]) => tid === "THREAD-B")).toHaveLength(1);
    });
  });

  describe("draft save for a thread that is not selected", () => {
    const sqlite = new Map<string, ConversationDetail>();

    const replyPayload = { ...payload, thread_id: "THREAD-A", draft_id: "DR-1", body_html: "<p>v2</p>" };

    beforeEach(() => {
      sqlite.clear();
      sqlite.set("THREAD-A", draftDetail(1, "<p>v1</p>"));
      tauri.invoke.mockReset().mockImplementation((cmd: string, args: { threadId: string; draft: DraftItem }) => {
        const stored = sqlite.get(args.threadId);
        if (cmd === "offline_get_detail") return Promise.resolve(stored ?? null);
        if (cmd !== "offline_merge_saved_draft") return Promise.resolve(null);
        if (!stored) return Promise.resolve(null);
        const merged = { ...stored, drafts: [args.draft] };
        sqlite.set(args.threadId, merged);
        return Promise.resolve(merged);
      });
      offline.store = { ...createTauriPlatformBridge().offlineStore } as unknown as typeof offline.store;
    });

    it("reopens the saved draft offline after memory is cleared", async () => {
      api.callMailApi.mockResolvedValueOnce(draftDetail(2, "<p>v2</p>").drafts[0]);
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": draftDetail(1, "<p>v1</p>") };
      store.openNewComposer();

      expect((await store.saveDraft(replyPayload))?.draft_revision).toBe(2);
      expect(store.selectedThreadId).toBe("THREAD-B");
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.body_html).toBe("<p>v2</p>");

      setActivePinia(createPinia());
      api.callMailApi.mockReset().mockRejectedValue(new MailApiError("NETWORK_ERROR", "Offline"));
      const reopened = signedInStore();
      expect(await reopened.openReplyComposer("THREAD-A")).toBe(true);
      expect(reopened.activeDraft?.draft_revision).toBe(2);
      expect(reopened.activeDraft?.body_html).toBe("<p>v2</p>");
    });

    it("keeps the newer revision a sync wrote to SQLite, in SQLite and in memory", async () => {
      api.callMailApi.mockResolvedValueOnce(draftDetail(2, "<p>v2</p>").drafts[0]);
      sqlite.set("THREAD-A", draftDetail(3, "<p>v3</p>"));
      tauri.invoke.mockImplementation((_cmd: string, args: { threadId: string }) =>
        Promise.resolve(sqlite.get(args.threadId) ?? null),
      );
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": draftDetail(1, "<p>v1</p>") };

      await store.saveDraft(replyPayload);

      expect(tauri.invoke).toHaveBeenCalledWith("offline_merge_saved_draft", {
        serverUrl: "https://a.example",
        user: "a@x.example",
        threadId: "THREAD-A",
        draft: draftDetail(2, "<p>v2</p>").drafts[0],
      });
      expect(tauri.invoke).not.toHaveBeenCalledWith("offline_save_detail", expect.anything());
      expect(sqlite.get("THREAD-A")?.drafts[0]?.body_html).toBe("<p>v3</p>");
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.body_html).toBe("<p>v3</p>");
    });

    it("keeps a sealed draft in memory when the save of the same revision confirms late", async () => {
      api.callMailApi.mockResolvedValueOnce({ ...draftDetail(2, "<p>v2</p>").drafts[0], draft_state: "editing" });
      sqlite.clear();
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      const sealed = { ...draftDetail(2, "<p>v2</p>").drafts[0], draft_state: "queued_undo" } as DraftItem;
      store.detailCache = { "THREAD-A": { ...draftDetail(2, "<p>v2</p>"), drafts: [sealed] } };

      await store.saveDraft(replyPayload);

      expect(store.detailCache["THREAD-A"]?.drafts).toEqual([sealed]);
    });

    it("does not bring back a draft that SQLite holds as removed", async () => {
      api.callMailApi.mockResolvedValueOnce(draftDetail(2, "<p>v2</p>").drafts[0]);
      sqlite.set("THREAD-A", { ...draftDetail(2, "<p>v2</p>"), drafts: [] });
      tauri.invoke.mockImplementation((_cmd: string, args: { threadId: string }) =>
        Promise.resolve(sqlite.get(args.threadId) ?? null),
      );
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": { ...draftDetail(1, "<p>v1</p>"), drafts: [] } };

      await store.saveDraft(replyPayload);

      expect(store.detailCache["THREAD-A"]?.drafts).toEqual([]);
    });

    it("takes SQLite's seal at the saved revision over the editing copy in memory and the composer", async () => {
      const editing = { ...draftDetail(2, "<p>v2</p>").drafts[0], draft_state: "editing" } as DraftItem;
      const sealed = { ...editing, draft_state: "queued_undo" } as DraftItem;
      api.callMailApi.mockResolvedValueOnce(editing);
      sqlite.set("THREAD-A", { ...draftDetail(2, "<p>v2</p>"), drafts: [sealed] });
      tauri.invoke.mockImplementation((_cmd: string, args: { threadId: string }) =>
        Promise.resolve(sqlite.get(args.threadId) ?? null),
      );
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": { ...draftDetail(2, "<p>v2</p>"), drafts: [editing] } };
      store.openNewComposer();
      store.activeDraft = editing;

      await store.saveDraft(replyPayload);

      expect(store.detailCache["THREAD-A"]?.drafts).toEqual([sealed]);
      expect(store.activeDraft).toEqual(sealed);
    });

    it("drops the editing copy from memory when SQLite confirms the draft removed", async () => {
      const editing = { ...draftDetail(2, "<p>v2</p>").drafts[0], draft_state: "editing" } as DraftItem;
      api.callMailApi.mockResolvedValueOnce(editing);
      sqlite.set("THREAD-A", { ...draftDetail(2, "<p>v2</p>"), drafts: [] });
      tauri.invoke.mockImplementation((_cmd: string, args: { threadId: string }) =>
        Promise.resolve(sqlite.get(args.threadId) ?? null),
      );
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": { ...draftDetail(2, "<p>v2</p>"), drafts: [editing] } };

      await store.saveDraft(replyPayload);

      expect(store.detailCache["THREAD-A"]?.drafts).toEqual([]);
    });

    it("keeps a higher revision in memory over SQLite's older copy and its removal", async () => {
      const newer = draftDetail(3, "<p>v3</p>").drafts[0] as DraftItem;
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      tauri.invoke.mockImplementation((_cmd: string, args: { threadId: string }) =>
        Promise.resolve(sqlite.get(args.threadId) ?? null),
      );

      for (const sqliteDrafts of [[draftDetail(2, "<p>v2</p>").drafts[0]], []]) {
        api.callMailApi.mockResolvedValueOnce(draftDetail(2, "<p>v2</p>").drafts[0]);
        sqlite.set("THREAD-A", { ...draftDetail(2, "<p>v2</p>"), drafts: sqliteDrafts } as ConversationDetail);
        store.detailCache = { "THREAD-A": draftDetail(3, "<p>v3</p>") };

        await store.saveDraft(replyPayload);

        expect(store.detailCache["THREAD-A"]?.drafts).toEqual([newer]);
      }
    });

    it("reports a failed cache write through the bridge without saving to the server again", async () => {
      api.callMailApi.mockResolvedValueOnce(draftDetail(2, "<p>v2</p>").drafts[0]);
      tauri.invoke.mockRejectedValue(new Error("disk full"));
      const store = signedInStore();
      store.selectedThreadId = "THREAD-B";
      store.detailCache = { "THREAD-A": draftDetail(1, "<p>v1</p>") };

      expect((await store.saveDraft(replyPayload))?.name).toBe("DR-1");
      expect(api.callMailApi).toHaveBeenCalledTimes(1);
      expect(store.toast?.tone).toBe("amber");
      expect(store.detailCache["THREAD-A"]?.drafts[0]?.body_html).toBe("<p>v2</p>");
      await expect(offline.store?.saveDetail?.("https://a.example", "a@x.example", "THREAD-A", {}, "")).resolves.toBeUndefined();
    });
  });

  describe("offline draft save", () => {
    const enqueueOp = vi.fn();

    beforeEach(() => {
      enqueueOp.mockReset().mockResolvedValue(1);
      offline.store = { enqueueOp, saveSnapshot: vi.fn().mockResolvedValue(undefined) };
    });

    it("queues a failed save in the same profile", async () => {
      api.callMailApi.mockRejectedValueOnce(new MailApiError("NETWORK_ERROR", "Offline"));
      const store = signedInStore();
      store.openNewComposer();

      expect(await store.saveDraft(payload)).toBeNull();
      expect(enqueueOp).toHaveBeenCalledWith(
        "https://a.example",
        "a@x.example",
        expect.objectContaining({
          op_name: "upsert_draft",
          params: { ...payload, client_draft_id: expect.any(String), client_draft_revision: 1 },
        }),
      );
      expect(enqueueOp.mock.calls[0]?.[2].params).toEqual(api.callMailApi.mock.calls[0]?.[1]);
      expect(store.pendingSyncCount).toBe(1);
      expect(store.isOffline).toBe(true);
    });

    it("queues a save that fails after a profile switch into the original profile only", async () => {
      let rejectSave: ((err: Error) => void) | undefined;
      api.callMailApi.mockReturnValueOnce(new Promise((_, reject) => (rejectSave = reject)));
      const store = signedInStore();
      store.openNewComposer();

      const save = store.saveDraft(payload);
      store.serverUrl = "https://b.example";
      store.currentUser = "b@x.example";
      rejectSave?.(new MailApiError("NETWORK_ERROR", "Offline"));

      expect(await save).toBeNull();
      expect(enqueueOp).toHaveBeenCalledTimes(1);
      expect(enqueueOp).toHaveBeenCalledWith(
        "https://a.example",
        "a@x.example",
        expect.objectContaining({
          op_name: "upsert_draft",
          params: { ...payload, client_draft_id: expect.any(String), client_draft_revision: 1 },
        }),
      );
      expect(enqueueOp.mock.calls[0]?.[2].params).toEqual(api.callMailApi.mock.calls[0]?.[1]);
      expect(store.pendingSyncCount).toBe(0);
      expect(store.isOffline).toBe(false);
      expect(store.toast).toBeNull();
    });

    it("reuses the composer's offline op when its retry fails after a profile switch", async () => {
      let rejectRetry: ((err: Error) => void) | undefined;
      api.callMailApi
        .mockRejectedValueOnce(new MailApiError("NETWORK_ERROR", "Offline"))
        .mockReturnValueOnce(new Promise((_, reject) => (rejectRetry = reject)));
      const store = signedInStore();
      store.openNewComposer();
      await store.saveDraft(payload);

      const retry = store.saveDraft(payload);
      store.serverUrl = "https://b.example";
      store.currentUser = "b@x.example";
      rejectRetry?.(new MailApiError("NETWORK_ERROR", "Offline"));

      expect(await retry).toBeNull();
      const [first, second] = enqueueOp.mock.calls;
      expect(second?.slice(0, 2)).toEqual(["https://a.example", "a@x.example"]);
      expect(second?.[2].op_id).toBe(first?.[2].op_id);
      expect(second?.[2].params).toEqual({ ...first?.[2].params, client_draft_revision: 2 });
      expect(enqueueOp).toHaveBeenCalledTimes(2);
    });
  });
});

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void; reject: (err: unknown) => void } {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((ok, fail) => ((resolve = ok), (reject = fail)));
  return { promise, resolve, reject };
}

const staleRevision = (): Promise<never> =>
  Promise.reject(new MailApiError("STALE_REVISION", "Draft revision changed."));

const callsTo = (op: string): unknown[] =>
  api.callMailApi.mock.calls.filter((call) => call[0] === op).map((call) => call[1]);

describe("composer send", () => {
  const saved = {
    name: "DR-1",
    payload_sha256: "sha-1",
    draft_state: "editing",
    draft_revision: 3,
    supports_send_revision: true,
  } as DraftItem;
  const sealed = {
    ...saved,
    draft_state: "queued_undo",
    draft_revision: 4,
    sealed_by: "a@x.example",
    sealed_sha256: "sha-1",
  } as DraftItem;
  const queued = { phase: "queued", draftId: "DR-1", revision: 4, deadline: 5000 };
  // release_send answers with the draft one transition past the queued revision it released.
  const released = (revision = 4, status = "sent") => ({
    status,
    communication: "COMM-1",
    draft: { ...sealed, draft_state: "sent", draft_revision: revision + 1 },
  });
  const liveThread = (...drafts: unknown[]) => Promise.resolve({ ...detailWithDraft("DR-1"), drafts });
  type Handler = (params: Record<string, unknown>) => Promise<unknown>;

  function route(handlers: Record<string, Handler>): void {
    api.callMailApi.mockImplementation((op: string, params: Record<string, unknown>) => {
      const handler = handlers[op];
      if (handler) return handler(params);
      if (op === "list_accounts") return Promise.resolve([{ name: "ops", enabled_in_mailclient: true }]);
      return Promise.resolve(op === "list_conversations" ? { conversations: [], total: 0, latest_seq: 0 } : []);
    });
  }

  async function queuedStore(handlers: Record<string, Handler> = {}): Promise<ReturnType<typeof useMailStore>> {
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.resolve(sealed),
      ...handlers,
    });
    const store = signedInStore();
    store.openNewComposer();
    await store.sealAndSend(payload);
    expect(store.composerSend).toEqual(queued);
    return store;
  }

  beforeEach(() => {
    setActivePinia(createPinia());
    api.callMailApi.mockReset();
    offline.store = null;
    vi.useFakeTimers({ now: 0 });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("holds Close from Seal until the send ends and drops a seal answer after a profile reset", async () => {
    const seal = deferred<DraftItem>();
    route({ upsert_draft: () => Promise.resolve(saved), seal_and_send: () => seal.promise });
    const store = signedInStore();
    store.openNewComposer();

    const pending = store.sealAndSend(payload);
    await vi.waitFor(() => expect(callsTo("seal_and_send")).toHaveLength(1));
    store.closeComposer();
    expect(store.showComposer).toBe(true);
    expect(store.composerSend).toEqual({ phase: "sealing" });

    store.handleSessionExpired();
    seal.resolve(sealed);
    await pending;
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(store.activeDraft).toBeNull();
    expect(callsTo("release_send")).toEqual([]);
  });

  it("keeps an old seal answer out of a new session that is sealing too", async () => {
    const oldSeal = deferred<DraftItem>();
    const newSave = deferred<DraftItem>();
    const saves = [() => Promise.resolve(saved), () => newSave.promise];
    route({ upsert_draft: () => saves.shift()?.() ?? Promise.resolve(null), seal_and_send: () => oldSeal.promise });
    const store = signedInStore();
    store.openNewComposer();
    const first = store.sealAndSend(payload);
    await vi.waitFor(() => expect(callsTo("seal_and_send")).toHaveLength(1));

    store.handleSessionExpired();
    store.openNewComposer();
    const second = store.sealAndSend(payload);
    oldSeal.resolve(sealed);
    await first;

    expect(store.composerSend).toEqual({ phase: "sealing" });
    expect(store.activeDraft).toBeNull();
    newSave.reject(new MailApiError("VALIDATION", "Recipient missing."));
    await second;
    expect(store.composerSend).toEqual({ phase: "editing" });
  });

  it("releases at the server deadline without forcing it and retries while the server still waits", async () => {
    const outcomes = [{ status: "waiting_undo_window", draft: { ...sealed, send_after: "1970-01-01 00:00:05" } }, released()];
    const store = await queuedStore({ release_send: () => Promise.resolve(outcomes.shift()) });
    store.closeComposer();
    expect(store.showComposer).toBe(true);

    await vi.advanceTimersByTimeAsync(4999);
    expect(callsTo("release_send")).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 }]);
    expect(store.composerSend).toEqual({ ...queued, deadline: 6000 });

    await vi.advanceTimersByTimeAsync(1000);
    expect(callsTo("release_send")).toEqual([
      { draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 },
      { draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 },
    ]);
    expect(store.showComposer).toBe(false);
    expect(store.activeDraft).toBeNull();
    expect(store.composerSend).toEqual({ phase: "editing" });
  });

  it("forces one release for Send now even when pressed twice, and ignores Undo meanwhile", async () => {
    const release = deferred<unknown>();
    const store = await queuedStore({ release_send: () => release.promise });

    void store.sendNow();
    void store.sendNow();
    await store.undoSend();
    release.resolve(released());
    await vi.advanceTimersByTimeAsync(10_000);

    expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: true, expected_draft_revision: 4 }]);
    expect(callsTo("cancel_send")).toEqual([]);
    expect(store.showComposer).toBe(false);
  });

  it.each([null, "THREAD-B"])("preserves selection %s and unread mail during post-send refresh", async (selection) => {
    const unread = { ...row("THREAD-B"), seen: false, split_category: "primary" };
    const store = await queuedStore({
      release_send: () => Promise.resolve(released()),
      list_conversations: () => Promise.resolve({ conversations: [unread], latest_seq: 1 }),
    });
    store.selectedThreadId = selection;

    await store.sendNow();

    expect(store.latestSeq).toBe(1);
    expect(store.selectedThreadId).toBe(selection);
    expect(store.totalInboxUnread).toBe(1);
    expect(callsTo("toggle_flag")).toEqual([]);
  });

  it("leaves the session expiry notice visible when the post-send refresh returns", async () => {
    const refresh = deferred<unknown>();
    const store = await queuedStore({
      release_send: () => Promise.resolve(released()),
      list_conversations: () => refresh.promise,
    });
    const sending = store.sendNow();
    await vi.waitFor(() => expect(callsTo("list_conversations")).toHaveLength(1));
    store.handleSessionExpired();
    refresh.resolve({ conversations: [], latest_seq: 2 });
    await sending;

    expect(store.toast?.message).toContain("Session expired");
    expect(store.latestSeq).toBe(0);
  });

  it("refreshes the selected reply thread after sending without marking it read", async () => {
    const unread = { ...row("THREAD-A"), seen: false, split_category: "primary" };
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.resolve(sealed),
      release_send: () => Promise.resolve(released()),
      list_conversations: () => Promise.resolve({ conversations: [unread], latest_seq: 1 }),
      get_conversation: () => callsTo("release_send").length ? liveThread() : liveThread(saved),
    });
    const store = signedInStore();
    await store.openReplyComposer("THREAD-A");
    await store.sealAndSend({ ...payload, thread_id: "THREAD-A", draft_id: saved.name });
    expect(store.activeConversation?.drafts).toEqual([saved]);
    await store.sendNow();

    expect(store.activeConversation?.drafts).toEqual([]);
    expect(callsTo("toggle_flag")).toEqual([]);
  });

  it("shows why the server refused an automatic release and retries only on Send now", async () => {
    const outcomes: (() => Promise<unknown>)[] = [
      () => Promise.reject(new MailApiError("SEAL_INVALID", "Inbound revision changed.")),
      () => Promise.resolve(released(4, "already_sent")),
    ];
    const store = await queuedStore({ release_send: () => outcomes.shift()?.() ?? Promise.resolve(null) });

    await vi.advanceTimersByTimeAsync(5000);
    expect(store.composerSend).toEqual({
      phase: "failed",
      draftId: "DR-1",
      revision: 4,
      message: "Not sent. Inbound revision changed.",
    });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(callsTo("release_send")).toHaveLength(1);
    expect(store.composerCanClose).toBe(true);

    await store.sendNow();
    expect(callsTo("release_send")).toEqual([
      { draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 },
      { draft_id: "DR-1", force_immediate: true, expected_draft_revision: 4 },
    ]);
    expect(store.showComposer).toBe(false);
  });

  it.each([new MailApiError("NETWORK_ERROR", "Offline"), new MailApiError("HTTP_504", "Gateway timeout")])(
    "does not claim a send failed when the release answer was lost (%s)",
    async (err) => {
      const store = await queuedStore({
        release_send: async () => {
          throw err;
        },
      });
      await vi.advanceTimersByTimeAsync(5000);
      expect(store.composerSend).toEqual({
        phase: "failed",
        draftId: "DR-1",
        revision: 4,
        message: "Couldn't confirm the send. Check your connection, then choose Send now.",
      });
      expect(store.showComposer).toBe(true);
    },
  );

  it("returns an undone send to editing with the restored draft and no timer", async () => {
    const restored = { ...saved, draft_revision: 5 } as DraftItem;
    const store = await queuedStore({ cancel_send: () => Promise.resolve(restored) });

    await store.undoSend();
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(store.activeDraft).toEqual(restored);
    expect(callsTo("cancel_send")).toEqual([{ draft_id: "DR-1", expected_draft_revision: 4 }]);
    expect(callsTo("release_send")).toEqual([]);
  });

  it("keeps the timer stopped when Undo fails", async () => {
    const store = await queuedStore({
      cancel_send: () => Promise.reject(new MailApiError("VALIDATION", "Draft is not queued.")),
    });

    await store.undoSend();
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.composerSend).toEqual({
      phase: "failed",
      draftId: "DR-1",
      revision: 4,
      message: "Undo failed. Draft is not queued.",
    });
    expect(callsTo("release_send")).toEqual([]);
  });

  it("drops a release answer that arrives after the profile reset and a new message opened", async () => {
    const release = deferred<unknown>();
    const store = await queuedStore({ release_send: () => release.promise });
    void store.sendNow();

    store.handleSessionExpired();
    store.openNewComposer();
    release.resolve(released());
    await vi.advanceTimersByTimeAsync(10_000);

    expect(store.showComposer).toBe(true);
    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(callsTo("list_conversations")).toEqual([]);
  });

  it("starts a new message in editing after closing a failed send", async () => {
    const store = await queuedStore({ release_send: () => Promise.reject(new MailApiError("SEAL_INVALID", "No.")) });
    await vi.advanceTimersByTimeAsync(5000);

    store.closeComposer();
    expect(store.showComposer).toBe(false);
    expect(store.openNewComposer()).toBe(true);
    expect(store.composerSend).toEqual({ phase: "editing" });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(callsTo("release_send")).toHaveLength(1);
  });

  it("resumes a reopened queued draft at its server deadline without forcing it", async () => {
    vi.setSystemTime(Date.UTC(2026, 11, 15, 10, 0, 0));
    const stored = { ...sealed, send_after: "2026-12-15 10:00:03" } as DraftItem;
    route({ release_send: () => Promise.resolve(released()), get_conversation: () => liveThread(stored) });
    const store = signedInStore();
    store.selectedThreadId = "THREAD-A";
    store.detailCache = {
      "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [stored] } as ConversationDetail,
    };

    expect(await store.openReplyComposer("THREAD-A")).toBe(true);
    await vi.advanceTimersByTimeAsync(2999);
    expect(callsTo("release_send")).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 }]);
  });

  it("does not seal a draft whose save only reached the offline queue", async () => {
    const enqueueOp = vi.fn().mockResolvedValue(1);
    offline.store = { enqueueOp, saveSnapshot: vi.fn().mockResolvedValue(undefined) };
    route({ upsert_draft: () => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")) });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend(payload);

    expect(enqueueOp).toHaveBeenCalledTimes(1);
    expect(callsTo("seal_and_send")).toEqual([]);
    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(store.showComposer).toBe(true);
  });

  it("ignores Seal while a plain save is running", async () => {
    const save = deferred<DraftItem>();
    route({ upsert_draft: () => save.promise });
    const store = signedInStore();
    store.openNewComposer();

    const plain = store.saveDraft(payload);
    await store.sealAndSend(payload);
    save.resolve(saved);
    await plain;

    expect(callsTo("upsert_draft")).toHaveLength(1);
    expect(callsTo("seal_and_send")).toEqual([]);
    expect(store.composerSend).toEqual({ phase: "editing" });
  });

  it.each([
    ["release", "sendNow"],
    ["release", "due"],
    ["undo", "undoSend"],
  ] as const)("stops for good when the server says the draft moved past the sealed revision (%s via %s)", async (_op, action) => {
    const store = await queuedStore({ release_send: staleRevision, cancel_send: staleRevision });

    if (action === "due") await vi.advanceTimersByTimeAsync(5000);
    else await store[action]();
    const calls = api.callMailApi.mock.calls.length;
    await store.sendNow();
    await store.undoSend();
    await store.sealAndSend(payload);
    await vi.advanceTimersByTimeAsync(60_000);

    expect(store.composerSend).toEqual({
      phase: "stopped",
      message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
    });
    expect(api.callMailApi.mock.calls.length).toBe(calls);
    expect(store.activeDraft).toEqual(sealed);
    store.closeComposer();
    expect(store.showComposer).toBe(false);
  });

  it("never applies an old answer to a reopened draft with the same name, deadline and a newer revision", async () => {
    const oldRelease = deferred<unknown>();
    const resealed = { ...sealed, draft_revision: 6, send_after: "1970-01-01 00:00:05" } as DraftItem;
    const releases = [() => oldRelease.promise, () => Promise.resolve(released(6))];
    const store = await queuedStore({
      release_send: () => releases.shift()?.() ?? Promise.resolve(null),
      get_conversation: () => liveThread(resealed),
    });
    void store.sendNow();

    store.handleSessionExpired();
    store.currentUser = "a@x.example";
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [resealed] } as ConversationDetail };
    expect(await store.openReplyComposer("THREAD-A")).toBe(true);
    oldRelease.resolve(released());
    await vi.advanceTimersByTimeAsync(0);

    expect(store.composerSend).toEqual({ ...queued, revision: 6 });
    expect(store.showComposer).toBe(true);
    await vi.advanceTimersByTimeAsync(5000);
    expect(callsTo("release_send")).toEqual([
      { draft_id: "DR-1", force_immediate: true, expected_draft_revision: 4 },
      { draft_id: "DR-1", force_immediate: false, expected_draft_revision: 6 },
    ]);
    expect(store.showComposer).toBe(false);
  });

  it.each([
    ["without a revision", { ...sealed, draft_revision: undefined }],
    ["for another payload", { ...sealed, sealed_sha256: "sha-2" }],
    ["from a later seal of the same payload", { ...sealed, draft_revision: 6 }],
    ["sealed by another human", { ...sealed, sealed_by: "b@x.example" }],
    ["still editing", saved],
    ["empty", null],
  ])("treats a seal answer %s as unconfirmed and never releases it", async (_label, answer) => {
    route({ upsert_draft: () => Promise.resolve(saved), seal_and_send: () => Promise.resolve(answer) });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend(payload);
    await store.sealAndSend(payload);
    await vi.advanceTimersByTimeAsync(60_000);

    expect(store.composerSend).toMatchObject({ phase: "unconfirmed", save: { draftId: "DR-1", revision: 4, savedRevision: 3 } });
    expect(callsTo("seal_and_send")).toHaveLength(1);
    expect(callsTo("release_send")).toEqual([]);
    expect(store.composerCanClose).toBe(true);
  });

  it("rechecks a lost seal answer by reading the thread, then carries the revision it finds", async () => {
    const listed = { ...sealed, send_after: "1970-01-01 00:00:05" } as DraftItem;
    const reads = [
      () => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")),
      () => Promise.resolve({ ...detailWithDraft("DR-1"), drafts: [listed] }),
    ];
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.reject(new MailApiError("HTTP_502", "Bad gateway")),
      get_conversation: () => reads.shift()?.() ?? Promise.resolve(null),
      release_send: () => Promise.resolve(released()),
    });
    const store = signedInStore();
    store.openNewComposer();
    const save = {
      draftId: "DR-1",
      threadId: "THREAD-A",
      revision: 4,
      savedRevision: 3,
      payloadSha256: "sha-1",
      sealedBy: "a@x.example",
    };

    await store.sealAndSend({ ...payload, thread_id: "THREAD-A" });
    expect(store.composerSend).toEqual({ phase: "unconfirmed", save });
    await store.checkSeal();
    expect(store.composerSend).toEqual({ phase: "unconfirmed", save });
    await store.checkSeal();
    expect(store.composerSend).toEqual(queued);
    expect(store.activeDraft).toEqual(listed);

    await vi.advanceTimersByTimeAsync(5000);
    expect(callsTo("seal_and_send")).toHaveLength(1);
    expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 }]);
  });

  it("stops on a recheck that finds an identical reseal after a cancel, with no timer, undo or send", async () => {
    const resealed = { ...sealed, draft_revision: 6, send_after: "1970-01-01 00:00:05" } as DraftItem;
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.reject(new MailApiError("HTTP_502", "Bad gateway")),
      get_conversation: () => Promise.resolve({ ...detailWithDraft("DR-1"), drafts: [resealed] }),
    });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend({ ...payload, thread_id: "THREAD-A" });
    await store.checkSeal();
    await store.sendNow();
    await store.undoSend();
    await vi.advanceTimersByTimeAsync(60_000);

    expect(store.composerSend).toEqual({
      phase: "stopped",
      message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
    });
    expect(store.activeDraft).toEqual(saved);
    expect(callsTo("release_send")).toEqual([]);
    expect(callsTo("cancel_send")).toEqual([]);
    expect(callsTo("seal_and_send")).toHaveLength(1);
  });

  it.each([
    ["without a revision", { ...saved, draft_revision: undefined }],
    ["without a payload hash", { ...saved, payload_sha256: "" }],
  ])("does not seal a save %s", async (_label, answer) => {
    route({ upsert_draft: () => Promise.resolve(answer) });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend(payload);

    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(callsTo("seal_and_send")).toEqual([]);
  });

  it("returns to editing only when the recheck finds the draft still unsealed at the saved revision", async () => {
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")),
      get_conversation: () => Promise.resolve({ ...detailWithDraft("DR-1"), drafts: [saved] }),
    });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend({ ...payload, thread_id: "THREAD-A" });
    await store.checkSeal();

    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(callsTo("seal_and_send")).toHaveLength(1);
  });

  it.each([{ status: "blocked" }, {}, null])("does not report a send for an unreadable release answer (%o)", async (answer) => {
    const store = await queuedStore({ release_send: () => Promise.resolve(answer) });

    await store.sendNow();

    expect(store.composerSend).toEqual({
      phase: "failed",
      draftId: "DR-1",
      revision: 4,
      message: "Couldn't confirm the send. Check your connection, then choose Send now.",
    });
    expect(store.showComposer).toBe(true);
  });

  it("does not seal on a server that ignores the sealed revision, and keeps the saved draft open", async () => {
    const { supports_send_revision: _omitted, ...legacySave } = saved;
    route({ upsert_draft: () => Promise.resolve(legacySave) });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend(payload);
    expect(store.toast?.message).toBe(
      "The mail server needs an update before this app can send with Undo. Your draft is saved.",
    );
    await vi.advanceTimersByTimeAsync(60_000);

    expect(callsTo("seal_and_send")).toEqual([]);
    expect(callsTo("release_send")).toEqual([]);
    expect(store.composerSend).toEqual({ phase: "editing" });
    expect(store.activeDraft).toEqual(legacySave);
    expect(store.showComposer).toBe(true);
  });

  describe("reopening a queued draft", () => {
    const stored = { ...sealed, send_after: "1970-01-01 00:00:05" } as DraftItem;

    async function reopen(
      liveRead: Handler,
      cached: DraftItem = stored,
      handlers: Record<string, Handler> = {},
    ): Promise<ReturnType<typeof useMailStore>> {
      route({ get_conversation: liveRead, release_send: () => Promise.resolve(released()), ...handlers });
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [cached] } as ConversationDetail };
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);
      await vi.advanceTimersByTimeAsync(0);
      return store;
    }

    it("never sends from a cached copy whose live thread comes from an older server", async () => {
      const { supports_send_revision: _omitted, ...legacy } = stored;
      const store = await reopen(() => liveThread(legacy));
      await store.sendNow();
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toEqual({
        phase: "stopped",
        message: "The mail server needs an update before this app can send with Undo. Your draft is saved.",
      });
      expect(callsTo("release_send")).toEqual([]);
    });

    it("waits for a live read before arming the timer, and offers Check status when it fails", async () => {
      const reads = [() => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")), () => liveThread(stored)];
      const store = await reopen(() => reads.shift()?.() ?? Promise.resolve(null));
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toMatchObject({ phase: "unconfirmed", save: { draftId: "DR-1", revision: 4, savedRevision: null } });
      expect(callsTo("release_send")).toEqual([]);
      await store.checkSeal();
      expect(store.composerSend).toMatchObject({ phase: "queued", revision: 4 });
      await vi.advanceTimersByTimeAsync(0);
      expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: false, expected_draft_revision: 4 }]);
    });

    it("stops on a stale cache, then reopens only from a live load that shows the newer seal", async () => {
      const resealed = { ...sealed, draft_revision: 6, send_after: "1970-01-01 00:00:05" } as DraftItem;
      const store = await reopen(() => liveThread(resealed));
      expect(store.composerSend).toEqual({
        phase: "stopped",
        message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
      });

      store.closeComposer();
      const reads = callsTo("get_conversation").length;
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);
      await vi.advanceTimersByTimeAsync(0);

      expect(callsTo("get_conversation").length).toBe(reads + 2);
      expect(store.activeDraft).toEqual(resealed);
      expect(store.composerSend).toMatchObject({ phase: "queued", revision: 6 });
      await vi.advanceTimersByTimeAsync(5000);
      expect(callsTo("release_send")).toEqual([{ draft_id: "DR-1", force_immediate: false, expected_draft_revision: 6 }]);
    });

    it("allows Undo on a seal an older server queued at revision 1, once the updated server confirms it", async () => {
      const { supports_send_revision: _omitted, ...legacy } = { ...stored, draft_revision: 1 };
      const store = await reopen(() => liveThread({ ...legacy, supports_send_revision: true }), legacy as DraftItem, {
        cancel_send: () => Promise.resolve({ ...saved, draft_revision: 2 }),
      });
      expect(store.composerSend).toEqual({ ...queued, revision: 1 });

      await store.undoSend();
      await vi.advanceTimersByTimeAsync(60_000);

      expect(callsTo("cancel_send")).toEqual([{ draft_id: "DR-1", expected_draft_revision: 1 }]);
      expect(callsTo("release_send")).toEqual([]);
      expect(store.composerSend).toEqual({ phase: "editing" });
    });

    it("stops a reopened seal whose live draft is back in editing instead of treating it as unsealed", async () => {
      const store = await reopen(() => liveThread({ ...saved, draft_revision: 3 }));

      expect(store.composerSend).toEqual({
        phase: "stopped",
        message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
      });
    });

    it("refuses an offline reopen after a send stopped, rather than editing a cached copy", async () => {
      const store = await reopen(() => liveThread({ ...stored, draft_revision: 6 }));
      store.closeComposer();
      route({ get_conversation: () => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")) });

      expect(await store.openReplyComposer("THREAD-A")).toBe(false);
      expect(store.showComposer).toBe(false);
      expect(store.toast?.message).toBe("Reconnect to open this message. Its saved copy may be out of date.");
    });
  });

  it.each([null, {}, { ...detailWithDraft("DR-1"), drafts: null }])(
    "keeps Check status available when the thread answer has no drafts list (%o)",
    async (answer) => {
      const reads = [() => Promise.resolve(answer), () => liveThread({ ...sealed, send_after: "1970-01-01 00:00:05" })];
      route({
        upsert_draft: () => Promise.resolve(saved),
        seal_and_send: () => Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")),
        get_conversation: () => reads.shift()?.() ?? Promise.resolve(null),
      });
      const store = signedInStore();
      store.openNewComposer();
      await store.sealAndSend({ ...payload, thread_id: "THREAD-A" });

      await store.checkSeal();
      expect(store.composerSend).toMatchObject({ phase: "unconfirmed" });
      await store.checkSeal();
      expect(store.composerSend).toEqual(queued);
    },
  );

  it.each([
    ["without a draft", { status: "sent" }],
    ["for another draft", { ...released(), draft: { ...released().draft, name: "DR-2" } }],
    ["for a later seal", released(6)],
    ["already sent by a later seal", released(6, "already_sent")],
    ["still queued", { status: "sent", draft: sealed }],
  ])("does not report a send for a release answer %s", async (_label, answer) => {
    const store = await queuedStore({ release_send: () => Promise.resolve(answer) });

    await store.sendNow();

    expect(store.composerSend).toEqual({
      phase: "failed",
      draftId: "DR-1",
      revision: 4,
      message: "Couldn't confirm the send. Check your connection, then choose Send now.",
    });
    expect(store.showComposer).toBe(true);
    expect(store.activeDraft).toEqual(sealed);
  });

  it.each([
    ["still queued", sealed],
    ["at the sealed revision", { ...saved, draft_revision: 4 }],
    ["more than one change later", { ...saved, draft_revision: 7 }],
    ["blocked instead of editing", { ...saved, draft_state: "stale", draft_revision: 5 }],
  ])("does not report an undo for a cancel answer %s", async (_label, answer) => {
    const store = await queuedStore({ cancel_send: () => Promise.resolve(answer) });

    await store.undoSend();

    expect(store.composerSend).toEqual({
      phase: "failed",
      draftId: "DR-1",
      revision: 4,
      message: "Couldn't confirm the undo. The message may still send.",
    });
    expect(store.activeDraft).toEqual(sealed);
  });

  it("fences the seal to the saved revision and stops, without reopening for editing, when another save landed first", async () => {
    route({ upsert_draft: () => Promise.resolve(saved), seal_and_send: staleRevision });
    const store = signedInStore();
    store.openNewComposer();

    await store.sealAndSend(payload);
    await store.sealAndSend(payload);
    await vi.advanceTimersByTimeAsync(60_000);

    expect(callsTo("seal_and_send")).toEqual([
      { draft_id: "DR-1", undo_window_seconds: 5, expected_payload_sha256: "sha-1", expected_draft_revision: 3 },
    ]);
    expect(callsTo("upsert_draft")).toHaveLength(1);
    expect(store.composerSend).toEqual({
      phase: "stopped",
      message: "This message changed after you sealed it. Close and reopen it to see where it stands.",
    });
    expect(store.composerCanClose).toBe(true);
  });

  const waitingDraft = { ...sealed, send_after: "1970-01-01 00:00:05" } as DraftItem;
  it.each([
    ["to Send now", "sendNow", waitingDraft],
    ["without a draft", "due", undefined],
    ["for another draft", "due", { ...waitingDraft, name: "DR-2" }],
    ["at another revision", "due", { ...waitingDraft, draft_revision: 6 }],
    ["no longer queued", "due", { ...waitingDraft, draft_state: "editing" }],
    ["sealed by another human", "due", { ...waitingDraft, sealed_by: "b@x.example" }],
    ["without a readable deadline", "due", { ...waitingDraft, send_after: "soon" }],
  ] as const)("stops instead of waiting again on a waiting answer %s", async (_label, action, draft) => {
    const store = await queuedStore({ release_send: () => Promise.resolve({ status: "waiting_undo_window", draft }) });

    if (action === "due") await vi.advanceTimersByTimeAsync(5000);
    else await store.sendNow();
    await vi.advanceTimersByTimeAsync(60_000);

    expect(store.composerSend).toEqual({
      phase: "stopped",
      message: "Couldn't read this message's send state. Close and reopen it.",
    });
    expect(callsTo("release_send")).toHaveLength(1);
    expect(store.composerCanClose).toBe(true);
  });

  it("opens Reply after a send only from a live load, even while the post-send refresh is pending", async () => {
    const refresh = deferred<unknown>();
    route({
      upsert_draft: () => Promise.resolve(saved),
      seal_and_send: () => Promise.resolve(sealed),
      release_send: () => Promise.resolve(released()),
      list_conversations: () => refresh.promise,
      get_conversation: () => liveThread(),
    });
    const store = signedInStore();
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [saved] } as ConversationDetail };
    expect(await store.openReplyComposer("THREAD-A")).toBe(true);
    await store.sealAndSend({ ...payload, thread_id: "THREAD-A" });

    const sending = store.sendNow();
    await vi.waitFor(() => expect(callsTo("list_conversations")).toHaveLength(1));
    expect(store.showComposer).toBe(false);
    const reads = callsTo("get_conversation").length;

    expect(await store.openReplyComposer("THREAD-A")).toBe(true);
    expect(callsTo("get_conversation")).toHaveLength(reads + 1);
    expect(store.activeDraft).toBeNull();
    expect(store.composerSend).toEqual({ phase: "editing" });

    refresh.resolve({ conversations: [], total: 0, latest_seq: 0 });
    await sending;
  });

  describe("after Undo send", () => {
    const restored = { ...saved, draft_revision: 5 } as DraftItem;
    const queuedLive = { ...sealed, send_after: "1970-01-01 00:00:05" } as DraftItem;

    // A refresh that read the thread while the seal stood answers only after Undo succeeded.
    async function undoneWithLateRefresh(): Promise<{
      store: ReturnType<typeof useMailStore>;
      late: ReturnType<typeof deferred<unknown>>;
      refresh: Promise<unknown>;
    }> {
      const late = deferred<unknown>();
      const reads = [() => liveThread(saved), () => late.promise];
      route({
        upsert_draft: () => Promise.resolve(saved),
        seal_and_send: () => Promise.resolve(sealed),
        cancel_send: () => Promise.resolve(restored),
        get_conversation: () => reads.shift()?.() ?? liveThread(restored),
      });
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [saved] } as ConversationDetail };
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);
      await store.sealAndSend({ ...payload, thread_id: "THREAD-A", draft_id: "DR-1" });
      expect(store.composerSend).toEqual(queued);
      const refresh = store.selectThread("THREAD-A", undefined, false);
      await store.undoSend();
      store.closeComposer();
      return { store, late, refresh };
    }

    it.each(["before", "after"])(
      "reopens the restored draft for editing when a refresh from before Undo lands %s Reply",
      async (order) => {
        const { store, late, refresh } = await undoneWithLateRefresh();
        let reply: Promise<boolean>;
        if (order === "before") {
          late.resolve({ ...detailWithDraft("DR-1"), drafts: [queuedLive] });
          await refresh;
          reply = store.openReplyComposer("THREAD-A");
        } else {
          reply = store.openReplyComposer("THREAD-A");
          late.resolve({ ...detailWithDraft("DR-1"), drafts: [queuedLive] });
        }
        expect(await reply).toBe(true);
        await vi.advanceTimersByTimeAsync(60_000);

        expect(store.composerSend).toEqual({ phase: "editing" });
        expect(store.activeDraft).toEqual(restored);
        expect(store.detailCache["THREAD-A"]?.drafts).toEqual([restored]);
        expect(callsTo("release_send")).toEqual([]);
      },
    );

    it.each(["snapshot", "selected detail", "pending merge"] as const)(
      "keeps the restored draft when a SQLite reload read the %s before Undo and returns after it",
      async (source) => {
        const stale = { ...detailWithDraft("DR-1"), drafts: [queuedLive] } as ConversationDetail;
        const snapshot = deferred<unknown>();
        const detail = deferred<unknown>();
        const merge = deferred<unknown>();
        let holdMerge = false;
        const mergeSavedDraft = vi.fn((_s: string, _u: string, _t: string, draft: DraftItem) =>
          holdMerge ? merge.promise : Promise.resolve({ ...stale, drafts: [draft] }),
        );
        offline.store = {
          loadSnapshot: vi.fn(() => snapshot.promise),
          // A failed read answers null, so only the snapshot can import the sealed copy.
          getDetail: vi.fn(() => (source === "selected detail" ? detail.promise : Promise.resolve(null))),
          saveDetail: vi.fn().mockResolvedValue(undefined),
          mergeSavedDraft,
        };
        route({
          upsert_draft: () => Promise.resolve(saved),
          seal_and_send: () => Promise.resolve(sealed),
          cancel_send: () => Promise.resolve(restored),
          get_conversation: () => liveThread(restored),
        });
        const store = signedInStore();
        store.selectedThreadId = "THREAD-A";
        store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [saved] } as ConversationDetail };
        expect(await store.openReplyComposer("THREAD-A")).toBe(true);
        await store.sealAndSend({ ...payload, thread_id: "THREAD-A", draft_id: "DR-1" });
        expect(store.composerSend).toEqual(queued);
        mergeSavedDraft.mockClear();
        holdMerge = source === "pending merge";

        let reload: Promise<void>;
        if (source === "pending merge") {
          const undo = store.undoSend();
          await vi.advanceTimersByTimeAsync(0);
          expect(mergeSavedDraft).toHaveBeenCalled();
          reload = store.reloadFromSqlite();
          merge.resolve({ ...stale, drafts: [restored] });
          await undo;
        } else {
          reload = store.reloadFromSqlite();
          if (source === "selected detail") {
            snapshot.resolve(offlineSnapshot({}));
            await vi.advanceTimersByTimeAsync(0);
            expect(offline.store.getDetail).toHaveBeenCalled();
          }
          await store.undoSend();
        }
        store.closeComposer();
        snapshot.resolve(offlineSnapshot({ "THREAD-A": stale }));
        detail.resolve(stale);
        await reload;

        expect(await store.openReplyComposer("THREAD-A")).toBe(true);
        await vi.advanceTimersByTimeAsync(60_000);
        expect(store.composerSend).toEqual({ phase: "editing" });
        expect(store.activeDraft).toEqual(restored);
        expect(store.detailCache["THREAD-A"]?.drafts).toEqual([restored]);
        expect(callsTo("release_send")).toEqual([]);
      },
    );

    it.each(["rejects", "keeps the queued revision"] as const)(
      "keeps the restored draft over SQLite's seal when the Undo merge %s, through this and the next reload",
      async (outcome) => {
        const stale = { ...detailWithDraft("DR-1"), drafts: [queuedLive] } as ConversationDetail;
        const merge = deferred<unknown>();
        const mergeSavedDraft = vi.fn((_s: string, _u: string, _t: string, draft: DraftItem): Promise<unknown> =>
          Promise.resolve({ ...stale, drafts: [draft] }),
        );
        offline.store = {
          loadSnapshot: vi.fn().mockResolvedValue(offlineSnapshot({ "THREAD-A": stale })),
          getDetail: vi.fn().mockResolvedValue(stale),
          saveDetail: vi.fn().mockResolvedValue(undefined),
          mergeSavedDraft,
        };
        route({
          upsert_draft: () => Promise.resolve(saved),
          seal_and_send: () => Promise.resolve(sealed),
          cancel_send: () => Promise.resolve(restored),
          get_conversation: () => liveThread(restored),
        });
        const store = signedInStore();
        store.selectedThreadId = "THREAD-A";
        store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [saved] } as ConversationDetail };
        expect(await store.openReplyComposer("THREAD-A")).toBe(true);
        await store.sealAndSend({ ...payload, thread_id: "THREAD-A", draft_id: "DR-1" });
        expect(store.composerSend).toEqual(queued);
        mergeSavedDraft.mockClear().mockReturnValue(merge.promise);

        const undo = store.undoSend();
        await vi.advanceTimersByTimeAsync(0);
        expect(mergeSavedDraft).toHaveBeenCalled();
        const reload = store.reloadFromSqlite();
        if (outcome === "rejects") merge.reject(new Error("disk full"));
        else merge.resolve(stale);
        await undo;
        store.closeComposer();
        await reload;

        for (const pass of ["during merge", "next reload"]) {
          if (pass === "next reload") {
            store.closeComposer();
            await store.reloadFromSqlite();
          }
          expect(store.detailCache["THREAD-A"]?.drafts, pass).toEqual([restored]);
          expect(await store.openReplyComposer("THREAD-A")).toBe(true);
          await vi.advanceTimersByTimeAsync(60_000);
          expect(store.composerSend, pass).toEqual({ phase: "editing" });
          expect(store.activeDraft, pass).toEqual(restored);
        }
        expect(callsTo("release_send")).toEqual([]);
      },
    );

    it("drops a draft SQLite no longer holds, even when memory has a newer revision", async () => {
      const without = { ...detailWithDraft("DR-1"), drafts: [] } as ConversationDetail;
      offline.store = {
        loadSnapshot: vi.fn().mockResolvedValue(offlineSnapshot({ "THREAD-A": without })),
        getDetail: vi.fn().mockResolvedValue(without),
      };
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [restored] } as ConversationDetail };

      await store.reloadFromSqlite();

      expect(store.detailCache["THREAD-A"]).toEqual(without);
    });

    it("still imports a synced SQLite change when nothing newer was written locally", async () => {
      const synced = { ...detailWithDraft("DR-1"), drafts: [restored] } as ConversationDetail;
      offline.store = {
        loadSnapshot: vi
          .fn()
          .mockResolvedValue(offlineSnapshot({ "THREAD-A": synced, "THREAD-B": withEntity("THREAD-B", "ISS-1") })),
        getDetail: vi.fn().mockResolvedValue(synced),
      };
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [saved] } as ConversationDetail };

      await store.reloadFromSqlite();

      expect(store.detailCache["THREAD-A"]).toEqual(synced);
      expect(store.detailCache["THREAD-B"]).toEqual(withEntity("THREAD-B", "ISS-1"));
    });

    it("writes the restored draft over the sealed one in SQLite and reopens it offline", async () => {
      const sqlite = new Map<string, ConversationDetail>([
        ["THREAD-A", { ...detailWithDraft("DR-1"), drafts: [queuedLive] } as ConversationDetail],
      ]);
      tauri.invoke.mockReset().mockImplementation((cmd: string, args: { threadId: string; draft: DraftItem }) => {
        const stored = sqlite.get(args.threadId);
        if (cmd === "offline_get_detail") return Promise.resolve(stored ?? null);
        if (cmd !== "offline_merge_saved_draft" || !stored) return Promise.resolve(null);
        const known = stored.drafts.find((d) => d.name === args.draft.name);
        if (known && known.draft_revision >= args.draft.draft_revision) return Promise.resolve(stored);
        const merged = { ...stored, drafts: [args.draft] };
        sqlite.set(args.threadId, merged);
        return Promise.resolve(merged);
      });
      offline.store = { ...createTauriPlatformBridge().offlineStore } as unknown as typeof offline.store;
      const { late } = await undoneWithLateRefresh();
      late.resolve({ ...detailWithDraft("DR-1"), drafts: [queuedLive] });
      await vi.advanceTimersByTimeAsync(0);
      expect(sqlite.get("THREAD-A")?.drafts).toEqual([restored]);

      setActivePinia(createPinia());
      api.callMailApi.mockReset().mockRejectedValue(new MailApiError("NETWORK_ERROR", "Offline"));
      const reopened = signedInStore();
      expect(await reopened.openReplyComposer("THREAD-A")).toBe(true);
      expect(reopened.activeDraft).toEqual(restored);
      expect(reopened.composerSend).toEqual({ phase: "editing" });
    });
  });

  describe("a seal by another user", () => {
    const foreign = { ...sealed, sealed_by: "b@x.example", send_after: "1970-01-01 00:00:05" } as DraftItem;
    const FOREIGN = { phase: "stopped", message: "Only the person who sealed this message can undo or send it." };

    it("stops on reopen, with no timer, Undo, Send now or Check status reaching the server", async () => {
      route({ get_conversation: () => liveThread(foreign) });
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [foreign] } as ConversationDetail };
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);

      await store.sendNow();
      await store.undoSend();
      await store.checkSeal();
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toEqual(FOREIGN);
      expect(callsTo("release_send")).toEqual([]);
      expect(callsTo("cancel_send")).toEqual([]);
      expect(store.composerCanClose).toBe(true);
    });

    it("stops a reopened own seal whose live thread shows it sealed by another user", async () => {
      route({ get_conversation: () => liveThread(foreign) });
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [{ ...foreign, sealed_by: "a@x.example" }] } as ConversationDetail };
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toMatchObject({ phase: "stopped" });
      expect(callsTo("release_send")).toEqual([]);
    });

    it("stops a queued send when the signed-in user changes, so its timer never releases it", async () => {
      const store = await queuedStore({ release_send: () => Promise.resolve(released()) });

      store.currentUser = "b@x.example";
      await store.sendNow();
      await store.undoSend();
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toEqual({
        phase: "stopped",
        message: "You're signed in as someone else now. Close this message.",
      });
      expect(callsTo("release_send")).toEqual([]);
      expect(callsTo("cancel_send")).toEqual([]);
    });

    it("drops a live seal check that answers after the signed-in user changed", async () => {
      const read = deferred<unknown>();
      route({ get_conversation: () => read.promise });
      const store = signedInStore();
      store.selectedThreadId = "THREAD-A";
      store.detailCache = { "THREAD-A": { ...detailWithDraft("DR-1"), drafts: [{ ...foreign, sealed_by: "a@x.example" }] } as ConversationDetail };
      expect(await store.openReplyComposer("THREAD-A")).toBe(true);
      expect(store.composerSend).toMatchObject({ phase: "checking" });

      store.currentUser = "b@x.example";
      read.resolve({ ...detailWithDraft("DR-1"), drafts: [{ ...foreign, sealed_by: "a@x.example" }] });
      await vi.advanceTimersByTimeAsync(60_000);

      expect(store.composerSend).toMatchObject({ phase: "stopped" });
      expect(callsTo("release_send")).toEqual([]);
    });
  });
});
