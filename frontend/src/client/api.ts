import { MAIL_API_BASE, type MailOperationName } from "@/client/generated";
import type { ActorVia, BootPayload, FrappeAppEntry } from "@/client/types";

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
}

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

export function getBootPayload(): BootPayload {
  const win = window as unknown as { mailclientBoot?: Partial<BootPayload> };
  const raw = win.mailclientBoot;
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
    user_settings: userSettings,
    csrf_token: raw?.csrf_token || "",
    sitename: raw?.sitename || "",
  };
}

export async function logoutFrappe(): Promise<void> {
  const boot = getBootPayload();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (boot.csrf_token) {
    headers["X-Frappe-CSRF-Token"] = boot.csrf_token;
  }
  try {
    await fetch("/api/method/logout", {
      method: "POST",
      headers,
      credentials: "include",
    });
  } finally {
    window.location.href = "/login";
  }
}

export async function callMailApi<T>(
  op: MailOperationName,
  params: Record<string, unknown> = {},
  method: "GET" | "POST" = "POST",
  via: ActorVia = "human_ui",
): Promise<T> {
  const boot = getBootPayload();
  const baseUrl = `${MAIL_API_BASE}.${op}`;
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

  const response = await fetch(url, {
    method,
    headers,
    credentials: "include",
    ...(body !== undefined ? { body } : {}),
  });

  const payload = (await response.json()) as FrappeEnvelope<T>;
  const inner = payload.message;
  if (!inner || !inner.ok || inner.data === undefined) {
    const err = inner?.error;
    throw new MailApiError(
      err?.code || `HTTP_${response.status}`,
      err?.message || `Request to ${op} failed with status ${response.status}.`,
      err?.details || {},
    );
  }
  return inner.data;
}
