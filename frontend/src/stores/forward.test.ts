import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

afterEach(() => vi.restoreAllMocks());

function pendingForward() {
  const store = useMailStore(createPinia());
  const data = {
    thread: { thread_id: "work", email_account: "sales" },
    context_lens: { linked_entities: [] },
    messages: [{
      subject: "Invoice", sender: "alice@example.org", communication_date: "2026-04-02",
      body_html: "<p>April</p>", attachments: [{ name: "April.pdf" }],
    }],
  };
  vi.spyOn(getPlatform(), "httpFetch").mockResolvedValue({
    status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }),
  });
  const load = store.selectThread("work", undefined, false);
  const forward = store.openForwardComposer();
  return { store, finished: Promise.all([load, forward]) };
}

it("waits for the initial message and opens subsequent forwards synchronously from cache", async () => {
  const { store, finished } = pendingForward();
  expect(store.showComposer).toBe(false);
  await finished;
  expect(store.composeSession?.prefill).toMatchObject({
    account: "sales", body: expect.stringContaining("April"), attachments: [{ name: "April.pdf" }],
  });
  store.closeComposer();
  const next = store.openForwardComposer();
  expect(store.showComposer).toBe(true);
  await next;
});

it.each(["navigation", "profile", "new message"])("drops a pending forward after %s", async (action) => {
  const { store, finished } = pendingForward();
  if (action === "navigation") store.selectedThreadId = null;
  if (action === "profile") store.currentUser = "other@example.org";
  if (action === "new message") store.openNewComposer({ to: "", subject: "Mine", body: "" });
  await finished;
  expect(store.showComposer).toBe(action === "new message");
  if (store.showComposer) expect(store.composeSession?.prefill?.subject).toBe("Mine");
});
