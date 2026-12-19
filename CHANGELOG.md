# Changelog

All notable changes to `frappe-mailclient` (Frappe v16 app + native macOS desktop app) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-19

### Added

- On macOS, browse older mail and search message bodies offline as the desktop client downloads your accessible history. Interrupted downloads resume from the last saved page.
- The sync API pages up to 500 threads at a time and fetches up to 20 conversation details per batch.

### Changed

- Delta polling rechecks the previous 64 sequence numbers for late commits. The desktop client also refreshes the full list every six hours.

### Fixed

- When recovering an unsent draft, the composer checks its identity, revision and send deadline.

## [0.3.0] - 2026-12-19

### Added

- On macOS and the web, see who is viewing a shared conversation or typing a reply or internal note. Typing indicators never share the text you enter.

## [0.2.0] - 2026-12-19

### Added

- Browse Sent and Spam directly on the IMAP server while online. Check Sent for missing copies of confirmed deliveries and restore them without resending the messages.
- On macOS, open Sent or Spam from the Mailbox menu and press ⌘R to refresh the folder you're viewing.
- Forward a conversation with its original attachments from the reader, the command palette or the `f` shortcut. Remove individual attachments before sending.
- Minimize a desktop draft and return to it without losing edits. On mobile, the inbox, reader, composer and settings adapt to the smaller screen.
- Administrators can use `backfill_imap_state` to preview and replay missed folder moves and read flags. It defaults to a dry run.

### Changed

- IMAP writeback is always enabled. Existing `off` settings now sync both flags and folder moves. Custom folder rules survive changes to the sync mode.
- Replies quote the original message below the cursor. In conversations with only outgoing mail, replies use the last message's sole recipient or leave the address blank for a group.
- The web client catches up after connecting or reconnecting without marking mail as read. On macOS, background sync checks the active session before applying updates.

### Fixed

- Sent copies and folder moves use server folder names and verify message identity. Moving a message no longer risks expunging unrelated deleted mail or hiding new inbox messages.
- Loading older mail no longer duplicates messages after a deletion in another IMAP client. Refreshing Sent clears outdated recovery prompts.
- Replies and forwards wait for current drafts, messages and attachments. Switching conversations cancels pending requests to open the old message.
- On macOS 13, replies and forwards now open correctly when the original message contains links.
- Saved drafts retain quoted indentation, links and table cells. Retrying a save after a lost response avoids duplicate drafts. Offline drafts and outbox updates stay with their original profile.
- Recipient lists preserve quoted names and accept commas or semicolons. macOS `mailto:` links preserve plus signs and multiple recipients.
- Send Now and Undo Send check the current draft revision. One-to-one messages no longer include an unsubscribe link.
- Bulk actions affect only visible conversations. Undo respects the latest action, preserves unread status and reports partial failures.
- Snooze and reply reminders recalculate relative dates on opening and reject expired times.
- Unsent notes stay with their conversation. Late updates no longer undo confirmed changes to tasks, proposals or account settings.

## [0.1.1] - 2026-12-09

### Added

- **desk:** ship Frappe v16 Desktop Icon for Frappe Mail (`b0ff6a0`)

### Fixed

- **accounts:** preserve User Email grants when User Permission rows exist (`ca7bff4`)
- **ci:** update repository guard to calumba-holding/frappe-mailclient after transfer (`3325c7b`)

### Other

- **gp01:** refresh manifest after User Email grant fix (`82598cd`)

## [0.1.0] - 2026-12-09

### Added

- **api:** `get_boot_context` endpoint with teammate discovery and `human_ui` vs `mcp` CSRF/auth isolation
- **desktop:** Native Tauri v2 macOS desktop shell (`Frappe Mail.app`) sharing 100% of the Vue 3 + Pinia frontend
- **desktop:** Headless Rust `SyncEngine` with incremental SQLite WAL+FTS5 offline cache (`user_version = 2`), conflict-safe FIFO outbox, and Retry/Discard UI
- **desktop:** Loopback `hyper` MCP 2025-11-25 agent server (26 tools, 21 headless in Rust, `seal_and_send` structurally blocked) + concurrent stdio CLI (`frappe-mail-mcp.mjs`)
- **frontend:** `@mention` autocomplete in internal team notes, ToDo teammate picker, and compact macOS sidebar without web app switcher

### Security

- **desktop:** Strict CSP, `withGlobalTauri: false`, WebView navigation guard, `on_new_window` external/mailto routing, and sandboxed `<iframe srcdoc>` email body rendering
- **desktop:** Origin-pinned HTTP client, HTTPS enforcement for remote servers, RFC 6265 cookie domain + `origin_scope` isolation, and per-origin Keychain agent credentials
