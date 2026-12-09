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

# Run Rust unit tests
pnpm --dir clients/desktop test
```

## Architecture Notes

- **Human UI Auth (`via="human_ui"`):** Uses native Frappe cookie sessions (`sid`) persisted via macOS Keychain (with `0600` file fallback) and `X-Frappe-CSRF-Token` from `get_boot_context`. Never sends `Authorization` headers.
- **Native macOS Integration:** Overlay titlebar with traffic light spacing, native menu bar (`⌘,`, `⌘N`, `⌘K`, `⌘B`, `⌘W` hide-to-tray), Dock unread badge, template menu bar tray icon, and `mailto:` URL scheme handling.
- **ERP Collaboration:** Supports `@mention` teammate tagging, collaborative Frappe ToDos, DocType linking/actions, and opens Frappe Desk routes directly in the default browser on the connected server.
