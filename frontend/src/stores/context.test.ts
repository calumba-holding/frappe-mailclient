import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function response(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

function detail(id: string) {
  return response({
    thread: { thread_id: id },
    context_lens: { linked_entities: [{ doctype: "Note", name: id, modified: "v1" }] },
  });
}

afterEach(() => vi.restoreAllMocks());

it.each(["success", "failure"])("ignores a late action %s after changing conversations", async (outcome) => {
  const store = useMailStore(createPinia());
  let finish!: (value: ReturnType<typeof response>) => void;
  const delayed = new Promise<ReturnType<typeof response>>((resolve) => { finish = resolve; });
  vi.spyOn(getPlatform(), "httpFetch")
    .mockResolvedValueOnce(detail("A"))
    .mockReturnValueOnce(delayed)
    .mockResolvedValueOnce(detail("B"))
    .mockResolvedValueOnce(response([{ docname: "B" }]));

  await store.selectThread("A");
  await store.selectThread("B");
  expect(store.activeVerbs).toEqual([{ docname: "B" }]);
  finish(outcome === "success" ? response([{ docname: "A" }]) : { ...response(null), bodyText: "{}" });
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
  expect(store.activeVerbs).toEqual([{ docname: "B" }]);
  expect(store.detailCache.A?.thread.thread_id).toBe("A");
});

it("clears action targets when a checkbox moves selection without a detail request", async () => {
  const store = useMailStore(createPinia());
  vi.spyOn(getPlatform(), "httpFetch")
    .mockResolvedValueOnce(detail("A"))
    .mockResolvedValueOnce(response([{ docname: "A" }]));
  await store.selectThread("A");
  expect(store.activeVerbs).toEqual([{ docname: "A" }]);
  store.toggleThreadMultiSelect("B");
  expect(store.activeVerbs).toEqual([]);
});

it("retains actions for a fresh cached copy of the same document revision", async () => {
  const store = useMailStore(createPinia());
  const http = vi.spyOn(getPlatform(), "httpFetch")
    .mockResolvedValueOnce(detail("A"))
    .mockResolvedValueOnce(response([{ docname: "A" }]));
  await store.selectThread("A");
  const original = store.activeConversation;
  if (!original) throw new Error("Missing selected conversation");
  const entity = original.context_lens.linked_entities[0];
  if (!entity) throw new Error("Missing linked entity");
  const replace = (modified: string) => {
    store.detailCache = {
      A: { ...original, context_lens: { ...original.context_lens, linked_entities: [{ ...entity, modified }] } },
    };
  };
  replace(entity.modified);
  expect(store.activeVerbs).toEqual([{ docname: "A" }]);
  replace("new revision");
  expect(store.activeVerbs).toEqual([]);
  expect(http).toHaveBeenCalledTimes(2);
});
