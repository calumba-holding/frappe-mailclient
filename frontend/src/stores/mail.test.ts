import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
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
        expect.objectContaining({ op_name: "upsert_draft", params: payload }),
      );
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
        expect.objectContaining({ op_name: "upsert_draft", params: payload }),
      );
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
      expect(enqueueOp).toHaveBeenCalledTimes(2);
    });
  });
});
