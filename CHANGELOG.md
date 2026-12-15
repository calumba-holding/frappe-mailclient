# Changelog

All notable changes to `frappe-mailclient` (Frappe v16 app + native macOS desktop app) are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **compose:** forward a conversation (reader button, `f`, command palette). The forward opens on the thread's account with an empty To, a single `Fwd:` prefix, a forwarded-message header and the original text, and the original attachments, each removable. Attachments must belong to a Communication on an account the user can read and are queued on the Email Queue as `fid` entries.
- **imap:** `backfill_imap_state` replays archive/trash/snooze moves and read (`\Seen`) state that never reached IMAP while writeback was off; dry run by default, real run enqueues batches on the `long` queue.
- **sync:** `list_sync_threads` pages every conversation of every allowed account by thread ID (up to 500 per page) and returns `as_of_seq`. A client replays `get_deltas` from the first page's `as_of_seq` after the walk, and resumes an interrupted walk from the last `next_after`.
- **sync:** `get_conversations_batch` returns up to 20 full conversations per call. Unknown and inaccessible threads are listed in `missing`.
- **desktop:** the offline cache holds the complete history. It walks `list_sync_threads`, fetches conversation details in batches of 20, and walks again every 6 hours. The conversation list loads older pages from the cache, and offline search covers message bodies.

### Changed

- **compose:** on desktop the composer opens as a large centered dialog (68% width, 88% height); a minimize control docks it bottom-right and restores it without losing text. Mobile keeps the full-screen sheet.
- **compose:** the composer title names the mode: "New message", "Reply" or "Forward".
- **compose:** replies quote the original under an "On <date>, <sender> wrote:" line with `> ` prefixes; new text goes above the quote and the quote is sent escaped.
- **imap:** IMAP writeback is always on; the "Off (Frappe only)" mode is removed and stored legacy `off` configs behave as `flags_and_triage`.
- **sync:** `get_deltas` takes a `limit` from 100 to 500 (default 200) and returns `has_more`. Each call reads the 64 sequence IDs below `since_seq` again to catch late commits. A write that commits later than that is not replayed, and the next full `list_sync_threads` walk returns its current state.
- **conversations:** thread membership is computed from message headers only; message bodies and attachment flags are read only for the thread's own messages. One header read per account is shared across a `get_conversations_batch` call.
- **imap:** a `backfill_imap_state` batch uses one IMAP session and reuses each folder's Message-ID index while SELECT reports the same UIDVALIDITY, UIDNEXT and EXISTS. A move checks that the source folder's UIDVALIDITY is unchanged before it writes. A step that fails on a reused session before any write is retried once on a new session.

### Fixed

- **compose:** the command palette "Compose new message", the `c` shortcut and the web sidebar Compose button open a new message instead of a reply to the selected thread.
- **compose:** recipients split on `;` as well as `,` (a `;` list was rejected with HTTP 400).
- **compose:** typed text is HTML-escaped, so `Name <a@x>` keeps the address instead of being stripped by the sanitizer.
- **compose:** indented lines and tabs, such as quoted code (`>     send()`), keep their whitespace when a draft is saved and reopened; they are saved as `<pre>`. Quotes keep link targets and table cell boundaries.
- **compose:** an agent reply (`mail.ui.open_composer` with a thread) reloads the thread first, so it opens the latest draft even when the thread is already selected; an open composer still blocks it.
- **compose:** pressing `r` while the selected conversation is still refreshing waits for the refresh, so the reply opens the latest saved draft instead of the cached quote; an older conversation response that arrives after a newer one no longer overwrites it.
- **compose:** a draft save that fails offline after a profile switch is queued in the original profile under the composer's existing offline operation, so a retry never queues a second draft.
- **compose:** saving a docked reply while another conversation is open writes the saved draft into that reply's cached conversation on this device. Reopening it offline, or after a restart, opens the saved version instead of an older cached one, which could overwrite the newer save. A newer cached revision is kept. If the offline copy cannot be written, a warning says so and the draft is not saved again.
- **imap:** Archive/Trash/Snoozed folders resolve against the server LIST (RFC 6154 special-use, then exact name, honoring `INBOX.` prefix and delimiter) instead of creating wrong top-level folders.
- **imap:** failed moves and flag stores, and moves without COPYUID, are written to Error Log; COPY fallback uses `UID EXPUNGE` when UIDPLUS is available.
- **imap:** writeback verifies each message by Message-ID before any STORE/MOVE/COPY (Frappe core stores per-folder UIDs but leaves `Communication.imap_folder` empty); on mismatch or missing uid it searches all known folders, uses a unique hit and persists folder + uid, otherwise skips and logs to Error Log. The backfill plan reports `identity` and `lookup_by_message_id` counts.
- **imap:** MOVE reads COPYUID from imaplib's untagged `OK` response, so moved messages keep their new UID.
- **imap:** capabilities are read with `CAPABILITY` after login; Stalwart advertises MOVE and UIDPLUS only post-login, so moves had fallen back to COPY + plain `EXPUNGE`.
- **imap:** a plain `EXPUNGE` is never issued (it purged every `\Deleted` message in the source folder); without UIDPLUS the copied message stays flagged `\Deleted`.
- **imap:** COPYUID from the tagged `OK` of UID COPY/MOVE is parsed; if it is still missing the new UID is found by Message-ID in the target folder instead of being cleared to 0.
- **imap:** only the inbox and split folders are registered as Email Account IMAP Folder rows, and `Communication.uid` keeps only INBOX UIDs (other folders store `imap_folder` with uid 0 and are found by Message-ID). Frappe core pulls every folder from the account's highest stored UID, so Archive/Trash/Snoozed UIDs could hide new INBOX mail.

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
