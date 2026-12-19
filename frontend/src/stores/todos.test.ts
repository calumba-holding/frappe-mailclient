import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import { useMailStore } from "./mail";

const assignment = {
  thread_id: "work", description: "Follow up", allocated_to: "bob@example.org", priority: "Medium",
} as const;
const todo = { ...assignment, name: "task", status: "Open" };

function ok(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

function desktop() {
  const bridge = createTauriPlatformBridge();
  if (!bridge.offlineStore) throw new Error("Missing SQLite bridge");
  const enqueue = vi.spyOn(bridge.offlineStore, "enqueueOp").mockResolvedValue(1);
  vi.spyOn(bridge.offlineStore, "saveSnapshot").mockResolvedValue(undefined);
  vi.spyOn(platform, "getPlatform").mockReturnValue(bridge);
  const http = vi.spyOn(bridge, "httpFetch");
  const store = useMailStore(createPinia());
  store.serverUrl = "https://mail.example.org";
  store.currentUser = "alice@example.org";
  return { store, http, enqueue };
}

afterEach(() => vi.restoreAllMocks());

it.each([todo, { status: "proposed" }])("keeps a confirmed %o out of the outbox when a refresh fails", async (result) => {
  const { store, http, enqueue } = desktop();
  http.mockResolvedValueOnce(ok(result)).mockRejectedValue(new Error("Disconnected"));
  await store.createTodo(assignment);
  expect(enqueue).not.toHaveBeenCalled();
  expect(store.toast?.tone).toBe("amber");
  expect(store.todos.some((item) => item.name.startsWith("pending:"))).toBe(false);
  store.dismissToast();
});

it("still queues a disconnected assignment once, with its offline placeholder", async () => {
  const { store, http, enqueue } = desktop();
  http.mockRejectedValue(new Error("Disconnected"));
  await store.createTodo(assignment);
  expect(enqueue).toHaveBeenCalledTimes(1);
  expect(store.todos[0]?.name).toBe("pending:" + enqueue.mock.calls[0]?.[2].op_id);
  store.dismissToast();
});

it("does not enqueue the previous profile's assignment under the new user", async () => {
  const { store, http, enqueue } = desktop();
  http.mockRejectedValue(new Error("Disconnected"));
  const save = store.createTodo(assignment);
  store.currentUser = "other@example.org";
  await save;
  expect(enqueue).not.toHaveBeenCalled();
  expect(store.todos).toEqual([]);
  expect(store.toast).toBeNull();
});

it("refreshes the assigned conversation without switching back after navigation", async () => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockResolvedValueOnce(ok(todo))
    .mockResolvedValueOnce(ok([todo]))
    .mockResolvedValueOnce(ok({ thread: { thread_id: "work" }, context_lens: { linked_entities: [] }, todos: [todo] }));
  store.selectedThreadId = "work";
  const save = store.createTodo(assignment);
  store.selectedThreadId = "personal";
  await save;
  expect(store.selectedThreadId).toBe("personal");
  expect(http.mock.calls.filter(([req]) => req.method === "POST")).toHaveLength(1);
  expect(store.detailCache.work?.todos).toEqual([todo]);
  store.dismissToast();
});

it("ignores a stale task list delivered after a more recent close", async () => {
  const store = useMailStore(createPinia());
  let release!: () => void;
  let started!: () => void;
  const delayed = new Promise<void>((done) => { release = done; });
  const pending = new Promise<void>((done) => { started = done; });
  const closed = { ...todo, status: "Closed" };
  vi.spyOn(platform.getPlatform(), "httpFetch")
    .mockResolvedValueOnce(ok(todo))
    .mockImplementationOnce(async () => { started(); await delayed; return ok([todo]); })
    .mockResolvedValueOnce(ok(closed))
    .mockResolvedValueOnce(ok([closed]))
    .mockResolvedValue(ok({ thread: { thread_id: "work" }, context_lens: { linked_entities: [] }, todos: [closed] }));
  const older = store.updateTodoStatus("task", "Open");
  await pending;
  await store.updateTodoStatus("task", "Closed");
  release();
  await older;
  expect(store.todos).toEqual([closed]);
  expect(store.toast?.message).toContain("Closed");
  store.dismissToast();
});

it("keeps a closed task when an older mailbox refresh completes", async () => {
  const store = useMailStore(createPinia());
  const closed = { ...todo, status: "Closed" };
  let release!: () => void;
  let started!: () => void;
  const delayed = new Promise<void>((done) => { release = done; });
  const pending = new Promise<void>((done) => { started = done; });
  let lists = 0;
  vi.spyOn(platform.getPlatform(), "httpFetch").mockImplementation(async (request) => {
    const operation = request.url.split("?")[0]?.split(".").at(-1);
    if (operation === "list_todos") {
      if (++lists > 1) return ok([closed]);
      started();
      await delayed;
      return ok([todo]);
    }
    if (operation === "update_todo") return ok(closed);
    if (operation === "list_conversations") return ok({ conversations: [], latest_seq: 0 });
    if (operation === "get_conversation") {
      return ok({ thread: { thread_id: "work" }, context_lens: { linked_entities: [] }, todos: [closed] });
    }
    return ok([]);
  });
  const older = store.bootstrap();
  await pending;
  await store.updateTodoStatus("task", "Closed");
  release();
  await older;
  expect(store.todos).toEqual([closed]);
  expect(store.openTodoCount).toBe(0);
  store.dismissToast();
});
