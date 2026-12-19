import { Manager } from "socket.io-client";
import { afterEach, expect, it } from "vitest";
import { nextTick } from "vue";
import { openLive } from "./liveSocket";

const original = { window, requestAnimationFrame };
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

afterEach(() => { Object.assign(globalThis, original); });

it("joins the boot site and drops delayed joins on deselection and account disable", async () => {
  const app = openLive(false);
  try {
    expect(app.address).toBe(window.location.origin + "/mail.example.org");
    app.store.selectedThreadId = "work";
    await nextTick();
    app.store.selectedThreadId = null;
    app.store.accounts = [];
    await settle();
    expect([...app.rooms]).toEqual([]);
  } finally {
    app.close();
  }
});

it("uses the configured server and rejoins the current rooms before catching up", async () => {
  const app = openLive();
  try {
    expect(app.address).toBe("https://socket.example.org/mail.example.org");
    await app.store.selectThread("work", undefined, false);
    await settle();
    expect(app.rooms.has("mailclient_thread:work")).toBe(true);
    app.wire.emit("mailclient:typing", { thread_id: "work", user: "Bob", typing: true });
    expect(app.store.typingByThread.work).toEqual(["Bob"]);
    app.wire.disconnect();
    expect(app.store.typingByThread).toEqual({});
    let release!: () => void;
    const permission = new Promise<void>((resolve) => { release = resolve; });
    app.wire.frappe_request = async () => {
      await permission;
      return { message: { ok: true, data: { allowed: true } } };
    };
    app.resume();
    await settle();
    app.server.version++;
    release();
    await settle();
    expect(app.rooms).toEqual(new Set(["mailclient_account:work", "mailclient_thread:work"]));
    expect(app.store.conversations[0]?.thread_rev).toBe(2);
    expect(app.store.activeConversation?.thread.thread_rev).toBe(2);
    expect(app.server.writes).toBe(0);
    app.store.selectedThreadId = null;
    await nextTick();
    app.wire.emit("mailclient:presence", { thread_id: "work", viewers: ["Bob"] });
    expect(app.store.presenceByThread).toEqual({});
    expect(app.rooms.has("mailclient_thread:work")).toBe(false);
  } finally {
    app.close();
  }
});

it("catches up once on a slow first handshake and backs off through long outages", async () => {
  const app = openLive(true, false);
  try {
    const manager = new Manager(app.address, { ...app.options, autoConnect: false });
    expect(manager.reconnectionAttempts()).toBe(Infinity);
    expect(manager.reconnectionDelayMax()).toBe(60_000);
    app.server.version++;
    app.resume();
    await settle();
    expect(app.store.conversations[0]?.thread_rev).toBe(2);
    expect(app.server.lists).toBe(1);
    expect(app.store.selectedThreadId).toBeNull();
    expect(app.server.writes).toBe(0);
  } finally {
    app.close();
  }
});

it("catches up after initial account permissions without racing startup selection", async () => {
  const app = openLive(true, false);
  try {
    const accounts = app.store.accounts;
    app.store.accounts = [];
    let release!: () => void;
    const permission = new Promise<void>((resolve) => { release = resolve; });
    app.wire.frappe_request = async () => {
      await permission;
      return { message: { ok: true, data: { allowed: true } } };
    };
    app.resume();
    app.store.accounts = accounts;
    await app.store.bootstrap();
    const writes = app.server.writes;
    expect(app.store.selectedThreadId).toBe("work");
    app.server.version++;
    release();
    await settle();
    expect(app.store.conversations[0]?.thread_rev).toBe(2);
    expect(app.store.activeConversation?.thread.thread_rev).toBe(2);
    expect(app.store.selectedThreadId).toBe("work");
    expect(app.server.writes).toBe(writes);
    expect(app.server.lists).toBe(2);
  } finally {
    app.close();
  }
});
