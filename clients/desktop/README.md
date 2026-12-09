# Frappe Mail Desktop (Tauri v2)

Native macOS desktop shell for `frappe-mailclient`, bundling the shared Vue 3 + TypeScript app from `../../frontend` in an Apple `WKWebView` with a Rust backend.

## Prerequisites

- Rust toolchain (`cargo`, `rustc`) + `cargo-tauri` (`cargo install tauri-cli`)
- Node.js 22+ and `pnpm`
- Xcode Command Line Tools on macOS

## Commands

```bash
# Development (starts Vite in desktop mode + Tauri window)
pnpm --dir clients/desktop dev

# Build macOS .app and .dmg bundles
pnpm --dir clients/desktop build

# Run Rust unit tests (config, cookie jar, local MCP server, SQLite FTS5/outbox)
pnpm --dir clients/desktop test
```

## Local Agent Control (MCP + CLI)

While `Frappe Mail.app` is running, Rust exposes a loopback-only, bearer-token-authenticated MCP server on `http://127.0.0.1:18421/mcp` (discovery file with `0600` permissions at `~/Library/Application Support/at.cyberheld.frappe-mailclient/agent-bridge.json`).

- **Stdio MCP Server** (for Claude Desktop, Cursor, Codex, T3 Code, Antigravity):
  ```bash
  node clients/desktop/bin/frappe-mail-mcp.mjs stdio
  ```
- **Direct CLI**:
  ```bash
  node clients/desktop/bin/frappe-mail-mcp.mjs status
  node clients/desktop/bin/frappe-mail-mcp.mjs tools
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.get_active_context '{}'
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.navigate '{"folder":"todos"}'
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.search_offline_fts '{"query":"SO-1042"}'
  ```
- Every local agent mutation routes through `via="webmcp"` policy enforcement. Outbound sending (`seal_and_send` / `release_send`) always requires a human Send Seal (`GP-03`).

## Offline SQLite Cache & Async Sync

- Local SQLite database (WAL mode + FTS5 full-text search) stored at `~/Library/Application Support/at.cyberheld.frappe-mailclient/mailbox.sqlite3` (`0600` permissions), scoped per `(server_url, user)`.
- Startup hydrates immediately from SQLite even without internet access.
- Offline reversible mutations (`triage`, `toggle_flag`, `add_comment`, `create_todo`, `update_todo`, `link_doctype`, `upsert_draft`) are persisted in `outbox_ops` and asynchronously replayed FIFO on reconnect.
- `seal_and_send` / `release_send` are never queued offline; drafts remain safely stored locally until online human sealing.
