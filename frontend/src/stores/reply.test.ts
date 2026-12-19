import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import * as platform from "@/platform";
import { useMailStore } from "./mail";

function detail(revision: number) {
  const data = {
    thread: { thread_id: "work" },
    context_lens: { linked_entities: [] },
    drafts: [{ name: "D", draft_state: "editing", draft_revision: revision }],
  };
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

afterEach(() => vi.restoreAllMocks());

it("opens a cold human reply on the latest pending revision and keeps it stable during editing", async () => {
  const store = useMailStore(createPinia());
  store.selectedThreadId = "work";
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockResolvedValueOnce(detail(1))
    .mockImplementationOnce(async () => { await pending; return detail(2); })
    .mockResolvedValue(detail(3));

  const open = store.openReplyComposer();
  const refresh = store.selectThread("work", undefined, false);
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
  expect(store.showComposer).toBe(false);
  release();
  await refresh;
  expect(await open).toBe(true);
  expect(store.activeDraft?.draft_revision).toBe(2);

  await store.selectThread("work", undefined, false);
  expect(store.detailCache.work?.drafts[0]?.draft_revision).toBe(3);
  expect(store.activeDraft?.draft_revision).toBe(2);
});

it("does not retry the old thread under another profile when a pending load fails", async () => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(platform.getPlatform(), "httpFetch").mockResolvedValue(detail(1));
  const refresh = store.selectThread("work", undefined, false);
  const open = store.openReplyComposer();
  store.currentUser = "other@example.org";
  expect(await refresh).toBe("failed");
  expect(await open).toBe(false);
  expect(store.showComposer).toBe(false);
  expect(http).toHaveBeenCalledTimes(1);
});

it("does not reopen the previous conversation after its pending refresh fails", async () => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockRejectedValueOnce(new Error("Unavailable"))
    .mockResolvedValue(detail(1));
  const refresh = store.selectThread("work", undefined, false);
  const open = store.openReplyComposer();
  store.selectedThreadId = null;
  expect(await refresh).toBe("failed");
  expect(await open).toBe(false);
  expect(store.selectedThreadId).toBeNull();
  expect(http).toHaveBeenCalledTimes(1);
  store.dismissToast();
});

function desktopStore() {
  const http = vi.fn().mockResolvedValue(detail(1));
  vi.spyOn(platform, "getPlatform").mockReturnValue({ ...platform.getPlatform(), kind: "desktop", httpFetch: http });
  const store = useMailStore(createPinia());
  store.currentUser = "first@example.org";
  return { store, http };
}

it("drops a pending reply when the same user signs back in after a reset", async () => {
  const { store } = desktopStore();
  const open = store.openReplyComposer("work");
  store.handleSessionExpired();
  store.currentUser = "first@example.org";
  expect(await open).toBe(false);
  expect(store.showComposer).toBe(false);
  expect(store.detailCache.work).toBeUndefined();
  store.dismissToast();
});

it("loads a cold reply without waiting on the previous session's pending request", async () => {
  const { store, http } = desktopStore();
  const previous = store.selectThread("work", undefined, false);
  store.handleSessionExpired();
  store.currentUser = "other@example.org";
  store.selectedThreadId = "work";
  const open = store.openReplyComposer();
  expect(http).toHaveBeenCalledTimes(2);
  expect(await previous).toBe("failed");
  expect(await open).toBe(true);
  expect(store.activeDraft?.name).toBe("D");
  store.dismissToast();
});
