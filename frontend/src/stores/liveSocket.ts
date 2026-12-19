import { EventEmitter } from "node:events";
import { createRequire } from "node:module";
import type { ManagerOptions, Socket } from "socket.io-client";
import { MailRealtimeClient } from "@/client/realtime";
import { getPlatform } from "@/platform";
import { openInbox } from "./tearInbox";

const handlers = createRequire(import.meta.url)("../../../realtime/handlers.js") as (socket: unknown) => void;

export function openLive(explicit = true, connected = true) {
  const store = openInbox(["work"]);
  Object.assign(window, { mailclientBoot: {
    sitename: "mail.example.org",
    ...(explicit ? { socketio_url: "https://socket.example.org/mail.example.org" } : {}),
  } });
  const platform = getPlatform();
  const httpFetch = platform.httpFetch;
  const server = { version: 1, writes: 0, lists: 0 };
  platform.httpFetch = async (request) => {
    if (request.method !== "GET") server.writes++;
    const rows = store.conversations.map((row) => ({ ...row, thread_rev: server.version, seen: false }));
    const op = request.url.split("?")[0]?.split(".").at(-1);
    if (op === "list_conversations") server.lists++;
    const data = op === "list_conversations" ? { conversations: rows, latest_seq: server.version }
      : op === "get_conversation" ? { thread: rows[0], context_lens: { linked_entities: [] } }
      : op === "list_accounts" ? store.accounts : [];
    return { status: 200, ok: true, headers: {}, bodyText: JSON.stringify({ message: { ok: true, data } }) };
  };
  const rooms = new Set<string>();
  const wire = Object.assign(new EventEmitter(), {
    connected: false,
    rooms,
    timeout() { return this; },
    emitWithAck(event: string, name: string) {
      return new Promise((resolve) => wire.emit(event, name, resolve));
    },
    join: (room: string) => rooms.add(room),
    leave: (room: string) => rooms.delete(room),
    nsp: { sockets: new Map(), adapter: { rooms: new Map() }, to: () => ({ emit() {} }) },
    frappe_request: async () => ({ message: { ok: true, data: { allowed: true } } }),
    disconnect() {
      this.connected = false;
      rooms.clear();
      wire.emit("disconnect");
    },
  });
  const client = new MailRealtimeClient(store);
  let address = "";
  let options: Partial<ManagerOptions> = {};
  client.connect((url, opts: Partial<ManagerOptions> = {}) => {
    options = opts;
    address = String(url);
    handlers(wire);
    return wire as unknown as Socket;
  });
  function resume() {
    wire.connected = true;
    wire.emit("connect");
  }
  if (connected) resume();
  return {
    store, wire, rooms, address, resume, server, options,
    close() {
      client.disconnect();
      platform.httpFetch = httpFetch;
      store.$dispose();
      window.close();
    },
  };
}
