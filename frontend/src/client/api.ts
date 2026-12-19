import { MAIL_API_BASE, type MailOperationName } from "@/client/generated";
import type { ActorVia, BootPayload, FrappeAppEntry, TeammateSummary } from "@/client/types";
import { getPlatform } from "@/platform";

interface FrappeEnvelope<T> {
  message?: {
    ok: boolean;
    data?: T;
    error?: {
      code: string;
      message: string;
      details?: Record<string, unknown>;
    };
  };
  exc_type?: string;
  exception?: string;
  _server_messages?: string;
}

interface FrappeLoginResponse {
  message?: string;
  full_name?: string;
  verification?: {
    setup?: boolean;
    prompt?: string;
  };
  tmp_id?: string;
  exc_type?: string;
  exception?: string;
  _server_messages?: string;
}

export type FrappeLoginOutcome =
  | { readonly status: "authenticated"; readonly boot: BootPayload }
  | { readonly status: "two_factor_required"; readonly tmpId: string; readonly prompt: string };

export class MailApiError extends Error {
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.code = code;
    this.details = details;
  }
}

const FALLBACK_APPS: readonly FrappeAppEntry[] = [
  {
    name: "mailclient",
    title: "Mail",
    logo: "/assets/mailclient/frontend/favicon.svg",
    route: "/mailclient",
  },
  {
    name: "frappe",
    title: "Frappe Desk",
    logo: "/assets/frappe/images/frappe-framework-logo.svg",
    route: "/app",
  },
];

let runtimeBootOverride: BootPayload | null = null;

function normalizeBootPayload(raw: Partial<BootPayload> | undefined | null): BootPayload {
  const user = raw?.user || "Guest";
  const apps =
    Array.isArray(raw?.apps) && raw.apps.length > 0
      ? raw.apps.filter(
          (item): item is FrappeAppEntry =>
            Boolean(item) &&
            typeof item.name === "string" &&
            typeof item.title === "string" &&
            typeof item.route === "string",
        )
      : FALLBACK_APPS;
  const teammates = Array.isArray(raw?.teammates)
    ? raw.teammates.filter(
        (item): item is TeammateSummary =>
          Boolean(item) && typeof item.name === "string" && typeof item.full_name === "string",
      )
    : [];
  const userSettings =
    raw?.user_settings && typeof raw.user_settings === "object" && !Array.isArray(raw.user_settings)
      ? raw.user_settings
      : {};
  return {
    user,
    user_full_name: raw?.user_full_name || user,
    user_image: raw?.user_image || "",
    brand_name: raw?.brand_name || "Mail",
    brand_logo: raw?.brand_logo || "",
    apps,
    teammates,
    user_settings: userSettings,
    csrf_token: raw?.csrf_token || "",
    sitename: raw?.sitename || "",
    ...(raw?.socketio_url ? { socketio_url: raw.socketio_url } : {}),
  };
}

export function isNetworkError(err: unknown): boolean {
  return err instanceof MailApiError && err.code === "NETWORK_ERROR";
}

export function setRuntimeBootPayload(boot: BootPayload | null): void {
  runtimeBootOverride = boot ? normalizeBootPayload(boot) : null;
  if (typeof window !== "undefined") {
    const win = window as unknown as { mailclientBoot?: BootPayload };
    if (runtimeBootOverride) {
      win.mailclientBoot = runtimeBootOverride;
    } else {
      delete win.mailclientBoot;
    }
  }
}

export function getBootPayload(): BootPayload {
  if (runtimeBootOverride) {
    return runtimeBootOverride;
  }
  const win = window as unknown as { mailclientBoot?: Partial<BootPayload> };
  return normalizeBootPayload(win.mailclientBoot);
}

function parseJsonSafe<T>(text: string): T | null {
  try {
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}

function extractFrappeErrorMessage(raw: Record<string, unknown> | null, fallback: string): string {
  if (!raw) return fallback;
  const serverMessages = raw["_server_messages"];
  if (typeof serverMessages === "string" && serverMessages) {
    const arr = parseJsonSafe<unknown[]>(serverMessages);
    if (Array.isArray(arr) && arr.length > 0) {
      const first = arr[0];
      if (typeof first === "string") {
        const inner = parseJsonSafe<{ message?: string }>(first);
        if (inner?.message) return inner.message;
        return first;
      }
    }
  }
  const msgVal = raw["message"];
  if (typeof msgVal === "string" && msgVal.trim()) {
    return msgVal;
  }
  return fallback;
}

export async function fetchBootContext(): Promise<BootPayload> {
  const raw = await callMailApi<Partial<BootPayload>>("get_boot_context", {}, "GET", "human_ui");
  // The store publishes the boot payload after checking the active profile.
  return normalizeBootPayload(raw);
}

export async function loginWithFrappeCredentials(params: {
  usr?: string;
  pwd?: string;
  tmpId?: string;
  otp?: string;
}): Promise<FrappeLoginOutcome> {
  const platform = getPlatform();
  const payload =
    params.tmpId && params.otp
      ? { cmd: "login", tmp_id: params.tmpId, otp: params.otp }
      : { usr: params.usr ?? "", pwd: params.pwd ?? "" };

  const response = await platform.httpFetch({
    url: `${platform.getBaseUrl()}/api/method/login`,
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  });

  const parsed = parseJsonSafe<FrappeLoginResponse>(response.bodyText);
  if (parsed?.verification && parsed.tmp_id) {
    return {
      status: "two_factor_required",
      tmpId: parsed.tmp_id,
      prompt: parsed.verification.prompt || "Enter the 6-digit verification code from your authenticator.",
    };
  }

  if (!response.ok) {
    const msg = extractFrappeErrorMessage(
      parsed as Record<string, unknown> | null,
      response.status === 401
        ? "Invalid email or password."
        : `Sign-in failed (HTTP ${response.status}).`,
    );
    throw new MailApiError(`HTTP_${response.status}`, msg);
  }

  const boot = await fetchBootContext();
  return { status: "authenticated", boot };
}

export async function logoutFrappe(): Promise<void> {
  const platform = getPlatform();
  const boot = getBootPayload();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (boot.csrf_token) {
    headers["X-Frappe-CSRF-Token"] = boot.csrf_token;
  }
  try {
    await platform.httpFetch({
      url: `${platform.getBaseUrl()}/api/method/logout`,
      method: "POST",
      headers,
    });
  } finally {
    if (platform.kind === "web") {
      window.location.href = "/login";
    } else {
      await platform.clearServerSession();
      setRuntimeBootPayload(null);
    }
  }
}

export async function callMailApi<T>(
  op: MailOperationName,
  params: Record<string, unknown> = {},
  method: "GET" | "POST" = "POST",
  via: ActorVia = "human_ui",
): Promise<T> {
  const platform = getPlatform();
  const boot = getBootPayload();
  const baseUrl = `${platform.getBaseUrl()}${MAIL_API_BASE}.${op}`;
  const headers: Record<string, string> = {
    Accept: "application/json",
    "X-Mailclient-Via": via,
  };
  if (boot.csrf_token) {
    headers["X-Frappe-CSRF-Token"] = boot.csrf_token;
  }

  let url = baseUrl;
  let body: string | undefined;
  if (method === "GET") {
    const query = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") {
        query.set(k, typeof v === "string" ? v : JSON.stringify(v));
      }
    }
    const qs = query.toString();
    if (qs) {
      url = `${baseUrl}?${qs}`;
    }
  } else {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(params);
  }

  let response;
  try {
    response = await platform.httpFetch({
      url,
      method,
      headers,
      ...(body !== undefined ? { body } : {}),
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Network request failed.";
    throw new MailApiError("NETWORK_ERROR", msg);
  }

  const payload = parseJsonSafe<FrappeEnvelope<T>>(response.bodyText);
  const inner = payload?.message;
  if (!inner || !inner.ok || inner.data === undefined) {
    const err = inner?.error;
    const isAuthErr =
      response.status === 401 ||
      response.status === 403 ||
      payload?.exc_type === "AuthenticationError" ||
      payload?.exc_type === "PermissionError";
    const fallbackMessage = extractFrappeErrorMessage(
      payload as Record<string, unknown> | null,
      `Request to ${op} failed with status ${response.status}.`,
    );
    throw new MailApiError(
      err?.code || (isAuthErr ? "UNAUTHENTICATED" : `HTTP_${response.status}`),
      err?.message || fallbackMessage,
      err?.details || {},
    );
  }
  return inner.data;
}
