import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { MailRealtimeClient } from "@/client/realtime";
import { getPlatform } from "@/platform";
import { useMailStore } from "./mail";

afterEach(() => vi.restoreAllMocks());

it("publishes fresh realtime data and ignores a late list with the same cursor", async () => {
  const store = useMailStore(createPinia());
  const client = new MailRealtimeClient(store);
  store.selectedThreadId = "work";
  const delta = { thread_id: "work", event_type: "comment_added", seq_id: 7 };
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  let lists = 0;
  let writes = 0;
  const row = { thread_id: "work", email_account: "ops", folder_state: "inbox", subject: "fresh", seen: false };
  vi.spyOn(getPlatform(), "httpFetch").mockImplementation(async (request) => {
    if (request.method !== "GET") writes++;
    const operation = request.url.split("?")[0]?.split(".").at(-1);
    let data: unknown = [];
    if (operation === "list_accounts") data = [{ name: "ops", enabled_in_mailclient: true }];
    if (operation === "list_conversations") {
      const first = ++lists === 1;
      if (first) await delayed;
      data = { conversations: [first ? { ...row, subject: "older" } : row], latest_seq: 7 };
    }
    if (operation === "get_conversation") data = { thread: row, context_lens: { linked_entities: [] } };
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
  });

  const first = client.handleDeltaEvent(delta);
  await client.handleDeltaEvent(delta);
  expect(store.conversations[0]?.subject).toBe("fresh");
  expect(store.activeConversation?.thread.subject).toBe("fresh");
  release();
  await first;
  expect(store.conversations[0]?.subject).toBe("fresh");
  expect(writes).toBe(0);
  await store.selectThread("work");
  expect(writes).toBe(1);
  store.$dispose();
});
