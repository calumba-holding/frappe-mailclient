import { MAIL_API_BASE, type MailOperationName } from "@/client/generated";
import type { ActorVia, BootPayload } from "@/client/types";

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

export function getBootPayload(): BootPayload {
  const win = window as unknown as { mailclientBoot?: Partial<BootPayload> };
  const raw = win.mailclientBoot;
  return {
    user: raw?.user || "Guest",
    csrf_token: raw?.csrf_token || "",
    sitename: raw?.sitename || "",
  };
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
