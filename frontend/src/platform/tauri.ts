import {
  normalizeServerUrl,
  parseMailtoUri,
  type DesktopMenuAction,
  type HttpFetchRequest,
  type HttpFetchResponse,
  type MailtoPayload,
  type PlatformBridge,
} from "@/platform/types";

type TauriUnlistenFn = () => void;

interface TauriEvent<T> {
  readonly payload: T;
}

interface TauriGlobal {
  readonly core?: {
    invoke: <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
  };
  readonly event?: {
    listen: <T>(
      event: string,
      handler: (event: TauriEvent<T>) => void,
    ) => Promise<TauriUnlistenFn>;
  };
}

interface TauriInternals {
  invoke: <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
}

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
  "switch_server",
  "logout",
]);

const TAURI_GLOBAL_KEY = "__TAURI__";
const TAURI_INTERNALS_KEY = "__TAURI_INTERNALS__";

function getTauriGlobal(): TauriGlobal | undefined {
  const host = window as unknown as Record<string, unknown>;
  return host[TAURI_GLOBAL_KEY] as TauriGlobal | undefined;
}

function getTauriInternals(): TauriInternals | undefined {
  const host = window as unknown as Record<string, unknown>;
  return host[TAURI_INTERNALS_KEY] as TauriInternals | undefined;
}

export function isTauriRuntime(): boolean {
  if (typeof window === "undefined") return false;
  return Boolean(getTauriInternals() || getTauriGlobal()?.core);
}

async function invokeTauri<T>(cmd: string, args: Record<string, unknown> = {}): Promise<T> {
  const tauriGlobal = getTauriGlobal();
  if (tauriGlobal?.core?.invoke) {
    return tauriGlobal.core.invoke<T>(cmd, args);
  }
  const internals = getTauriInternals();
  if (internals?.invoke) {
    return internals.invoke<T>(cmd, args);
  }
  throw new Error(`Tauri IPC unavailable for command '${cmd}'.`);
}

function listenTauriEvent<T>(eventName: string, handler: (payload: T) => void): () => void {
  const listen = getTauriGlobal()?.event?.listen;
  if (!listen) {
    return () => undefined;
  }
  let active = true;
  let unlisten: TauriUnlistenFn | null = null;
  void (async () => {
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
  })();
  return () => {
    active = false;
    if (unlisten) {
      unlisten();
      unlisten = null;
    }
  };
}

function detectMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  const platformStr = (navigator.platform || navigator.userAgent || "").toLowerCase();
  return platformStr.includes("mac");
}

export function createTauriPlatformBridge(): PlatformBridge {
  let currentBaseUrl = "";
  let cachedRecentUrls: readonly string[] = [];

  return {
    kind: "desktop",
    isNativeMac: detectMacPlatform(),

    getBaseUrl(): string {
      return currentBaseUrl;
    },

    async getSavedServerUrl(): Promise<string> {
      try {
        const cfg = await invokeTauri<SavedServerConfig>("get_server_config");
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
        throw new Error("Please enter a valid Frappe server URL (for example https://erp.example.com).");
      }
      const cfg = await invokeTauri<SavedServerConfig>("set_server_url", { url: normalized });
      currentBaseUrl = normalizeServerUrl(cfg.server_url || normalized);
      cachedRecentUrls = Array.isArray(cfg.recent_urls)
        ? cfg.recent_urls.map((u) => normalizeServerUrl(u)).filter(Boolean)
        : [currentBaseUrl];
      return currentBaseUrl;
    },

    async clearServerSession(): Promise<void> {
      try {
        await invokeTauri<void>("clear_session_cookies");
      } catch {
        // Best-effort cookie clear on logout.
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
      const res = await invokeTauri<RustHttpResponse>("frappe_http_request", {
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
        await invokeTauri<void>("set_unread_badge", { count: Math.max(0, Math.floor(count)) });
      } catch {
        // Non-fatal if OS badge API is unavailable.
      }
    },

    async notify(title: string, body: string, threadId?: string): Promise<void> {
      try {
        await invokeTauri<void>("send_native_notification", {
          title,
          body,
          threadId: threadId ?? null,
        });
      } catch {
        // Non-fatal if notification permission has not been granted.
      }
    },

    async openExternal(url: string): Promise<void> {
      const resolved = this.resolveUrl(url);
      if (!resolved) return;
      try {
        await invokeTauri<void>("open_external_url", { url: resolved });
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
          const pending = await invokeTauri<string | null>("take_pending_mailto");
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
  };
}
