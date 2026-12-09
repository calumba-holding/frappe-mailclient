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

export interface OfflineOutboxOpInput {
  readonly op_id: string;
  readonly op_name: string;
  readonly method: "POST";
  readonly params: Record<string, unknown>;
  readonly via: string;
}

export interface OfflineOutboxOpRecord extends OfflineOutboxOpInput {
  readonly created_at: number;
  readonly attempts: number;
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
  searchFts(serverUrl: string, user: string, query: string, limit?: number): Promise<readonly string[]>;
  enqueueOp(serverUrl: string, user: string, op: OfflineOutboxOpInput): Promise<number>;
  listOutbox(serverUrl: string, user: string): Promise<readonly OfflineOutboxOpRecord[]>;
  removeOutboxOp(opId: string): Promise<void>;
  markOutboxError(opId: string, errorMsg: string): Promise<void>;
  clearScope(serverUrl: string, user: string): Promise<void>;
}

export interface PlatformBridge {
  readonly kind: PlatformKind;
  readonly isNativeMac: boolean;
  readonly offlineStore: OfflineStore | null;
  getBaseUrl(): string;
  getSavedServerUrl(): Promise<string>;
  getRecentServerUrls(): Promise<readonly string[]>;
  setServerUrl(url: string): Promise<string>;
  clearServerSession(): Promise<void>;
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
  const params = new URLSearchParams(rawQuery);
  const toParam = params.get("to") || "";
  const decodedRecipients = decodeURIComponent(rawRecipients).trim();
  const to = [decodedRecipients, toParam.trim()].filter(Boolean).join(", ");
  return {
    to,
    subject: params.get("subject") || "",
    body: params.get("body") || "",
  };
}
