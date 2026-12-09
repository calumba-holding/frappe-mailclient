import type {
  AgentRpcReplyPayload,
  AgentRpcRequest,
  DesktopMenuAction,
  FlushOutboxResult,
  HttpFetchRequest,
  HttpFetchResponse,
  MailboxUpdatedEvent,
  MailtoPayload,
  PlatformBridge,
  SyncStatusEvent,
} from "@/platform/types";

const BASE_DOCUMENT_TITLE = "Frappe Mailclient";

export function createWebPlatformBridge(): PlatformBridge {
  return {
    kind: "web",
    isNativeMac: false,
    offlineStore: null,

    getBaseUrl(): string {
      return "";
    },

    async getSavedServerUrl(): Promise<string> {
      return "";
    },

    async getRecentServerUrls(): Promise<readonly string[]> {
      return [];
    },

    async setServerUrl(): Promise<string> {
      return "";
    },

    async setActiveProfile(): Promise<void> {
      // Browser manages Frappe session directly.
    },

    async clearActiveProfile(): Promise<void> {
      // Browser manages Frappe session directly.
    },

    async clearServerSession(): Promise<void> {
      // Browser manages Frappe session cookies directly.
    },

    async setWebviewReady(): Promise<void> {
      // Desktop-only readiness signal.
    },

    async triggerSyncOutbox(): Promise<FlushOutboxResult> {
      return { synced: 0, pending: 0, conflicts: 0, is_offline: false };
    },

    resolveUrl(pathOrUrl: string): string {
      return pathOrUrl;
    },

    async httpFetch(req: HttpFetchRequest): Promise<HttpFetchResponse> {
      const response = await fetch(req.url, {
        method: req.method,
        ...(req.headers ? { headers: req.headers } : {}),
        credentials: "include",
        ...(req.body !== undefined ? { body: req.body } : {}),
      });
      const bodyText = await response.text();
      const headers: Record<string, string> = {};
      response.headers.forEach((value, key) => {
        headers[key.toLowerCase()] = value;
      });
      return {
        status: response.status,
        ok: response.ok,
        bodyText,
        headers,
      };
    },

    async setUnreadBadge(count: number): Promise<void> {
      if (typeof document === "undefined") return;
      document.title = count > 0 ? `(${count}) ${BASE_DOCUMENT_TITLE}` : BASE_DOCUMENT_TITLE;
    },

    async notify(title: string, body: string): Promise<void> {
      if (typeof window === "undefined" || !("Notification" in window)) return;
      if (Notification.permission === "granted") {
        const notice = new Notification(title, { body });
        void notice;
      }
    },

    async openExternal(url: string): Promise<void> {
      if (typeof window === "undefined") return;
      window.open(url, "_blank", "noopener");
    },

    onMenuAction(_handler: (action: DesktopMenuAction) => void): () => void {
      return () => undefined;
    },

    onMailto(_handler: (payload: MailtoPayload) => void): () => void {
      return () => undefined;
    },

    onNotificationClick(_handler: (threadId: string) => void): () => void {
      return () => undefined;
    },

    onAgentRpc(_handler: (req: AgentRpcRequest) => void): () => void {
      return () => undefined;
    },

    async replyAgentRpc(_reply: AgentRpcReplyPayload): Promise<void> {
      // Desktop-only local MCP control bridge.
    },

    onSyncStatus(_handler: (status: SyncStatusEvent) => void): () => void {
      return () => undefined;
    },

    onMailboxUpdated(_handler: (event: MailboxUpdatedEvent) => void): () => void {
      return () => undefined;
    },

    onSessionExpired(_handler: () => void): () => void {
      return () => undefined;
    },
  };
}
