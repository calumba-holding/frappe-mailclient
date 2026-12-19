import { watchEffect } from "vue";
import { io, type Socket } from "socket.io-client";
import { getBootPayload } from "@/client/api";
import { getPlatform } from "@/platform";
import type { useMailStore } from "@/stores/mail";

interface PresencePayload {
  readonly thread_id: string;
  readonly viewers: string[];
}

interface TypingPayload {
  readonly thread_id: string;
  readonly user: string;
  readonly typing: boolean;
}

interface DeltaPayload {
  readonly seq_id: number;
  readonly op_id?: string;
  readonly event_type: string;
  readonly email_account?: string;
  readonly thread_id: string;
}

export class MailRealtimeClient {
  private socket: Socket | null = null;
  private onlineHandler: (() => void) | null = null;
  private readonly seenOpIds = new Set<string>();
  private readonly store: ReturnType<typeof useMailStore>;

  constructor(store: ReturnType<typeof useMailStore>) {
    this.store = store;
  }

  connect(openSocket: typeof io = io): void {
    const platform = getPlatform();
    if (!this.socket && platform.kind === "web") {
      const { socketio_url, sitename } = getBootPayload();
      const url = socketio_url || (sitename ? `${window.location.origin}/${sitename}` : "");
      if (url) {
        const socket = openSocket(url, {
          path: "/socket.io",
          transports: ["websocket", "polling"],
          withCredentials: true,
          reconnectionAttempts: 5,
        });

        this.socket = socket;
        this.watchSocket(socket);
      }
    }

    // Desktop background delta polling and outbox replay run headlessly in Rust (`SyncEngine`).
    // Trigger an immediate outbox flush when macOS regains network connectivity.
    if (platform.kind !== "web" && !this.onlineHandler && typeof window !== "undefined") {
      this.onlineHandler = () => {
        void this.store.flushOutbox();
      };
      window.addEventListener("online", this.onlineHandler);
    }
  }

  async handleDeltaEvent(payload: DeltaPayload): Promise<void> {
    if (payload.op_id) {
      if (this.seenOpIds.has(payload.op_id)) return;
      this.seenOpIds.add(payload.op_id);
      if (this.seenOpIds.size > 500) {
        const oldest = this.seenOpIds.values().next().value;
        if (oldest) this.seenOpIds.delete(oldest);
      }
    }
    this.store.latestSeq = Math.max(this.store.latestSeq, payload.seq_id);
    await this.refresh(payload.thread_id);
  }

  private async refresh(threadId: string | null): Promise<void> {
    // A background delta may refresh the reader, but only the user opens a message.
    await Promise.all([
      this.store.bootstrap({ selectFirst: false }),
      threadId && threadId === this.store.selectedThreadId
        ? this.store.selectThread(threadId, undefined, false)
        : undefined,
    ]);
  }

  private watchSocket(socket: Socket): void {
    let accounts = new Set<string>();
    let thread: string | null = null;
    let stop: (() => void) | undefined;
    let reconnect = false;

    socket.on("connect", async () => {
      // A new connection has no room memberships. Use the latest selections,
      // including any changes made while the network was down.
      const joins: Promise<unknown>[] = [];
      let catchUp = reconnect;
      const current = watchEffect(() => {
        const enabled = new Set(this.store.enabledAccounts.map((account) => account.name));
        for (const name of accounts) {
          if (!enabled.has(name)) socket.emit("mailclient:leave_account", name);
        }
        for (const name of enabled) {
          if (accounts.has(name)) continue;
          if (catchUp) joins.push(socket.timeout(10_000).emitWithAck("mailclient:join_account", name));
          else socket.emit("mailclient:join_account", name);
        }
        accounts = enabled;
        const id = this.store.selectedThreadId;
        const account = id && (this.store.conversations.find((row) => row.thread_id === id)?.email_account
          ?? this.store.detailCache[id]?.thread.email_account);
        const next = account && !enabled.has(account) ? null : id;
        if (next === thread) return;
        if (thread) socket.emit("mailclient:leave_thread", thread);
        thread = next;
        this.store.presenceByThread = {};
        this.store.typingByThread = {};
        if (thread) socket.emit("mailclient:join_thread", thread);
      });
      stop = current;
      if (!catchUp) return;
      catchUp = false;
      // Wait until subscriptions are active before fetching updates missed during
      // the gap. A disconnect while waiting invalidates this connection's read.
      await Promise.allSettled(joins);
      if (socket.connected && stop === current) await this.refresh(thread);
    });
    socket.on("disconnect", () => {
      reconnect = true;
      stop?.();
      accounts.clear();
      thread = null;
      this.store.presenceByThread = {};
      this.store.typingByThread = {};
    });
    socket.on("mailclient:presence", (payload: PresencePayload) => {
      if (payload.thread_id !== thread) return;
      this.store.presenceByThread = { [thread]: payload.viewers };
    });
    socket.on("mailclient:typing", (payload: TypingPayload) => {
      if (payload.thread_id !== thread) return;
      const current = new Set(this.store.typingByThread[thread] ?? []);
      if (payload.typing) current.add(payload.user);
      else current.delete(payload.user);
      this.store.typingByThread = { [thread]: Array.from(current) };
    });
    socket.on("mailclient:delta", (payload: DeltaPayload) => {
      if (!socket.connected || (payload.email_account && !accounts.has(payload.email_account))) return;
      void this.handleDeltaEvent(payload);
    });
  }

  disconnect(): void {
    if (this.onlineHandler && typeof window !== "undefined") {
      window.removeEventListener("online", this.onlineHandler);
      this.onlineHandler = null;
    }
    this.socket?.disconnect();
    this.socket?.removeAllListeners();
    this.socket = null;
  }
}
