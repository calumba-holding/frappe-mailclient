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

export interface PlatformBridge {
  readonly kind: PlatformKind;
  readonly isNativeMac: boolean;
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
