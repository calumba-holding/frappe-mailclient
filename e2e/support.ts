import type { APIRequestContext, BrowserContext, Page } from "@playwright/test";

export const BASE_URL = process.env.MAILCLIENT_E2E_URL || "http://mailclient.localhost:18000";

const csrfCache = new WeakMap<APIRequestContext, string>();

export async function loginFrappe(
  request: APIRequestContext,
  usr: string,
  pwd: string,
): Promise<string> {
  const res = await request.post(`${BASE_URL}/api/method/login`, {
    headers: { "Content-Type": "application/json" },
    data: { usr, pwd },
  });
  if (!res.ok()) {
    throw new Error(`Frappe login failed for ${usr}: HTTP ${res.status()}`);
  }
  const pageRes = await request.get(`${BASE_URL}/mailclient`);
  const html = await pageRes.text();
  const marker = '"csrf_token": "';
  const idx = html.indexOf(marker);
  let csrf = "";
  if (idx >= 0) {
    const start = idx + marker.length;
    const end = html.indexOf('"', start);
    if (end > start) {
      csrf = html.slice(start, end);
    }
  }
  if (csrf) {
    csrfCache.set(request, csrf);
  }
  return csrf;
}

export function authHeaders(request: APIRequestContext): Record<string, string> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const csrf = csrfCache.get(request);
  if (csrf) {
    headers["X-Frappe-CSRF-Token"] = csrf;
  }
  return headers;
}

export async function openMailclient(context: BrowserContext, usr: string, pwd: string): Promise<Page> {
  await loginFrappe(context.request, usr, pwd);
  const page = await context.newPage();
  await page.goto(`${BASE_URL}/mailclient`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector('[data-testid="nav-rail"]', { timeout: 15_000 });
  await page.waitForSelector('[data-testid="reader-subject"]', { timeout: 15_000 });
  return page;
}

export async function callMcpRpc(
  request: APIRequestContext,
  method: string,
  params: Record<string, unknown>,
  id: number,
  authHeader?: string,
): Promise<{
  jsonrpc: string;
  id: number;
  result?: { isError?: boolean; structuredContent?: unknown; tools?: unknown[]; resources?: unknown[] };
  error?: { code: number; message: string };
}> {
  const headers = authHeaders(request);
  if (authHeader) {
    headers.Authorization = authHeader;
  }
  const res = await request.post(`${BASE_URL}/api/method/mailclient.mail.mcp.server.handle_rpc`, {
    headers,
    data: { payload: { jsonrpc: "2.0", id, method, params } },
  });
  if (!res.ok()) {
    throw new Error(`MCP RPC HTTP error ${res.status()}: ${await res.text()}`);
  }
  const json = (await res.json()) as {
    message: {
      jsonrpc: string;
      id: number;
      result?: { isError?: boolean; structuredContent?: unknown; tools?: unknown[]; resources?: unknown[] };
      error?: { code: number; message: string };
    };
  };
  return json.message;
}
