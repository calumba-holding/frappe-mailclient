import { emit } from "@tauri-apps/api/event";
import { clearMocks, mockIPC } from "@tauri-apps/api/mocks";
import { createPinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import { MailRealtimeClient } from "@/client/realtime";
import * as platform from "@/platform";
import { createTauriPlatformBridge } from "@/platform/tauri";
import type { RealtimeUpdate } from "@/platform/types";
import { useMailStore } from "./mail";

const settle = () => new Promise<void>((resolve) => setImmediate(resolve));
const user = "alice@example.org";
const peer = "bob@example.org";

function desktop() {
  const commands: RealtimeUpdate[] = [];
  mockIPC((command, args) => {
    if (command === "realtime_update") commands.push(args as unknown as RealtimeUpdate);
  }, { shouldMockEvents: true });
  const bridge = createTauriPlatformBridge();
  vi.spyOn(platform, "getPlatform").mockReturnValue(bridge);
  const store = useMailStore(createPinia());
  const client = new MailRealtimeClient(store);
  store.serverUrl = "https://mail.example.org";
  store.accounts = ["A", "B"].map((name) => ({
    name, label: name, email_id: name + "@example.org", signature: "",
    enable_incoming: true, enable_outgoing: true, enabled_in_mailclient: true,
    default_incoming: false, default_outgoing: false,
  }));
  store.conversations = store.accounts.map(({ name }) => ({
    thread_id: name, email_account: name,
  })) as typeof store.conversations;
  store.selectedThreadId = "A";
  client.connect();
  function login() {
    store.currentUser = user;
    store.authState = "authenticated";
  }
  function room() {
    const last = commands.at(-1);
    if (!last?.threadId) throw new Error("Missing subscription");
    const id = { session_id: last.sessionId, thread_id: last.threadId };
    return {
      presence: (...viewers: string[]) => emit("mailclient://realtime", { ...id, kind: "presence", viewers }),
      typing: (name: string, typing = true) => emit("mailclient://realtime", { ...id, kind: "typing", user: name, typing }),
      disconnect: () => emit("mailclient://realtime", { ...id, kind: "disconnect" }),
    };
  }
  return { store, client, commands, login, room };
}

afterEach(async () => {
  vi.useRealTimers();
  await settle();
  vi.restoreAllMocks();
  clearMocks();
});

it("scopes native realtime to the visible thread, active profile and subscription", async () => {
  const { store, client, commands, login, room } = desktop();
  try {
    await settle();
    expect(commands).toEqual([]);
    login();
    await settle();
    expect(commands).toEqual([{
      user, serverUrl: store.serverUrl, sitename: "", sessionId: expect.any(String), threadId: "A", typing: false,
    }]);
    const first = room();
    await first.presence(user, user, peer, peer);
    await first.typing(user);
    expect(store.presenceByThread).toEqual({ A: [peer] });
    expect(store.typingByThread).toEqual({});
    await first.typing(peer);
    expect(store.typingByThread).toEqual({ A: [peer] });
    await first.presence(user);
    expect(store.typingByThread.A).toEqual([]);
    store.selectedThreadId = "B";
    await settle();
    const second = room();
    await first.presence(peer);
    await first.typing(peer);
    expect(store.presenceByThread).toEqual({});
    expect(store.typingByThread).toEqual({});
    await second.presence(peer);
    expect(store.presenceByThread).toEqual({ B: [peer] });
    store.currentUser = "charlie@example.org";
    await settle();
    await second.typing(peer);
    expect(store.typingByThread).toEqual({});
    expect(commands.at(-1)?.user).toBe("charlie@example.org");
    store.authState = "login_required";
    await settle();
    expect(commands.at(-1)).toMatchObject({ threadId: null, typing: false });
    expect(store.presenceByThread).toEqual({});
  } finally {
    client.disconnect();
    store.$dispose();
  }
});

it("throttles typing, expires lost stops and clears disconnected viewers", async () => {
  const { store, client, commands, login, room } = desktop();
  try {
    login();
    await settle();
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    const first = room();
    await first.presence(user, peer);
    await first.typing(peer);
    client.typing("B", true);
    client.typing("A", true);
    client.typing("A", true);
    await settle();
    expect(commands.map((state) => state.typing)).toEqual([false, true]);
    vi.advanceTimersByTime(2000);
    client.typing("A", true);
    vi.advanceTimersByTime(3000);
    await settle();
    expect(commands.map((state) => state.typing)).toEqual([false, true, true, false]);
    expect(store.typingByThread.A).toEqual([peer]);
    vi.advanceTimersByTime(1000);
    expect(store.typingByThread.A).toEqual([]);
    await first.typing(peer);
    await first.disconnect();
    expect(store.typingByThread).toEqual({});
    expect(store.presenceByThread).toEqual({});
    await first.presence(user, peer);
    expect(store.presenceByThread.A).toEqual([peer]);
    client.typing("A", true);
    client.typing("A", false);
    await settle();
    expect(commands.slice(-2).map((state) => state.typing)).toEqual([true, false]);
  } finally {
    client.disconnect();
    store.$dispose();
  }
});

it("leaves hidden windows and IMAP folders and discards late updates after returning", async () => {
  const { store, client, commands, login, room } = desktop();
  try {
    login();
    await settle();
    const first = room();
    const hidden = vi.spyOn(window.document, "hidden", "get").mockReturnValue(true);
    window.document.dispatchEvent(new Event("visibilitychange"));
    client.typing("A", true);
    await settle();
    expect(commands.at(-1)?.threadId).toBeNull();
    hidden.mockReturnValue(false);
    window.document.dispatchEvent(new Event("visibilitychange"));
    await settle();
    expect(commands.at(-1)?.threadId).toBe("A");
    await first.typing(peer);
    expect(store.typingByThread).toEqual({});
    const active = commands.at(-1);
    store.selectedThreadId = "B";
    store.activeFolder = "sent";
    await settle();
    expect(commands.at(-1)).toEqual({ ...active, threadId: null });
  } finally {
    client.disconnect();
    store.$dispose();
  }
});

it("keeps a visible reply live over Spam and leaves it on blur or teardown", async () => {
  const { store, client, commands, login, room } = desktop();
  try {
    login();
    store.activeFolder = "junk";
    store.composeSession = { threadId: "B", prefill: null, clientDraftId: "draft", clientDraftRevision: 0 };
    store.showComposer = true;
    await settle();
    expect(commands.at(-1)?.threadId).toBe("B");
    store.composerMinimized = true;
    await settle();
    expect(commands.at(-1)?.threadId).toBeNull();
    client.typing("B", true);
    await settle();
    expect(commands.at(-1)).toMatchObject({ threadId: "B", typing: true });
    client.typing("B", false);
    await settle();
    expect(commands.at(-1)?.threadId).toBeNull();
    store.composerMinimized = false;
    await settle();
    const active = commands.at(-1);
    const last = room();
    await last.presence(user, peer);
    client.disconnect();
    await settle();
    expect(commands.at(-1)).toEqual({ ...active, threadId: null, typing: false });
    await last.typing(peer);
    expect(store.presenceByThread).toEqual({});
    expect(store.typingByThread).toEqual({});
  } finally {
    client.disconnect();
    store.$dispose();
  }
});
