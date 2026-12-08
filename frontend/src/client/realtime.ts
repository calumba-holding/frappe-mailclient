import { io, type Socket } from "socket.io-client";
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

export class MailRealtimeClient {
  private socket: Socket | null = null;
  private joinedThread: string | null = null;
  private readonly seenOpIds = new Set<string>();
  private readonly store: ReturnType<typeof useMailStore>;

  constructor(store: ReturnType<typeof useMailStore>) {
    this.store = store;
  }

  connect(): void {
    if (this.socket) return;
    const win = window as unknown as { mailclientBoot?: { socketio_url?: string } };
    const url = win.mailclientBoot?.socketio_url;
    if (!url) return;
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
    });

    this.socket = socket;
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
    if (this.joinedThread) {
      this.socket?.emit("mailclient:leave_thread", this.joinedThread);
      this.joinedThread = null;
    }
    this.socket?.disconnect();
    this.socket = null;
  }
}
