import { ref, watch, watchEffect } from "vue";
import { io, type Socket } from "socket.io-client";
import { getBootPayload } from "@/client/api";
import { getPlatform } from "@/platform";
import type { DesktopRealtime, RealtimeUpdate } from "@/platform/types";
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
  private readonly visible = ref(true);
  private readonly focusedReply = ref<string | null>(null);
  private stopDesktop: (() => void) | null = null;
  private sendTyping: ((active: boolean) => void) | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | undefined;
  private lastTyping = 0;
  private readonly typingTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly seenOpIds = new Set<string>();
  private readonly store: ReturnType<typeof useMailStore>;

  constructor(store: ReturnType<typeof useMailStore>) {
    this.store = store;
  }

  connect(openSocket: typeof io = io): void {
    const platform = getPlatform();
    this.onVisibility();
    window.document.addEventListener("visibilitychange", this.onVisibility);
    if (platform.kind === "desktop" && platform.realtime && !this.stopDesktop) {
      this.stopDesktop = this.watchDesktop(platform.realtime);
    }
    if (!this.socket && platform.kind === "web") {
      const { socketio_url, sitename } = getBootPayload();
      const url = socketio_url || (sitename ? `${window.location.origin}/${sitename}` : "");
      if (url) {
        const socket = openSocket(url, {
          path: "/socket.io",
          transports: ["websocket", "polling"],
          withCredentials: true,
          // Keep retrying through long outages with Socket.IO exponential backoff.
          reconnectionDelayMax: 60_000,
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

  private readonly onVisibility = () => {
    this.visible.value = !window.document.hidden;
    if (!this.visible.value) this.focusedReply.value = null;
  };

  private visibleThread(): string | null {
    const store = this.store;
    if (!this.visible.value || !store.isAuthenticated) return null;
    const reply = store.composeSession?.threadId;
    const composing = store.showComposer && (
      store.isMobileViewport || !store.composerMinimized || (reply && this.focusedReply.value === reply)
    );
    if (!composing) {
      if (store.imapFolder) return null;
      if (store.isMobileViewport && !store.mobileReaderOpen) return null;
      if (!store.isMobileViewport && store.settings.readerLayout === "modal" && !store.modalReaderOpen) return null;
    }
    const id = composing ? reply : store.selectedThreadId;
    if (!id) return null;
    const account = store.conversations.find((row) => row.thread_id === id)?.email_account
      ?? store.detailCache[id]?.thread.email_account;
    return account && store.enabledAccounts.some((item) => item.name === account) ? id : null;
  }

  typing(threadId: string, active: boolean): void {
    if (!active) {
      if (threadId === this.visibleThread()) this.stopTyping();
      if (threadId === this.focusedReply.value) this.focusedReply.value = null;
      return;
    }
    // A docked reply can belong to a different conversation than the reader.
    if (this.store.showComposer && this.store.composeSession?.threadId === threadId) {
      this.focusedReply.value = threadId;
    }
    if (!this.sendTyping || threadId !== this.visibleThread()) return;
    // Broadcast only a boolean. Repeated input renews the lease without a packet per keystroke.
    const now = Date.now();
    if (!this.idleTimer || now - this.lastTyping >= 2000) {
      this.sendTyping(true);
      this.lastTyping = now;
    }
    clearTimeout(this.idleTimer);
    this.idleTimer = setTimeout(() => this.stopTyping(), 3000);
  }

  private stopTyping(): void {
    if (!this.idleTimer) return;
    clearTimeout(this.idleTimer);
    this.idleTimer = undefined;
    this.sendTyping?.(false);
  }

  private clearActivity(): void {
    this.stopTyping();
    for (const timeout of this.typingTimers.values()) clearTimeout(timeout);
    this.typingTimers.clear();
    this.store.presenceByThread = {};
    this.store.typingByThread = {};
  }

  private presence({ thread_id, viewers }: PresencePayload): void {
    const others = new Set(viewers);
    others.delete(this.store.currentUser);
    this.store.presenceByThread = { [thread_id]: [...others] };
    for (const user of this.typingTimers.keys()) {
      if (!others.has(user)) this.remoteTyping({ thread_id, user, typing: false });
    }
  }

  private remoteTyping({ thread_id, user, typing }: TypingPayload): void {
    if (!user || user === this.store.currentUser) return;
    clearTimeout(this.typingTimers.get(user));
    if (typing) {
      // A lost stop event must not leave the reader permanently showing "typing".
      this.typingTimers.set(user, setTimeout(() => {
        this.remoteTyping({ thread_id, user, typing: false });
      }, 6000));
    } else {
      this.typingTimers.delete(user);
    }
    this.store.typingByThread = { [thread_id]: [...this.typingTimers.keys()] };
  }

  private watchDesktop(bridge: DesktopRealtime): () => void {
    let current: RealtimeUpdate | null = null;
    let unsubscribe: (() => void) | undefined;
    let disposed = false;
    const ready = bridge.listen((event) => {
      if (event.session_id !== current?.sessionId || event.thread_id !== current.threadId) return;
      if (event.kind === "presence") this.presence(event);
      else if (event.kind === "typing") this.remoteTyping(event);
      else this.clearActivity();
    }).then((unlisten) => {
      if (disposed) unlisten();
      else unsubscribe = unlisten;
      return !disposed;
    }).catch(() => false);
    // Register the listener before the first join. A queued update for an older
    // session must not reopen that thread after a navigation or account switch.
    let active: RealtimeUpdate | null = null;
    let pending = Promise.resolve();
    async function update(state: RealtimeUpdate | null): Promise<void> {
      if (!await ready) return;
      if (state) {
        if (current?.sessionId !== state.sessionId) return;
        await bridge.update(state);
      } else if (active) {
        // A rapid switch can skip a queued join. Leave the session Rust actually received.
        await bridge.update({ ...active, threadId: null, typing: false });
      }
      active = state;
    }
    function send(state: RealtimeUpdate | null): void {
      pending = pending.then(() => update(state)).catch(() => {
        // Live indicators are optional. The native sync engine continues offline.
      });
    }
    const leave = () => {
      this.sendTyping = null;
      this.clearActivity();
      if (current) send(null);
      current = null;
    };
    const stop = watch(
      [() => this.store.serverUrl, () => this.store.currentUser, () => this.visibleThread()],
      ([serverUrl, user, threadId]) => {
        if (!serverUrl || !user || user === "Guest" || !threadId) {
          leave();
          return;
        }
        this.sendTyping = null;
        this.clearActivity();
        const state = {
          serverUrl, user, threadId, sitename: getBootPayload().sitename,
          sessionId: crypto.randomUUID(), typing: false,
        };
        current = state;
        this.sendTyping = (typing) => send({ ...state, typing });
        send(state);
      },
      { immediate: true, flush: "sync" },
    );
    return () => {
      stop();
      leave();
      disposed = true;
      unsubscribe?.();
    };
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
    let joined = false;
    let stopThread: (() => void) | undefined;
    let stop: (() => void) | undefined;

    socket.on("connect", () => {
      // A new connection has no room memberships. Use the latest selections,
      // including any changes made while the network was down.
      const current = watchEffect(async () => {
        const enabled = new Set(this.store.enabledAccounts.map((account) => account.name));
        for (const name of accounts) {
          if (!enabled.has(name)) socket.emit("mailclient:leave_account", name);
        }
        const joining = [...enabled].filter((name) => !accounts.has(name));
        accounts = enabled;
        // A change can arrive between the list read and the server granting
        // membership. Refresh once after the new subscriptions are active.
        if (!joining.length) return;
        await Promise.allSettled(joining.map((name) =>
          socket.timeout(10_000).emitWithAck("mailclient:join_account", name)));
        if (socket.connected && stop === current && joining.some((name) => accounts.has(name))) {
          await this.refresh(thread);
        }
      });
      stop = current;
      stopThread = watch(() => this.visibleThread(), (next) => {
        this.clearActivity();
        if (thread) socket.emit("mailclient:leave_thread", thread);
        joined = false;
        thread = next;
        this.sendTyping = (active) => {
          if (joined && thread && socket.connected) {
            socket.emit(active ? "mailclient:typing_start" : "mailclient:typing_stop", thread);
          }
        };
        if (thread) socket.emit("mailclient:join_thread", thread);
      }, { immediate: true, flush: "sync" });
    });
    socket.on("disconnect", () => {
      stop?.();
      stopThread?.();
      accounts.clear();
      thread = null;
      this.sendTyping = null;
      this.clearActivity();
    });
    socket.on("mailclient:presence", (payload: PresencePayload) => {
      if (payload.thread_id !== thread) return;
      this.presence(payload);
      if (!joined) {
        joined = true;
        if (this.idleTimer) this.sendTyping?.(true);
      }
    });
    socket.on("mailclient:typing", (payload: TypingPayload) => {
      if (payload.thread_id === thread) this.remoteTyping(payload);
    });
    socket.on("mailclient:delta", (payload: DeltaPayload) => {
      if (!socket.connected || (payload.email_account && !accounts.has(payload.email_account))) return;
      void this.handleDeltaEvent(payload);
    });
  }

  disconnect(): void {
    window.document.removeEventListener("visibilitychange", this.onVisibility);
    this.stopDesktop?.();
    this.stopDesktop = null;
    this.stopTyping();
    if (this.onlineHandler && typeof window !== "undefined") {
      window.removeEventListener("online", this.onlineHandler);
      this.onlineHandler = null;
    }
    this.socket?.disconnect();
    this.socket?.removeAllListeners();
    this.socket = null;
  }
}
