import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationRow } from "@/client/types";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

function ok(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

const detail = { thread: { thread_id: "work" }, context_lens: { linked_entities: [] }, comments: [{ content: "Hi" }] };

function desktop() {
  const bridge = createTauriPlatformBridge();
  if (!bridge.offlineStore) throw new Error("Missing SQLite bridge");
  const enqueue = vi.spyOn(bridge.offlineStore, "enqueueOp").mockResolvedValue(1);
  vi.spyOn(bridge.offlineStore, "saveSnapshot").mockResolvedValue(undefined);
  vi.spyOn(platform, "getPlatform").mockReturnValue(bridge);
  const store = useMailStore(createPinia());
  store.serverUrl = "https://mail.example.org";
  store.currentUser = "alice@example.org";
  return { store, http: vi.spyOn(bridge, "httpFetch"), enqueue };
}

afterEach(() => vi.restoreAllMocks());

it.each(["comment", "link", "verb"])("refreshes the %s target without moving the reader", async (action) => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(platform.getPlatform(), "httpFetch").mockResolvedValueOnce(ok({})).mockResolvedValue(ok(detail));
  store.selectedThreadId = "work";
  const request = action === "comment" ? store.addComment("work", "Hi")
    : action === "link" ? store.linkDocType("work", "Note", "N")
    : store.executeVerb("work", { verb: "add_note", label: "Note", doctype: "Note", docname: "N", expected_modified: "v1" });
  store.selectedThreadId = "other";
  const result = await request;
  if (action === "comment") expect(result).toBe(true);
  expect(store.selectedThreadId).toBe("other");
  expect(store.detailCache.work?.comments[0]?.content).toBe("Hi");
  expect(http.mock.calls[1]?.[0].url).toContain("thread_id=work");
  store.dismissToast();
});

it("reports a proposed link without claiming it was applied", async () => {
  const store = useMailStore(createPinia());
  vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockResolvedValueOnce(ok({ status: "proposed" }))
    .mockResolvedValueOnce(ok([{ name: "P" }]));
  await store.linkDocType("work", "Note", "N", "webmcp");
  expect(store.proposals[0]?.name).toBe("P");
  expect(store.toast?.message).toContain("proposed");
  expect(store.selectedThreadId).toBeNull();
  store.dismissToast();
});

it("refreshes the decided proposal's thread without selecting an unread conversation", async () => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(platform.getPlatform(), "httpFetch").mockImplementation(async (request) => {
    const op = request.url.split("?")[0]?.split(".").at(-1);
    if (op === "decide_proposal") return ok({ proposal: { thread_id: "work" } });
    if (op === "list_conversations") return ok({ latest_seq: 1, conversations: [{ thread_id: "other", folder_state: "inbox", seen: false }] });
    if (op === "get_conversation") return ok(detail);
    return ok([]);
  });
  await store.decideProposal("P", "accept");
  expect(store.selectedThreadId).toBeNull();
  expect(store.detailCache.work?.thread.thread_id).toBe("work");
  expect(http.mock.calls.filter(([req]) => req.method === "POST")).toHaveLength(1);
  expect(http.mock.calls.filter(([req]) => req.url.includes(".list_proposals"))).toHaveLength(1);
  store.dismissToast();
});

it("preserves confirmed notes when a proposal refresh fails", async () => {
  const { store, http, enqueue } = desktop();
  http.mockResolvedValueOnce(ok({ status: "proposed" })).mockRejectedValueOnce(new Error("Offline"));
  expect(await store.addComment("work", "Hi")).toBe(true);
  expect(store.toast?.message).toContain("proposed");
  expect(enqueue).not.toHaveBeenCalled();
  store.dismissToast();
});

it("queues an offline note once and reports it as saved", async () => {
  const { store, http, enqueue } = desktop();
  http.mockRejectedValueOnce(new Error("Offline"));
  expect(await store.addComment("work", "Hi", ["bob@example.org"])).toBe(true);
  expect(enqueue).toHaveBeenCalledTimes(1);
  expect(enqueue.mock.calls[0]?.[2].params).toMatchObject({ mentions: ["bob@example.org"] });
  store.dismissToast();
});

it("returns false for a rejected note", async () => {
  const store = useMailStore(createPinia());
  vi.spyOn(platform.getPlatform(), "httpFetch").mockRejectedValueOnce(new Error("Refused"));
  expect(await store.addComment("work", "Hi")).toBe(false);
  expect(store.toast?.tone).toBe("error");
  store.dismissToast();
});

it("does not queue a disconnected note in another profile", async () => {
  const { store, http, enqueue } = desktop();
  http.mockRejectedValueOnce(new Error("Offline"));
  const request = store.addComment("work", "Hi");
  store.currentUser = "other@example.org";
  expect(await request).toBe(false);
  expect(enqueue).not.toHaveBeenCalled();
});

it("discards a late neighbor prefetch after the same user signs in again", async () => {
  const bridge = { ...platform.getPlatform(), kind: "desktop" as const };
  vi.spyOn(platform, "getPlatform").mockReturnValue(bridge);
  const store = useMailStore(createPinia());
  store.currentUser = "alice@example.org";
  store.conversations = ["work", "other"].map((thread_id) => ({ thread_id, folder_state: "inbox" } as ConversationRow));
  let finish!: (value: ReturnType<typeof ok>) => void;
  const late = new Promise<ReturnType<typeof ok>>((resolve) => { finish = resolve; });
  const http = vi.spyOn(bridge, "httpFetch").mockResolvedValueOnce(ok(detail)).mockReturnValueOnce(late);
  await store.selectThread("work", undefined, false);
  expect(http).toHaveBeenCalledTimes(2);
  store.handleSessionExpired();
  store.currentUser = "alice@example.org";
  finish(ok({ ...detail, thread: { thread_id: "other" } }));
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
  expect(store.detailCache.other).toBeUndefined();
  store.dismissToast();
});
