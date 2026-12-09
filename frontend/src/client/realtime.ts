import { io, type Socket } from "socket.io-client";
import { callMailApi } from "@/client/api";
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
  readonly thread_id: string;
}

interface DeltasResponse {
  readonly events: readonly DeltaPayload[];
  readonly latest_seq: number;
}

const DESKTOP_POLL_INTERVAL_MS = 12_000;

export class MailRealtimeClient {
  private socket: Socket | null = null;
  private joinedThread: string | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private onlineHandler: (() => void) | null = null;
  private pollingInFlight = false;
  private readonly seenOpIds = new Set<string>();
  private readonly store: ReturnType<typeof useMailStore>;

  constructor(store: ReturnType<typeof useMailStore>) {
    this.store = store;
  }

  connect(): void {
    const platform = getPlatform();
    if (!this.socket) {
      const win = window as unknown as { mailclientBoot?: { socketio_url?: string } };
      const url = win.mailclientBoot?.socketio_url;
      if (url) {
        const socket = io(url, {
          path: "/socket.io",
          transports: ["websocket", "polling"],
          withCredentials: true,
          reconnectionAttempts: 5,
        });

        socket.on("mailclient:presence", (payload: PresencePayload) => {
          this.store.presenceByThread = {
            ...this.store.presenceByThread,
            [payload.thread_id]: payload.viewers,
          };
        });

        socket.on("mailclient:typing", (payload: TypingPayload) => {
          const current = new Set(this.store.typingByThread[payload.thread_id] ?? []);
          if (payload.typing) {
            current.add(payload.user);
          } else {
            current.delete(payload.user);
          }
          this.store.typingByThread = {
            ...this.store.typingByThread,
            [payload.thread_id]: Array.from(current),
          };
        });

        socket.on("mailclient:delta", (payload: DeltaPayload) => {
          this.handleDeltaEvent(payload);
        });

        this.socket = socket;
      }
    }

    if (platform.kind === "desktop" && !this.pollTimer) {
      this.pollTimer = setInterval(() => {
        void this.pollDeltas();
      }, DESKTOP_POLL_INTERVAL_MS);
      if (!this.onlineHandler && typeof window !== "undefined") {
        this.onlineHandler = () => {
          void this.store.flushOutbox();
        };
        window.addEventListener("online", this.onlineHandler);
      }
    }
  }

  private handleDeltaEvent(payload: DeltaPayload): void {
    if (payload.op_id) {
      if (this.seenOpIds.has(payload.op_id)) return;
      this.seenOpIds.add(payload.op_id);
      if (this.seenOpIds.size > 500) {
        const oldest = this.seenOpIds.values().next().value;
        if (oldest) this.seenOpIds.delete(oldest);
      }
    }
    this.store.latestSeq = Math.max(this.store.latestSeq, payload.seq_id);
    void this.store.bootstrap();
    if (payload.thread_id && payload.thread_id === this.store.selectedThreadId) {
      void this.store.selectThread(payload.thread_id);
    }
  }

  private async pollDeltas(): Promise<void> {
    if (this.pollingInFlight || !this.store.isAuthenticated) return;
    this.pollingInFlight = true;
    try {
      if (this.store.pendingSyncCount > 0 || this.store.isOffline) {
        await this.store.flushOutbox();
      }
      const res = await callMailApi<DeltasResponse>(
        "get_deltas",
        { since_seq: this.store.latestSeq },
        "GET",
      );
      if (res.events.length > 0) {
        const previousSeq = this.store.latestSeq;
        this.store.latestSeq = Math.max(this.store.latestSeq, res.latest_seq);
        await this.store.bootstrap();
        if (this.store.selectedThreadId) {
          const touchedActive = res.events.some((e) => e.thread_id === this.store.selectedThreadId);
          if (touchedActive) {
            await this.store.selectThread(this.store.selectedThreadId, undefined, false);
          }
        }
        if (previousSeq > 0) {
          const inbound = res.events.find(
            (e) => e.event_type === "inbound_message" || e.event_type === "comment_added",
          );
          if (inbound) {
            const row = this.store.conversations.find((c) => c.thread_id === inbound.thread_id);
            const title =
              inbound.event_type === "comment_added"
                ? "New team note"
                : row?.subject || "New message";
            const body =
              inbound.event_type === "comment_added"
                ? row?.subject || "A teammate commented on a conversation."
                : row?.snippet || "You have a new message.";
            void getPlatform().notify(title, body, inbound.thread_id);
          }
        }
      }
    } catch {
      // Transient network errors should not disrupt desktop usage.
    } finally {
      this.pollingInFlight = false;
    }
  }

  joinAccount(emailAccount: string): void {
    this.socket?.emit("mailclient:join_account", emailAccount);
  }

  joinThread(threadId: string): void {
    if (this.joinedThread && this.joinedThread !== threadId) {
      this.socket?.emit("mailclient:leave_thread", this.joinedThread);
    }
    this.joinedThread = threadId;
    this.socket?.emit("mailclient:join_thread", threadId);
  }

  disconnect(): void {
    if (this.pollTimer !== null) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    if (this.onlineHandler && typeof window !== "undefined") {
      window.removeEventListener("online", this.onlineHandler);
      this.onlineHandler = null;
    }
    if (this.joinedThread) {
      this.socket?.emit("mailclient:leave_thread", this.joinedThread);
      this.joinedThread = null;
    }
    this.socket?.disconnect();
    this.socket = null;
  }
}
