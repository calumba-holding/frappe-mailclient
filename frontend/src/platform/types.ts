export type PlatformKind = "web" | "desktop" | "mobile";

export interface HttpFetchRequest {
  readonly url: string;
  readonly method: "GET" | "POST" | "PUT" | "DELETE";
  readonly headers?: Record<string, string>;
  readonly body?: string;
}

export interface HttpFetchResponse {
  readonly status: number;
  readonly ok: boolean;
  readonly bodyText: string;
  readonly headers: Record<string, string>;
}

export interface MailtoPayload {
  readonly to: string;
  readonly subject: string;
  readonly body: string;
}

export type DesktopMenuAction =
  | "compose"
  | "settings"
  | "command_palette"
  | "toggle_sidebar"
  | "refresh"
  | "go_inbox"
  | "go_proposals"
  | "go_todos"
  | "go_snoozed"
  | "go_archived"
  | "go_trashed"
  | "go_sent"
  | "go_junk"
  | "switch_server"
  | "logout";

export interface AgentRpcRequest {
  readonly id: string;
  readonly method: string;
  readonly params: Record<string, unknown>;
}

export interface AgentRpcReplyPayload {
  readonly id: string;
  readonly ok: boolean;
  readonly result?: unknown;
  readonly error?: string;
}

export interface SyncStatusEvent {
  readonly authenticated: boolean;
  readonly server_url: string;
  readonly user: string;
  readonly is_offline: boolean;
  readonly syncing: boolean;
  readonly pending_outbox_count: number;
  readonly conflict_outbox_count: number;
  readonly latest_seq: number;
}

export interface MailboxUpdatedEvent {
  readonly server_url: string;
  readonly user: string;
  readonly touched_threads: readonly string[];
  readonly latest_seq: number;
  readonly reason: string;
}

export interface FlushOutboxResult {
  readonly synced: number;
  readonly pending: number;
  readonly conflicts: number;
  readonly is_offline: boolean;
}

export interface OfflineSnapshotData {
  readonly server_url: string;
  readonly user: string;
  readonly boot: Record<string, unknown> | null;
  readonly accounts: readonly unknown[];
  readonly conversations: readonly unknown[];
  readonly details: Record<string, unknown>;
  readonly proposals: readonly unknown[];
  readonly todos: readonly unknown[];
  readonly imap_configs: Record<string, unknown>;
  readonly latest_seq: number;
  readonly pending_outbox_count: number;
  readonly conflict_outbox_count: number;
  readonly updated_at: number;
}

export interface OfflineSnapshotSaveInput {
  readonly boot: Record<string, unknown> | null;
  readonly accounts: readonly unknown[];
  readonly conversations: readonly unknown[];
  readonly proposals: readonly unknown[];
  readonly todos: readonly unknown[];
  readonly imap_configs: Record<string, unknown>;
  readonly latest_seq: number;
}

/** Keyset position in the newest-first conversation order. */
export interface OfflinePageCursor {
  readonly last_message_at: string;
  readonly thread_id: string;
}

export interface OfflineConversationQuery {
  readonly folder: string;
  readonly emailAccount: string | null;
  readonly query: string | null;
  readonly before: OfflinePageCursor | null;
  readonly limit: number;
}

export interface OfflineConversationPage {
  readonly rows: readonly unknown[];
  readonly next_before: OfflinePageCursor | null;
}

export interface OfflineSearchHits {
  readonly thread_ids: readonly string[];
  readonly rows: readonly unknown[];
}

export interface OfflineOutboxOpInput {
  readonly op_id: string;
  readonly op_name: string;
  readonly method: "POST";
  readonly params: Record<string, unknown>;
  readonly via: string;
}

export interface OfflineOutboxOpRecord extends OfflineOutboxOpInput {
  readonly status: "pending" | "conflict";
  readonly created_at: number;
  readonly attempts: number;
  readonly next_retry_at: number;
  readonly last_error: string;
}

export interface OfflineStore {
  loadSnapshot(serverUrl: string, user?: string | null): Promise<OfflineSnapshotData | null>;
  saveSnapshot(serverUrl: string, user: string, snapshot: OfflineSnapshotSaveInput): Promise<void>;
  saveDetail(
    serverUrl: string,
    user: string,
    threadId: string,
    detail: unknown,
    bodyText: string,
  ): Promise<void>;
  getDetail(serverUrl: string, user: string, threadId: string): Promise<unknown | null>;
  /** Rejects on a write failure, unlike the best-effort cache writes. */
  mergeSavedDraft(serverUrl: string, user: string, threadId: string, draft: unknown): Promise<unknown | null>;
  searchRows(serverUrl: string, user: string, query: string, limit: number): Promise<OfflineSearchHits>;
  queryConversations(serverUrl: string, user: string, query: OfflineConversationQuery): Promise<OfflineConversationPage>;
  enqueueOp(serverUrl: string, user: string, op: OfflineOutboxOpInput): Promise<number>;
  listOutbox(serverUrl: string, user: string): Promise<readonly OfflineOutboxOpRecord[]>;
  removeOutboxOp(opId: string): Promise<void>;
  retryConflicts(serverUrl: string, user: string): Promise<number>;
  discardConflicts(serverUrl: string, user: string): Promise<number>;
  clearScope(serverUrl: string, user: string, preserveOutbox?: boolean): Promise<void>;
}

export interface RealtimeUpdate {
  readonly sessionId: string;
  readonly serverUrl: string;
  readonly user: string;
  readonly sitename: string;
  readonly threadId: string | null;
  readonly typing: boolean;
}

export type RealtimeEvent = { session_id: string; thread_id: string } & (
  | { kind: "presence"; viewers: string[] }
  | { kind: "typing"; user: string; typing: boolean }
  | { kind: "disconnect" }
);

export interface DesktopRealtime {
  listen(handler: (event: RealtimeEvent) => void): Promise<() => void>;
  update(state: RealtimeUpdate): Promise<void>;
}

export interface PlatformBridge {
  readonly realtime?: DesktopRealtime;
  readonly kind: PlatformKind;
  readonly isNativeMac: boolean;
  readonly offlineStore: OfflineStore | null;
  getBaseUrl(): string;
  getSavedServerUrl(): Promise<string>;
  getRecentServerUrls(): Promise<readonly string[]>;
  setServerUrl(url: string): Promise<string>;
  setActiveProfile(serverUrl: string, user: string, csrfToken: string): Promise<void>;
  clearActiveProfile(): Promise<void>;
  clearServerSession(origin?: string): Promise<void>;
  setWebviewReady(ready: boolean): Promise<void>;
  triggerSyncOutbox(ignoreBackoff?: boolean): Promise<FlushOutboxResult>;
  resolveUrl(pathOrUrl: string): string;
  httpFetch(req: HttpFetchRequest): Promise<HttpFetchResponse>;
  setUnreadBadge(count: number): Promise<void>;
  notify(title: string, body: string, threadId?: string): Promise<void>;
  openExternal(url: string): Promise<void>;
  onMenuAction(handler: (action: DesktopMenuAction) => void): () => void;
  onMailto(handler: (payload: MailtoPayload) => void): () => void;
  onNotificationClick(handler: (threadId: string) => void): () => void;
  onAgentRpc(handler: (req: AgentRpcRequest) => void): () => void;
  replyAgentRpc(reply: AgentRpcReplyPayload): Promise<void>;
  onSyncStatus(handler: (status: SyncStatusEvent) => void): () => void;
  onMailboxUpdated(handler: (event: MailboxUpdatedEvent) => void): () => void;
  onSessionExpired(handler: () => void): () => void;
}

function isLoopbackHostname(hostname: string): boolean {
  const lower = hostname.trim().toLowerCase();
  return (
    lower === "localhost" ||
    lower === "127.0.0.1" ||
    lower === "::1" ||
    lower === "[::1]" ||
    lower.endsWith(".localhost")
  );
}

export function normalizeServerUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";

  const hasScheme = trimmed.includes("://");
  const lower = trimmed.toLowerCase();
  const looksLocal =
    lower.startsWith("localhost") ||
    lower.startsWith("127.0.0.1") ||
    lower.includes(".localhost");
  const candidate = hasScheme ? trimmed : `${looksLocal ? "http" : "https"}://${trimmed}`;

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    return "";
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return "";
  }
  if (parsed.protocol === "http:" && !isLoopbackHostname(parsed.hostname)) {
    return "";
  }
  return parsed.origin;
}

export function parseMailtoUri(raw: string): MailtoPayload {
  const trimmed = raw.trim();
  const withoutScheme = trimmed.toLowerCase().startsWith("mailto:")
    ? trimmed.slice("mailto:".length)
    : trimmed;
  const qIdx = withoutScheme.indexOf("?");
  const rawRecipients = qIdx >= 0 ? withoutScheme.slice(0, qIdx) : withoutScheme;
  const rawQuery = qIdx >= 0 ? withoutScheme.slice(qIdx + 1) : "";
  // Mailto uses percent-encoding. A literal plus is part of the address or text.
  const headers = new URLSearchParams();
  for (const [name, value] of new URLSearchParams(rawQuery.replaceAll("+", "%2B"))) {
    headers.append(name.toLowerCase(), value);
  }
  let decodedRecipients = rawRecipients.trim();
  try {
    decodedRecipients = decodeURIComponent(rawRecipients).trim();
  } catch {
    // Keep raw value if malformed percent-encoding.
  }
  const to = [decodedRecipients, ...headers.getAll("to").map((value) => value.trim())].filter(Boolean).join(", ");
  return {
    to,
    subject: headers.get("subject") || "",
    body: headers.get("body") || "",
  };
}
