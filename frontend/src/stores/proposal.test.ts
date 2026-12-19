import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

function ok(data: unknown) {
  return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
}

afterEach(() => vi.restoreAllMocks());

it.each(["refresh", "bootstrap"])("a late %s cannot restore a decided proposal", async (source) => {
  const store = useMailStore(createPinia());
  const pending = { name: "P", thread_id: "work", status: "proposed" };
  const other = { ...pending, name: "Q" };
  const rows = [pending, other];
  let decided = false;
  let delay = false;
  let start!: () => void;
  let finish!: (value: ReturnType<typeof ok>) => void;
  const started = new Promise<void>((resolve) => { start = resolve; });
  const slow = new Promise<ReturnType<typeof ok>>((resolve) => { finish = resolve; });
  vi.spyOn(getPlatform(), "httpFetch").mockImplementation(async (request) => {
    const op = request.url.split("?")[0]?.split(".").at(-1);
    if (op === "decide_proposal") {
      decided = true;
      return ok({ proposal: { ...pending, status: "rejected" } });
    }
    if (op === "list_proposals") {
      if (decided) return ok([other]);
      if (!delay) return ok([pending]);
      start();
      return slow;
    }
    if (op === "list_conversations") {
      if (decided && source === "bootstrap") throw new Error("Offline");
      return ok({ conversations: [], latest_seq: 1 });
    }
    if (op === "get_conversation") return ok({ thread: { thread_id: "work" }, context_lens: { linked_entities: [] } });
    return ok([]);
  });
  await store.refreshProposals();
  delay = true;
  const earlier = source === "refresh" ? store.refreshProposals() : store.bootstrap();
  await started;
  await store.decideProposal("P", "reject");
  // Only the delayed list has the new proposal if the decision's refresh failed.
  expect(store.proposals).toEqual(source === "bootstrap" ? [] : [other]);
  finish(ok(rows));
  await earlier;

  expect(store.proposals).toEqual([other]);
  store.dismissToast();
});
