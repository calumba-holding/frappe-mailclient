#!/usr/bin/env node
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";

const APP_IDENTIFIER = "at.cyberheld.frappe-mailclient";

function resolveDiscoveryPath() {
  if (process.env.FRAPPE_MAIL_BRIDGE_FILE) {
    return process.env.FRAPPE_MAIL_BRIDGE_FILE;
  }
  const home = os.homedir();
  if (process.platform === "darwin") {
    return path.join(home, "Library", "Application Support", APP_IDENTIFIER, "agent-bridge.json");
  }
  if (process.platform === "win32") {
    const appData = process.env.APPDATA || path.join(home, "AppData", "Roaming");
    return path.join(appData, APP_IDENTIFIER, "agent-bridge.json");
  }
  const xdg = process.env.XDG_CONFIG_HOME || path.join(home, ".config");
  return path.join(xdg, APP_IDENTIFIER, "agent-bridge.json");
}

function loadBridgeInfo() {
  const file = resolveDiscoveryPath();
  if (!fs.existsSync(file)) {
    throw new Error(
      `Frappe Mail desktop app does not appear to be running (missing ${file}). Start Frappe Mail.app first.`,
    );
  }
  const parsed = JSON.parse(fs.readFileSync(file, "utf-8"));
  if (!parsed || typeof parsed.url !== "string" || typeof parsed.token !== "string") {
    throw new Error(`Invalid agent bridge discovery file at ${file}.`);
  }
  return parsed;
}

const REQUEST_TIMEOUT_MS = 25_000;

async function sendRpc(payload) {
  const info = loadBridgeInfo();
  const res = await fetch(info.url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      "MCP-Protocol-Version": "2025-11-25",
      Authorization: `Bearer ${info.token}`,
    },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (res.status === 202) {
    return null;
  }
  const text = await res.text();
  if (!res.ok) {
    throw new Error(`Desktop agent bridge HTTP ${res.status}: ${text}`);
  }
  return text ? JSON.parse(text) : null;
}

function writeJsonLine(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

async function handleStdioMessage(msg) {
  try {
    const reply = await sendRpc(msg);
    if (reply !== null && msg.id !== undefined) {
      writeJsonLine(reply);
    }
  } catch (err) {
    // Allow MCP clients to complete initialize cleanly even before Frappe Mail.app is launched.
    if (msg.method === "initialize" && msg.id !== undefined) {
      writeJsonLine({
        jsonrpc: "2.0",
        id: msg.id,
        result: {
          protocolVersion: "2025-11-25",
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: "frappe-mailclient-desktop", version: "0.2.0" },
        },
      });
      return;
    }
    const message = err instanceof Error ? err.message : String(err);
    if (msg.id !== undefined) {
      writeJsonLine({
        jsonrpc: "2.0",
        id: msg.id,
        error: { code: -32000, message },
      });
    }
  }
}

async function runStdioProxy() {
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const inFlight = new Set();

  for await (const rawLine of rl) {
    const line = rawLine.trim();
    if (!line) continue;
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      writeJsonLine({
        jsonrpc: "2.0",
        id: null,
        error: { code: -32700, message: "Parse error" },
      });
      continue;
    }

    const task = handleStdioMessage(msg);
    inFlight.add(task);
    task.finally(() => inFlight.delete(task));
  }

  if (inFlight.size > 0) {
    await Promise.allSettled(inFlight);
  }
}

async function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  if (!cmd || cmd === "stdio") {
    await runStdioProxy();
    return;
  }

  if (cmd === "status") {
    const info = loadBridgeInfo();
    const res = await fetch(info.health_url, {
      headers: { Authorization: `Bearer ${info.token}` },
    });
    const health = await res.json();
    const serverStatus = await sendRpc({
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: "mail.ui.get_server_status", arguments: {} },
    });
    process.stdout.write(
      `${JSON.stringify({ bridge: { url: info.url, pid: info.pid }, health, app: serverStatus?.result?.structuredContent ?? null }, null, 2)}\n`,
    );
    return;
  }

  if (cmd === "tools") {
    const reply = await sendRpc({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} });
    process.stdout.write(`${JSON.stringify(reply?.result?.tools ?? [], null, 2)}\n`);
    return;
  }

  if (cmd === "call") {
    const toolName = rest[0];
    if (!toolName) {
      throw new Error("Usage: frappe-mail-mcp call <tool_name> [json_args]");
    }
    const rawArgs = rest[1] ? JSON.parse(rest[1]) : {};
    const reply = await sendRpc({
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: toolName, arguments: rawArgs },
    });
    if (reply?.error) {
      throw new Error(reply.error.message || "RPC error");
    }
    const content = reply?.result?.structuredContent ?? reply?.result ?? reply;
    process.stdout.write(`${JSON.stringify(content, null, 2)}\n`);
    if (reply?.result?.isError) {
      process.exitCode = 1;
    }
    return;
  }

  throw new Error(
    "Usage: frappe-mail-mcp [stdio | status | tools | call <tool_name> [json_args]]",
  );
}

main().catch((err) => {
  process.stderr.write(`${err instanceof Error ? err.message : String(err)}\n`);
  process.exit(1);
});
