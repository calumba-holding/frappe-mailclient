import { createPinia, setActivePinia } from "pinia";
import { createApp, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MailApiError } from "@/client/api";
import { typingKey } from "@/client/typing";
import type { ConversationDetail, DraftItem, MessageItem } from "@/client/types";

const api = vi.hoisted(() => ({ callMailApi: vi.fn() }));
vi.mock("@/client/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/api")>()),
  callMailApi: api.callMailApi,
}));

const { useMailStore } = await import("@/stores/mail");
const { default: ComposerSheet } = await import("@/components/ComposerSheet.vue");

const saved = {
  name: "DR-1",
  thread_id: null,
  payload_sha256: "sha-1",
  draft_state: "editing",
  draft_revision: 1,
  recipients: [],
  supports_send_revision: true,
} as unknown as DraftItem;
const sealed = {
  ...saved,
  draft_state: "queued_undo",
  draft_revision: 2,
  sealed_by: "me@x.example",
  sealed_sha256: "sha-1",
} as DraftItem;

function mountSheet(typing = vi.fn()): { root: HTMLElement; store: ReturnType<typeof useMailStore> } {
  const pinia = createPinia();
  setActivePinia(pinia);
  const root = document.createElement("div");
  document.body.appendChild(root);
  createApp(ComposerSheet).use(pinia).provide(typingKey, typing).mount(root);
  const store = useMailStore();
  store.currentUser = "me@x.example";
  return { root, store };
}

const thread = (...drafts: object[]): ConversationDetail =>
  ({
    thread: { thread_id: "THREAD-A", email_account: "ops", subject: "Hi" },
    messages: [],
    comments: [],
    drafts,
    context_lens: { linked_entities: [] },
  }) as unknown as ConversationDetail;

const byTestId = <T extends HTMLElement>(root: HTMLElement, id: string): T =>
  root.querySelector(`[data-testid="${id}"]`) as T;

async function sealFromKeyboard(root: HTMLElement): Promise<void> {
  byTestId(root, "composer-body").dispatchEvent(
    new KeyboardEvent("keydown", { key: "Enter", metaKey: true, bubbles: true }),
  );
  await vi.advanceTimersByTimeAsync(0);
  await nextTick();
}

describe("ComposerSheet send controls", () => {
  beforeEach(() => {
    vi.useFakeTimers({ now: 0 });
    api.callMailApi.mockReset().mockImplementation((op: string) => {
      if (op === "upsert_draft") return Promise.resolve(saved);
      if (op === "seal_and_send") return Promise.resolve(sealed);
      return Promise.reject(new MailApiError("SEAL_INVALID", "Inbound revision changed."));
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = "";
  });

  it("reports only a reply's thread and activity, even when docked over another thread", async () => {
    const typing = vi.fn();
    const { store, root } = mountSheet(typing);
    api.callMailApi.mockResolvedValue({});
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": thread() };
    await store.openReplyComposer("THREAD-A");
    store.composerMinimized = true;
    store.selectedThreadId = "THREAD-B";
    store.presenceByThread = { "THREAD-A": [store.currentUser, "alice", "bob"], "THREAD-B": ["chris"] };
    store.typingByThread = { "THREAD-A": ["alice", store.currentUser] };
    await nextTick();
    expect(byTestId(root, "thread-activity").textContent).toBe("alice is typing… · bob is viewing");
    expect(typing).not.toHaveBeenCalled();
    const body = byTestId<HTMLTextAreaElement>(root, "composer-body");
    body.value = "Private text";
    body.dispatchEvent(new Event("input"));
    store.closeComposer();
    await nextTick();
    expect(typing.mock.calls).toEqual([["THREAD-A", true], ["THREAD-A", false]]);
    store.openNewComposer();
    await nextTick();
    expect(byTestId(root, "thread-activity")).toBeNull();
    byTestId(root, "composer-body").dispatchEvent(new Event("input"));
    expect(typing).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['"Meyer, Mia" <mia@example.org>', '"Meyer, Mia" <mia@example.org>'],
    ["mia@example.org, tom@example.org", ""],
  ])("replies to a sent-only thread with To '%s' without targeting ourselves", async (recipients, expected) => {
    const { store, root } = mountSheet();
    const detail = thread();
    const message: MessageItem = {
      name: "COMM-1", subject: "Hi", sender_full_name: "Me", cc: "", message_id: "m1", has_attachment: false,
      sender: "me@x.example", recipients, sent_or_received: "Sent",
      communication_date: "2026-01-02", body_html: "<p>Latest update</p>",
    };
    store.selectedThreadId = "THREAD-A";
    store.detailCache = {
      "THREAD-A": { ...detail, messages: [message] },
    };
    api.callMailApi.mockResolvedValue({});
    await store.openReplyComposer("THREAD-A");
    await nextTick();
    expect(byTestId<HTMLInputElement>(root, "composer-to").value).toBe(expected);
    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").value).toContain("> Latest update");
  });

  it("freezes the sealed message and ignores the keyboard shortcut while it is queued", async () => {
    const { root, store } = mountSheet();
    store.openNewComposer();
    await nextTick();

    await sealFromKeyboard(root);
    await sealFromKeyboard(root);

    const ops = api.callMailApi.mock.calls.map((call) => call[0]);
    expect(ops).toEqual(["upsert_draft", "seal_and_send"]);
    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").readOnly).toBe(true);
    expect(byTestId<HTMLInputElement>(root, "composer-to").readOnly).toBe(true);
    expect(byTestId<HTMLSelectElement>(root, "composer-account").disabled).toBe(true);
    expect(root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.disabled).toBe(true);
    expect(byTestId(root, "undo-send-bar").textContent).toContain("Sending in 5s");
  });

  it("replaces the countdown with the server's reason when the release is refused", async () => {
    const { root, store } = mountSheet();
    store.openNewComposer();
    await nextTick();
    await sealFromKeyboard(root);

    await vi.advanceTimersByTimeAsync(5000);
    await nextTick();

    expect(byTestId(root, "undo-send-bar").textContent).toContain("Not sent. Inbound revision changed.");
    expect(byTestId<HTMLButtonElement>(root, "send-now-button").disabled).toBe(false);
    expect(byTestId<HTMLButtonElement>(root, "undo-send-button").disabled).toBe(false);
    expect(root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.disabled).toBe(false);
  });

  it("keeps a sealed message frozen and offers only Close after a stale revision", async () => {
    const { root, store } = mountSheet();
    api.callMailApi.mockImplementation((op: string) => {
      if (op === "upsert_draft") return Promise.resolve(saved);
      if (op === "seal_and_send") return Promise.resolve(sealed);
      return Promise.reject(new MailApiError("STALE_REVISION", "Draft revision changed."));
    });
    store.openNewComposer();
    await nextTick();
    await sealFromKeyboard(root);

    await vi.advanceTimersByTimeAsync(5000);
    await nextTick();
    await sealFromKeyboard(root);

    expect(byTestId(root, "undo-send-bar").textContent).toContain(
      "This message changed after you sealed it. Close and reopen it to see where it stands.",
    );
    expect(byTestId(root, "undo-send-bar").getAttribute("role")).toBe("alert");
    expect(byTestId(root, "send-now-button")).toBeNull();
    expect(byTestId(root, "undo-send-button")).toBeNull();
    expect(byTestId(root, "seal-send-button")).toBeNull();
    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").readOnly).toBe(true);
    expect(root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.disabled).toBe(false);
    expect(api.callMailApi.mock.calls.map((call) => call[0])).toEqual(["upsert_draft", "seal_and_send", "release_send"]);
  });

  it("says a lost seal answer is unconfirmed instead of offering Seal again", async () => {
    const { root, store } = mountSheet();
    api.callMailApi.mockImplementation((op: string) =>
      op === "upsert_draft" ? Promise.resolve(saved) : Promise.reject(new MailApiError("NETWORK_ERROR", "Offline")),
    );
    store.openNewComposer();
    await nextTick();
    await sealFromKeyboard(root);
    await sealFromKeyboard(root);

    expect(byTestId(root, "undo-send-bar").textContent).toContain("Couldn't confirm the seal.");
    expect(byTestId(root, "seal-send-button")).toBeNull();
    expect(byTestId(root, "check-seal-button")).toBeNull();
    expect(root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.disabled).toBe(false);
    expect(api.callMailApi.mock.calls.map((call) => call[0])).toEqual(["upsert_draft", "seal_and_send"]);
  });

  it("shows another user's seal frozen with Close only, and the shortcut reaches no server call", async () => {
    const { root, store } = mountSheet();
    const foreign = { ...sealed, sealed_by: "b@x.example", send_after: "1970-01-01 00:00:05", body_html: "<p>Theirs</p>" };
    api.callMailApi.mockImplementation(() => Promise.resolve(null));
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": thread(foreign) };
    await store.openReplyComposer("THREAD-A");
    await nextTick();
    await sealFromKeyboard(root);
    await vi.advanceTimersByTimeAsync(60_000);
    await nextTick();

    expect(byTestId(root, "undo-send-bar").textContent).toContain(
      "Sealed by b@x.example · Only the person who sealed this message can undo or send it.",
    );
    expect(byTestId(root, "undo-send-button")).toBeNull();
    expect(byTestId(root, "send-now-button")).toBeNull();
    expect(byTestId(root, "check-seal-button")).toBeNull();
    expect(byTestId(root, "seal-send-button")).toBeNull();
    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").readOnly).toBe(true);
    expect(root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.disabled).toBe(false);
    expect(api.callMailApi.mock.calls.map((call) => call[0])).toEqual(["acquire_claim"]);
  });

  it("reopens the restored draft for editing after Undo, Close and Reply, despite a refresh from before Undo", async () => {
    const { root, store } = mountSheet();
    const restored = { ...saved, draft_revision: 3, body_html: "<p>Restored</p>" };
    let resolveLate!: (detail: ConversationDetail) => void;
    const late = new Promise<ConversationDetail>((resolve) => (resolveLate = resolve));
    const reads = [() => Promise.resolve(thread(saved)), () => late];
    api.callMailApi.mockImplementation((op: string) => {
      if (op === "upsert_draft") return Promise.resolve(saved);
      if (op === "seal_and_send") return Promise.resolve(sealed);
      if (op === "cancel_send") return Promise.resolve(restored);
      if (op === "get_conversation") return reads.shift()?.() ?? Promise.resolve(thread(restored));
      return Promise.resolve(null);
    });
    store.selectedThreadId = "THREAD-A";
    store.detailCache = { "THREAD-A": thread(saved) };
    await store.openReplyComposer("THREAD-A");
    await nextTick();
    await sealFromKeyboard(root);
    void store.selectThread("THREAD-A", undefined, false);

    byTestId(root, "undo-send-button").click();
    await vi.advanceTimersByTimeAsync(0);
    root.querySelector<HTMLButtonElement>('[aria-label="Close composer"]')?.click();
    resolveLate(thread({ ...sealed, send_after: "1970-01-01 00:00:05" }));
    await store.openReplyComposer("THREAD-A");
    await vi.advanceTimersByTimeAsync(60_000);
    await nextTick();

    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").value).toBe("Restored");
    expect(byTestId<HTMLTextAreaElement>(root, "composer-body").readOnly).toBe(false);
    expect(byTestId(root, "undo-send-bar")).toBeNull();
    expect(byTestId<HTMLButtonElement>(root, "seal-send-button").disabled).toBe(false);
    expect(api.callMailApi.mock.calls.map((call) => call[0])).not.toContain("release_send");
  });
});
