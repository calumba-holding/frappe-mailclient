import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import {
  normalizeServerUrl,
  parseMailtoUri,
  type AgentRpcReplyPayload,
  type AgentRpcRequest,
  type DesktopMenuAction,
  type FlushOutboxResult,
  type HttpFetchRequest,
  type HttpFetchResponse,
  type MailboxUpdatedEvent,
  type MailtoPayload,
  type OfflineConversationPage,
  type OfflineConversationQuery,
  type OfflineOutboxOpInput,
  type OfflineOutboxOpRecord,
  type OfflineSearchHits,
  type OfflineSnapshotData,
  type OfflineSnapshotSaveInput,
  type OfflineStore,
  type PlatformBridge,
  type PlatformKind,
  type RealtimeEvent,
  type SyncStatusEvent,
} from "@/platform/types";

interface RustHttpResponse {
  readonly status: number;
  readonly ok: boolean;
  readonly body_text: string;
  readonly headers: Record<string, string>;
}

interface SavedServerConfig {
  readonly server_url: string;
  readonly recent_urls: readonly string[];
}

const VALID_MENU_ACTIONS: ReadonlySet<string> = new Set<DesktopMenuAction>([
  "compose",
  "settings",
  "command_palette",
  "toggle_sidebar",
  "refresh",
  "go_inbox",
  "go_proposals",
  "go_todos",
  "go_snoozed",
  "go_archived",
  "go_trashed",
  "go_sent",
  "go_junk",
  "switch_server",
  "logout",
]);

export function isTauriRuntime(): boolean {
  if (typeof window === "undefined") return false;
  return isTauri();
}

function listenTauriEvent<T>(eventName: string, handler: (payload: T) => void): () => void {
  let active = true;
  let unlisten: UnlistenFn | null = null;
  void (async () => {
    try {
      const fn = await listen<T>(eventName, (evt) => {
        if (active) {
          handler(evt.payload);
        }
      });
      if (active) {
        unlisten = fn;
      } else {
        fn();
      }
    } catch {
      // Event channel unavailable in test/mocked runtimes.
    }
  })();
  return () => {
    active = false;
    if (unlisten) {
      unlisten();
      unlisten = null;
    }
  };
}

function detectPlatformKind(): PlatformKind {
  if (typeof navigator === "undefined") return "desktop";
  const ua = (navigator.userAgent || "").toLowerCase();
  if (ua.includes("iphone") || ua.includes("ipad") || ua.includes("android")) {
    return "mobile";
  }
  return "desktop";
}

function detectMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  const platformStr = (navigator.platform || navigator.userAgent || "").toLowerCase();
  return platformStr.includes("mac") && detectPlatformKind() === "desktop";
}

export function createTauriPlatformBridge(): PlatformBridge {
  let currentBaseUrl = "";
  let cachedRecentUrls: readonly string[] = [];

  const offlineStore: OfflineStore = {
    async loadSnapshot(serverUrl: string, user?: string | null): Promise<OfflineSnapshotData | null> {
      try {
        return await invoke<OfflineSnapshotData | null>("offline_load_snapshot", {
          serverUrl,
          user: user ?? null,
        });
      } catch {
        return null;
      }
    },

    async saveSnapshot(
      serverUrl: string,
      user: string,
      snapshot: OfflineSnapshotSaveInput,
    ): Promise<void> {
      try {
        await invoke<void>("offline_save_snapshot", { serverUrl, user, snapshot });
      } catch {
        // Non-fatal offline cache write failure.
      }
    },

    async saveDetail(
      serverUrl: string,
      user: string,
      threadId: string,
      detail: unknown,
      bodyText: string,
    ): Promise<void> {
      try {
        await invoke<void>("offline_save_detail", {
          serverUrl,
          user,
          threadId,
          detail,
          bodyText,
        });
      } catch {
        // Non-fatal offline cache write failure.
      }
    },

    mergeSavedDraft(serverUrl: string, user: string, threadId: string, draft: unknown): Promise<unknown | null> {
      return invoke<unknown | null>("offline_merge_saved_draft", { serverUrl, user, threadId, draft });
    },

    async getDetail(serverUrl: string, user: string, threadId: string): Promise<unknown | null> {
      try {
        return await invoke<unknown | null>("offline_get_detail", { serverUrl, user, threadId });
      } catch {
        return null;
      }
    },

    async searchRows(serverUrl: string, user: string, query: string, limit: number): Promise<OfflineSearchHits> {
      try {
        return await invoke<OfflineSearchHits>("offline_search_rows", { serverUrl, user, query, limit });
      } catch {
        return { thread_ids: [], rows: [] };
      }
    },

    queryConversations(
      serverUrl: string,
      user: string,
      q: OfflineConversationQuery,
    ): Promise<OfflineConversationPage> {
      return invoke<OfflineConversationPage>("offline_query_conversations", {
        serverUrl,
        user,
        folder: q.folder,
        emailAccount: q.emailAccount,
        query: q.query,
        before: q.before,
        limit: q.limit,
      });
    },

    async enqueueOp(serverUrl: string, user: string, op: OfflineOutboxOpInput): Promise<number> {
      return invoke<number>("offline_enqueue_op", { serverUrl, user, op });
    },

    async listOutbox(serverUrl: string, user: string): Promise<readonly OfflineOutboxOpRecord[]> {
      try {
        return await invoke<OfflineOutboxOpRecord[]>("offline_list_outbox", { serverUrl, user });
      } catch {
        return [];
      }
    },

    async removeOutboxOp(opId: string): Promise<void> {
      await invoke<void>("offline_remove_outbox_op", { opId });
    },

    async retryConflicts(serverUrl: string, user: string): Promise<number> {
      try {
        return await invoke<number>("offline_retry_conflicts", { serverUrl, user });
      } catch {
        return 0;
      }
    },

    async discardConflicts(serverUrl: string, user: string): Promise<number> {
      try {
        return await invoke<number>("offline_discard_conflicts", { serverUrl, user });
      } catch {
        return 0;
      }
    },

    async clearScope(
      serverUrl: string,
      user: string,
      preserveOutbox = false,
    ): Promise<void> {
      try {
        await invoke<void>("offline_clear_scope", { serverUrl, user, preserveOutbox });
      } catch {
        // Best-effort local SQLite cleanup on logout.
      }
    },
  };

  return {
    kind: detectPlatformKind(),
    isNativeMac: detectMacPlatform(),
    offlineStore,
    realtime: {
      listen: (handler) => listen<RealtimeEvent>("mailclient://realtime", ({ payload }) => handler(payload)),
      update: (state) => invoke<void>("realtime_update", { ...state }),
    },

    getBaseUrl(): string {
      return currentBaseUrl;
    },

    async getSavedServerUrl(): Promise<string> {
      try {
        const cfg = await invoke<SavedServerConfig>("get_server_config");
        currentBaseUrl = normalizeServerUrl(cfg.server_url || "");
        cachedRecentUrls = Array.isArray(cfg.recent_urls)
          ? cfg.recent_urls.map((u) => normalizeServerUrl(u)).filter(Boolean)
          : [];
        return currentBaseUrl;
      } catch {
        return currentBaseUrl;
      }
    },

    async getRecentServerUrls(): Promise<readonly string[]> {
      if (cachedRecentUrls.length > 0) return cachedRecentUrls;
      await this.getSavedServerUrl();
      return cachedRecentUrls;
    },

    async setServerUrl(url: string): Promise<string> {
      const normalized = normalizeServerUrl(url);
      if (!normalized) {
        throw new Error(
          "Enter a valid https:// Frappe server URL (http:// is allowed only for localhost).",
        );
      }
      const cfg = await invoke<SavedServerConfig>("set_server_url", { url: normalized });
      currentBaseUrl = normalizeServerUrl(cfg.server_url || normalized);
      cachedRecentUrls = Array.isArray(cfg.recent_urls)
        ? cfg.recent_urls.map((u) => normalizeServerUrl(u)).filter(Boolean)
        : [currentBaseUrl];
      return currentBaseUrl;
    },

    async setActiveProfile(serverUrl: string, user: string, csrfToken: string): Promise<void> {
      try {
        await invoke<number>("set_active_profile", { serverUrl, user, csrfToken });
      } catch {
        // Non-fatal in mocked runtimes.
      }
    },

    async clearActiveProfile(): Promise<void> {
      try {
        await invoke<void>("clear_active_profile");
      } catch {
        // Non-fatal in mocked runtimes.
      }
    },

    async clearServerSession(origin?: string): Promise<void> {
      try {
        await invoke<void>("clear_session_cookies", { origin: origin ?? null });
      } catch {
        // Best-effort cookie clear on logout.
      }
    },

    async setWebviewReady(ready: boolean): Promise<void> {
      try {
        await invoke<void>("set_webview_ready", { ready });
      } catch {
        // Non-fatal on mobile or non-desktop targets.
      }
    },

    async triggerSyncOutbox(ignoreBackoff = true): Promise<FlushOutboxResult> {
      try {
        return await invoke<FlushOutboxResult>("trigger_sync_outbox", { ignoreBackoff });
      } catch {
        return { synced: 0, pending: 0, conflicts: 0, is_offline: true };
      }
    },

    resolveUrl(pathOrUrl: string): string {
      if (!pathOrUrl) return "";
      if (pathOrUrl.startsWith("http://") || pathOrUrl.startsWith("https://")) {
        return pathOrUrl;
      }
      if (!currentBaseUrl) return pathOrUrl;
      const suffix = pathOrUrl.startsWith("/") ? pathOrUrl : `/${pathOrUrl}`;
      return `${currentBaseUrl}${suffix}`;
    },

    async httpFetch(req: HttpFetchRequest): Promise<HttpFetchResponse> {
      const resolvedUrl = this.resolveUrl(req.url);
      const res = await invoke<RustHttpResponse>("frappe_http_request", {
        request: {
          url: resolvedUrl,
          method: req.method,
          headers: req.headers ?? {},
          body: req.body ?? null,
        },
      });
      return {
        status: res.status,
        ok: res.ok,
        bodyText: res.body_text,
        headers: res.headers ?? {},
      };
    },

    async setUnreadBadge(count: number): Promise<void> {
      try {
        await invoke<void>("set_unread_badge", { count: Math.max(0, Math.floor(count)) });
      } catch {
        // Non-fatal if OS badge API is unavailable.
      }
    },

    async notify(title: string, body: string): Promise<void> {
      try {
        await invoke<void>("send_native_notification", { title, body });
      } catch {
        // Non-fatal if notification permission has not been granted.
      }
    },

    async openExternal(url: string): Promise<void> {
      const resolved = this.resolveUrl(url);
      if (!resolved) return;
      try {
        await invoke<void>("open_external_url", { url: resolved });
      } catch {
        window.open(resolved, "_blank", "noopener");
      }
    },

    onMenuAction(handler: (action: DesktopMenuAction) => void): () => void {
      return listenTauriEvent<string>("mailclient://menu-action", (raw) => {
        if (VALID_MENU_ACTIONS.has(raw)) {
          handler(raw as DesktopMenuAction);
        }
      });
    },

    onMailto(handler: (payload: MailtoPayload) => void): () => void {
      const unlisten = listenTauriEvent<string>("mailclient://mailto", (raw) => {
        if (raw) {
          handler(parseMailtoUri(raw));
        }
      });
      void (async () => {
        try {
          const pending = await invoke<string | null>("take_pending_mailto");
          if (pending) {
            handler(parseMailtoUri(pending));
          }
        } catch {
          // Ignore if no pending mailto or command unavailable.
        }
      })();
      return unlisten;
    },

    onNotificationClick(handler: (threadId: string) => void): () => void {
      return listenTauriEvent<string>("mailclient://notification-click", (threadId) => {
        if (threadId) {
          handler(threadId);
        }
      });
    },

    onAgentRpc(handler: (req: AgentRpcRequest) => void): () => void {
      return listenTauriEvent<AgentRpcRequest>("mailclient://agent-rpc", (req) => {
        if (req && typeof req.id === "string" && typeof req.method === "string") {
          handler(req);
        }
      });
    },

    async replyAgentRpc(reply: AgentRpcReplyPayload): Promise<void> {
      await invoke<void>("agent_rpc_reply", {
        reply: {
          id: reply.id,
          ok: reply.ok,
          result: reply.result ?? null,
          error: reply.error ?? null,
        },
      });
    },

    onSyncStatus(handler: (status: SyncStatusEvent) => void): () => void {
      return listenTauriEvent<SyncStatusEvent>("mailclient://sync-status", (status) => {
        if (status && typeof status.authenticated === "boolean") {
          handler(status);
        }
      });
    },

    onMailboxUpdated(handler: (event: MailboxUpdatedEvent) => void): () => void {
      return listenTauriEvent<MailboxUpdatedEvent>("mailclient://mailbox-updated", (evt) => {
        if (evt) {
          handler(evt);
        }
      });
    },

    onSessionExpired(handler: () => void): () => void {
      return listenTauriEvent<unknown>("mailclient://session-expired", () => {
        handler();
      });
    },
  };
}
