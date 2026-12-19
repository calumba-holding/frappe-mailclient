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

## Architecture & Security

- **Rust Data Plane:** `SyncEngine`, origin-pinned `FrappeHttpClient` (Keychain-backed RFC 6265 cookie jar, HTTPS enforced for remote servers), and incremental SQLite WAL+FTS5 (`user_version = 2`) run natively in Rust on background tasks (`spawn_blocking` / Tokio) so the UI thread stays responsive and desktop/mobile share the same core.
- **Hardened WKWebView:** `withGlobalTauri: false`, strict CSP, WebView navigation guard, strict DOMPurify, and isolated `<iframe sandbox>` email body rendering (no `allow-scripts`, no `allow-same-origin`).
- **Dual-Plane Local MCP Server (`hyper`):** Loopback-only, 256-bit `getrandom` bearer token, `Origin`-rejected, `0600` discovery file at `~/Library/Application Support/at.cyberheld.frappe-mailclient/agent-bridge.json`. Data reads/FTS5 and mutations execute directly in Rust (even when the macOS window is hidden or App Napped) with `via="webmcp"` forced and `seal_and_send`/`release_send`/`cancel_send`/`save_user_settings`/`decide_proposal` hard-blocked. Only the 5 UI-window tools (`get_active_context`, `select_conversation`, `navigate`, `open_dialog`, `open_composer`) cross into the WebView.
- **Optional Dedicated Agent Identity:** Set both `FRAPPE_MAIL_AGENT_ORIGIN="https://erp.example.com"` and `FRAPPE_MAIL_AGENT_AUTH="token <api_key>:<api_secret>"` (or store under macOS Keychain service `at.cyberheld.frappe-mailclient`, account `agent-api-auth-v1|<origin>`) to run local agent mutations under a dedicated Frappe Agent User (`via="mcp"`). Credentials are strictly pinned to their matching server origin.

## Local Agent Control (MCP + CLI)

While `Frappe Mail.app` is running, Rust exposes the MCP 2025-11-25 server on `http://127.0.0.1:18421/mcp`.

- **Stdio MCP Server** (for Claude Desktop, Cursor, Codex, T3 Code, Antigravity):
  ```bash
  node clients/desktop/bin/frappe-mail-mcp.mjs stdio
  ```
- **Direct CLI**:
  ```bash
  node clients/desktop/bin/frappe-mail-mcp.mjs status
  node clients/desktop/bin/frappe-mail-mcp.mjs tools
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.list_conversations '{"folder":"inbox"}'
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.navigate '{"folder":"todos"}'
  node clients/desktop/bin/frappe-mail-mcp.mjs call mail.ui.search_offline_fts '{"query":"SO-1042"}'
  ```
- Outbound sending (`seal_and_send` / `release_send`) is structurally blocked in Rust for agents and always requires a human Send Seal (`GP-03`).

## Offline SQLite Cache & Incremental Sync

- Live presence and typing indicators use a WebSocket connection to `/socket.io/` on the configured Frappe host. Enable WebSocket upgrades for this path on the reverse proxy. Typing events carry no message text. Background polling continues independently.
- Local SQLite database (WAL mode + FTS5 full-text search, `0600` permissions on `.sqlite3`/`-wal`/`-shm`, CSRF token stripped) at `~/Library/Application Support/at.cyberheld.frappe-mailclient/mailbox.sqlite3`, scoped per `(server_url, user)`.
- Rust `SyncEngine` runs incremental deduplicated delta sync (`get_deltas` with persisted `latest_seq` + `seen_op_ids`), incremental per-row FTS5 updates, and LRU detail pruning.
- Offline reversible mutations (`triage`, `undo_triage`, `toggle_flag`, `add_comment`, `create_todo`, `update_todo`, `link_doctype`, `upsert_draft`) are persisted in `outbox_ops`, replayed FIFO by a single-flight Rust worker with exponential backoff on 5xx/429/network failures, and quarantined as `conflict` on 4xx rejection instead of being discarded.
- `seal_and_send` / `release_send` are never queued offline; drafts remain safely stored locally until online human sealing.
