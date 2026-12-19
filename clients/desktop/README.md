# Frappe Mail for macOS

Install Xcode Command Line Tools, Rust, the Tauri CLI (`cargo install tauri-cli`), Node.js 22+ and pnpm. From the repository root, run `pnpm install --frozen-lockfile` and `pnpm --dir clients/desktop dev`.

Use an HTTPS Frappe URL for remote servers. Enable WebSocket upgrades on `/socket.io/` in the reverse proxy for presence and typing indicators.

## Connect an MCP client

Keep Frappe Mail open. Configure the client to run `node /absolute/path/to/clients/desktop/bin/frappe-mail-mcp.mjs stdio`. Check connectivity from the repository root with `pnpm desktop:mcp status` and list tools with `pnpm desktop:mcp tools`.

For a dedicated Frappe agent, store `token <api_key>:<api_secret>` in macOS Keychain under service `at.cyberheld.frappe-mailclient` and account `agent-api-auth-v1|https://erp.example.com`. Replace the example origin with your server's origin. Alternatively, set both `FRAPPE_MAIL_AGENT_ORIGIN` and `FRAPPE_MAIL_AGENT_AUTH` in the app's environment.
