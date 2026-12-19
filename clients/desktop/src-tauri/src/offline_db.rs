use crate::config::ensure_private_dir;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

const SCHEMA_VERSION: i32 = 4;
const MAX_SEEN_OP_IDS: usize = 256;
/// Each completed walk refetches this many of the least recently refreshed details, so comments and
/// drafts that changed without a thread_rev bump and whose delta was missed are repaired over a few
/// walks without redownloading every body.
const REPAIR_DETAILS_PER_WALK: i64 = 200;
const REPAIR_MIN_AGE_SECS: i64 = 3600;

/// Reversible operations permitted in the offline outbox.
/// Security invariant (GP-03): seal_and_send and release_send are NEVER queued offline.
const ALLOWED_OUTBOX_OPS: &[&str] = &[
    "triage",
    "undo_triage",
    "toggle_flag",
    "add_comment",
    "create_todo",
    "update_todo",
    "link_doctype",
    "unlink_doctype",
    "upsert_draft",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OfflineSnapshotInput {
    pub boot: Option<Value>,
    pub accounts: Vec<Value>,
    pub conversations: Vec<Value>,
    pub proposals: Vec<Value>,
    pub todos: Vec<Value>,
    pub imap_configs: Value,
    /// Accepted for compatibility and ignored: only the sync engine moves the delta cursor.
    pub latest_seq: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OfflineSnapshotOutput {
    pub server_url: String,
    pub user: String,
    pub boot: Option<Value>,
    pub accounts: Vec<Value>,
    pub conversations: Vec<Value>,
    pub details: HashMap<String, Value>,
    pub proposals: Vec<Value>,
    pub todos: Vec<Value>,
    pub imap_configs: Value,
    pub latest_seq: i64,
    pub pending_outbox_count: usize,
    pub conflict_outbox_count: usize,
    pub updated_at: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutboxOpInput {
    pub op_id: String,
    pub op_name: String,
    pub method: String,
    pub params: Value,
    pub via: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutboxOpRecord {
    pub op_id: String,
    pub op_name: String,
    pub method: String,
    pub params: Value,
    /// Unique per enqueue, coalesced edit and manual retry; a replay result settles only this ticket.
    #[serde(skip)]
    pub ticket: String,
    pub via: String,
    pub status: String,
    pub created_at: i64,
    pub attempts: i64,
    pub next_retry_at: i64,
    pub last_error: String,
}

/// Server verdict for one replayed outbox row.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum OutboxReplayResult {
    Acked,
    Transient(String),
    Rejected(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OutboxTransition {
    Applied,
    /// The row changed or vanished after it was sent; the result was dropped.
    Superseded,
}

#[derive(Debug, Clone, Default)]
pub struct SyncCursor {
    pub latest_seq: i64,
    pub seen_op_ids: Vec<String>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct WalkState {
    pub generation: i64,
    /// Keyset position of the next page while a walk runs; None when idle.
    pub after_id: Option<String>,
    pub completed_generation: i64,
    pub completed_at: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PageCursor {
    pub last_message_at: String,
    pub thread_id: String,
}

#[derive(Debug, Clone, Default)]
pub struct ConversationQuery {
    pub folder: Option<String>,
    pub email_account: Option<String>,
    pub query: Option<String>,
    pub unread_only: bool,
    pub before: Option<PageCursor>,
    pub limit: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct ConversationPage {
    pub rows: Vec<Value>,
    pub next_before: Option<PageCursor>,
}

/// Read filter for a query whose scope is `?1` and whose conversation row is aliased `c`. Once an
/// account list is confirmed (even an empty one), only its accounts are readable; a thread without a
/// row (`c` NULL in a LEFT JOIN) is hidden too. Until a walk prunes them, revoked rows stay on disk
/// but no read returns them.
const VISIBLE: &str = "NOT EXISTS (
    SELECT 1 FROM mailbox_snapshot s
    WHERE s.scope_key = ?1 AND s.accounts_confirmed = 1
      AND NOT EXISTS (SELECT 1 FROM json_each(s.accounts_json) a WHERE json_extract(a.value, '$.name') = c.email_account))";

fn now_epoch_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn int_field(v: &Value, key: &str) -> Option<i64> {
    v.get(key).and_then(Value::as_i64)
}

fn detail_thread_rev(detail: &Value) -> Option<i64> {
    detail.get("thread").and_then(|t| int_field(t, "thread_rev"))
}

fn read_cached_detail(tx: &rusqlite::Transaction, scope: &str, thread_id: &str) -> Result<Option<Value>, String> {
    let raw: Option<String> = tx
        .query_row(
            "SELECT detail_json FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2",
            params![scope, thread_id],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| format!("Failed to read cached detail: {e}"))?;
    Ok(raw.and_then(|s| serde_json::from_str(&s).ok()))
}

/// Tickets come from a durable counter so a claim can never match a later queue entry for the same thread.
fn next_ticket(tx: &rusqlite::Transaction) -> Result<i64, String> {
    tx.query_row("UPDATE detail_ticket SET last = last + 1 WHERE id = 1 RETURNING last", [], |r| r.get(0))
        .map_err(|e| format!("Failed to allocate detail ticket: {e}"))
}

fn thread_visible(conn: &Connection, scope: &str, thread_id: &str) -> Result<bool, String> {
    conn.query_row(
        &format!("SELECT {VISIBLE} FROM (SELECT 1) LEFT JOIN conversations c ON c.scope_key = ?1 AND c.thread_id = ?2"),
        params![scope, thread_id],
        |r| r.get(0),
    )
    .map_err(|e| format!("Failed to check thread visibility: {e}"))
}

fn current_generation(tx: &rusqlite::Transaction, scope: &str) -> Result<i64, String> {
    tx.query_row(
        "SELECT generation FROM sync_walk WHERE scope_key = ?1",
        params![scope],
        |r| r.get(0),
    )
    .optional()
    .map(Option::unwrap_or_default)
    .map_err(|e| format!("Failed to read walk generation: {e}"))
}

fn delete_thread_in_tx(tx: &rusqlite::Transaction, scope: &str, thread_id: &str) -> Result<(), String> {
    for table in ["conversations", "conversation_details", "conversations_fts", "detail_queue"] {
        tx.execute(
            &format!("DELETE FROM {table} WHERE scope_key = ?1 AND thread_id = ?2"),
            params![scope, thread_id],
        )
        .map_err(|e| format!("Failed to delete thread from {table}: {e}"))?;
    }
    Ok(())
}

fn ensure_scope_rows(tx: &rusqlite::Transaction, scope: &str, server_url: &str, user: &str) -> Result<(), String> {
    tx.execute(
        "INSERT OR IGNORE INTO mailbox_snapshot (scope_key, server_url, user, accounts_json, proposals_json, todos_json, imap_configs_json, latest_seq, updated_at)
         VALUES (?1, ?2, ?3, '[]', '[]', '[]', '{}', 0, ?4)",
        params![scope, server_url.trim(), user.trim(), now_epoch_secs()],
    )
    .map_err(|e| format!("Failed to create snapshot row: {e}"))?;
    tx.execute("INSERT OR IGNORE INTO sync_walk (scope_key) VALUES (?1)", params![scope])
        .map_err(|e| format!("Failed to create walk row: {e}"))?;
    Ok(())
}

fn read_walk_state(tx: &rusqlite::Transaction, scope: &str) -> Result<WalkState, String> {
    tx.query_row(
        "SELECT generation, after_id, completed_generation, completed_at FROM sync_walk WHERE scope_key = ?1",
        params![scope],
        |r| {
            Ok(WalkState {
                generation: r.get(0)?,
                after_id: r.get(1)?,
                completed_generation: r.get(2)?,
                completed_at: r.get(3)?,
            })
        },
    )
    .optional()
    .map(Option::unwrap_or_default)
    .map_err(|e| format!("Failed to read walk state: {e}"))
}

/// The first walk or legacy list seeds the delta cursor, even at watermark 0; an initialized cursor
/// is never moved here.
fn seed_cursor(tx: &rusqlite::Transaction, scope: &str, latest_seq: i64) -> Result<(), String> {
    tx.execute(
        "UPDATE mailbox_snapshot SET latest_seq = ?2, cursor_initialized = 1 WHERE scope_key = ?1 AND cursor_initialized = 0",
        params![scope, latest_seq],
    )
    .map_err(|e| format!("Failed to seed sync cursor: {e}"))?;
    Ok(())
}

fn write_cursor(tx: &rusqlite::Transaction, scope: &str, latest_seq: i64, seen_op_ids: &[String]) -> Result<(), String> {
    let start = seen_op_ids.len().saturating_sub(MAX_SEEN_OP_IDS);
    let trimmed_json = serde_json::to_string(&seen_op_ids[start..]).unwrap_or_else(|_| "[]".to_string());
    tx.execute(
        "UPDATE mailbox_snapshot
         SET latest_seq = MAX(latest_seq, ?2), cursor_initialized = 1, seen_op_ids_json = ?3, updated_at = ?4
         WHERE scope_key = ?1",
        params![scope, latest_seq, trimmed_json, now_epoch_secs()],
    )
    .map_err(|e| format!("Failed to update sync cursor: {e}"))?;
    Ok(())
}

/// Writes the metadata columns that were fetched; `None` keeps the stored value.
fn write_meta_columns(tx: &rusqlite::Transaction, scope: &str, columns: &[(&str, Option<String>)]) -> Result<(), String> {
    for (column, json) in columns {
        if let Some(json) = json {
            tx.execute(
                &format!("UPDATE mailbox_snapshot SET {column} = ?2 WHERE scope_key = ?1"),
                params![scope, json],
            )
            .map_err(|e| format!("Failed to update {column}: {e}"))?;
        }
    }
    Ok(())
}

fn rows_json(rows: Option<&[Value]>) -> Option<String> {
    rows.map(|r| serde_json::to_string(r).unwrap_or_else(|_| "[]".to_string()))
}

fn enqueue_details_in_tx(tx: &rusqlite::Transaction, scope: &str, thread_ids: &[String]) -> Result<(), String> {
    let mut stmt = tx
        .prepare(
            "INSERT INTO detail_queue (scope_key, thread_id, priority, ticket) VALUES (?1, ?2, 1, ?3)
             ON CONFLICT(scope_key, thread_id) DO UPDATE SET priority = 1, ticket = excluded.ticket",
        )
        .map_err(|e| format!("Failed to prepare detail enqueue: {e}"))?;
    for tid in thread_ids {
        stmt.execute(params![scope, tid, next_ticket(tx)?])
            .map_err(|e| format!("Failed to enqueue detail: {e}"))?;
    }
    Ok(())
}

/// Queues rows whose cached detail is missing or older than the row's thread_rev.
fn enqueue_stale_details_in_tx(tx: &rusqlite::Transaction, scope: &str, rows: &[Value]) -> Result<(), String> {
    let mut stmt = tx
        .prepare(
            "INSERT OR IGNORE INTO detail_queue (scope_key, thread_id, priority, ticket)
             SELECT ?1, ?2, 0, ?4
             WHERE NOT EXISTS (
               SELECT 1 FROM conversation_details d WHERE d.scope_key = ?1 AND d.thread_id = ?2
                 AND COALESCE(json_extract(d.detail_json, '$.thread.thread_rev'), 0) >= ?3)",
        )
        .map_err(|e| format!("Failed to prepare stale detail scan: {e}"))?;
    for row in rows {
        let Some(tid) = row.get("thread_id").and_then(Value::as_str) else {
            continue;
        };
        stmt.execute(params![scope, tid, int_field(row, "thread_rev").unwrap_or(0), next_ticket(tx)?])
            .map_err(|e| format!("Failed to queue stale detail: {e}"))?;
    }
    Ok(())
}

/// Deletes every thread the finished walk did not see, with its detail, FTS row and queue entry.
/// A thread with queued delta work (priority 1) may sit behind the walk position; its detail fetch
/// decides whether it still exists.
fn reconcile_walk_in_tx(tx: &rusqlite::Transaction, scope: &str, generation: i64) -> Result<(), String> {
    let stale = "SELECT thread_id FROM conversations WHERE scope_key = ?1 AND seen_gen < ?2
        AND thread_id NOT IN (SELECT thread_id FROM detail_queue WHERE scope_key = ?1 AND priority = 1)";
    for table in ["conversations_fts", "conversation_details", "detail_queue"] {
        tx.execute(
            &format!("DELETE FROM {table} WHERE scope_key = ?1 AND thread_id IN ({stale})"),
            params![scope, generation],
        )
        .map_err(|e| format!("Failed to reconcile {table}: {e}"))?;
    }
    tx.execute(
        &format!("DELETE FROM conversations WHERE scope_key = ?1 AND thread_id IN ({stale})"),
        params![scope, generation],
    )
    .map_err(|e| format!("Failed to reconcile conversations: {e}"))?;
    let kept = "SELECT thread_id FROM conversations WHERE scope_key = ?1";
    for table in ["conversations_fts", "conversation_details"] {
        tx.execute(
            &format!("DELETE FROM {table} WHERE scope_key = ?1 AND thread_id NOT IN ({kept})"),
            params![scope],
        )
        .map_err(|e| format!("Failed to drop orphaned {table}: {e}"))?;
    }
    Ok(())
}

fn enqueue_detail_repair_in_tx(tx: &rusqlite::Transaction, scope: &str) -> Result<(), String> {
    let stale: Vec<String> = tx
        .prepare(
            "SELECT d.thread_id FROM conversation_details d
             JOIN conversations c ON c.scope_key = d.scope_key AND c.thread_id = d.thread_id
             WHERE d.scope_key = ?1 AND d.updated_at < ?2
               AND d.thread_id NOT IN (SELECT thread_id FROM detail_queue WHERE scope_key = ?1)
             ORDER BY d.updated_at, d.thread_id LIMIT ?3",
        )
        .and_then(|mut stmt| {
            stmt.query_map(params![scope, now_epoch_secs() - REPAIR_MIN_AGE_SECS, REPAIR_DETAILS_PER_WALK], |r| r.get(0))?
                .collect()
        })
        .map_err(|e| format!("Failed to select details for repair: {e}"))?;
    for tid in stale {
        tx.execute(
            "INSERT OR IGNORE INTO detail_queue (scope_key, thread_id, priority, ticket) VALUES (?1, ?2, 0, ?3)",
            params![scope, tid, next_ticket(tx)?],
        )
        .map_err(|e| format!("Failed to queue detail repair: {e}"))?;
    }
    Ok(())
}

fn make_scope_key(server_url: &str, user: &str) -> String {
    format!(
        "{}|{}",
        server_url.trim().to_ascii_lowercase(),
        user.trim().to_ascii_lowercase()
    )
}

fn strip_csrf_from_boot(boot: Option<Value>) -> Option<Value> {
    boot.map(|mut v| {
        if let Some(obj) = v.as_object_mut() {
            obj.insert("csrf_token".to_string(), Value::String(String::new()));
        }
        v
    })
}

fn decode_html_entity(entity: &str) -> Option<char> {
    if let Some(hex) = entity.strip_prefix("#x").or_else(|| entity.strip_prefix("#X")) {
        return u32::from_str_radix(hex, 16).ok().and_then(char::from_u32);
    }
    if let Some(dec) = entity.strip_prefix('#') {
        return dec.parse::<u32>().ok().and_then(char::from_u32);
    }
    match entity {
        "amp" => Some('&'),
        "lt" => Some('<'),
        "gt" => Some('>'),
        "quot" => Some('"'),
        "apos" => Some('\''),
        "nbsp" => Some(' '),
        "auml" => Some('ä'),
        "ouml" => Some('ö'),
        "uuml" => Some('ü'),
        "Auml" => Some('Ä'),
        "Ouml" => Some('Ö'),
        "Uuml" => Some('Ü'),
        "szlig" => Some('ß'),
        "euro" => Some('€'),
        "ndash" => Some('–'),
        "mdash" => Some('—'),
        _ => None,
    }
}

pub fn decode_html_to_plain_text(html: &str) -> String {
    let mut stripped = String::with_capacity(html.len().min(32_768));
    let mut in_tag = false;
    let chars: Vec<char> = html.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let ch = chars[i];
        if ch == '<' {
            in_tag = true;
            stripped.push(' ');
            i += 1;
            continue;
        }
        if ch == '>' {
            in_tag = false;
            i += 1;
            continue;
        }
        if in_tag {
            i += 1;
            continue;
        }
        if ch == '&' {
            let mut end = i + 1;
            while end < chars.len() && end - i <= 12 && chars[end] != ';' && chars[end] != ' ' {
                end += 1;
            }
            if end < chars.len() && chars[end] == ';' {
                let entity: String = chars[i + 1..end].iter().collect();
                if let Some(decoded) = decode_html_entity(&entity) {
                    stripped.push(decoded);
                    i = end + 1;
                    continue;
                }
            }
        }
        stripped.push(ch);
        i += 1;
    }
    stripped
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(32_768)
        .collect()
}

pub fn extract_detail_plain_text(detail: &Value) -> String {
    let mut chunks = Vec::new();
    if let Some(messages) = detail.get("messages").and_then(Value::as_array) {
        for msg in messages {
            if let Some(html) = msg.get("body_html").and_then(Value::as_str) {
                let text = decode_html_to_plain_text(html);
                if !text.is_empty() {
                    chunks.push(text);
                }
            }
        }
    }
    if let Some(comments) = detail.get("comments").and_then(Value::as_array) {
        for comment in comments {
            if let Some(content) = comment.get("content").and_then(Value::as_str) {
                let text = decode_html_to_plain_text(content);
                if !text.is_empty() {
                    chunks.push(text);
                }
            }
        }
    }
    chunks.join("\n").chars().take(32_768).collect()
}

fn sanitize_fts_query(raw: &str) -> String {
    raw.split_whitespace()
        .map(|tok| {
            tok.chars()
                .filter(|c| c.is_alphanumeric() || *c == '@' || *c == '.' || *c == '-' || *c == '_')
                .collect::<String>()
        })
        .filter(|tok| !tok.is_empty())
        .map(|tok| format!("\"{tok}\"*"))
        .collect::<Vec<_>>()
        .join(" AND ")
}

fn tighten_db_permissions(db_path: &Path) {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        for suffix in ["", "-wal", "-shm"] {
            let candidate = if suffix.is_empty() {
                db_path.to_path_buf()
            } else {
                let mut s = db_path.as_os_str().to_os_string();
                s.push(suffix);
                std::path::PathBuf::from(s)
            };
            if candidate.exists() {
                let _ = fs::set_permissions(&candidate, fs::Permissions::from_mode(0o600));
            }
        }
    }
    #[cfg(not(unix))]
    {
        let _ = db_path;
    }
}

const SENT_ROW: &str =
    "scope_key = ?1 AND op_id = ?2 AND op_name = ?3 AND ticket = ?4 AND status = 'pending'";
const NEW_TICKET: &str = "lower(hex(randomblob(16)))";

/// Additive and idempotent, independent of `user_version`: adds the `ticket` column when missing
/// and gives every ticketless row (pre-upgrade or written by an older build) a fresh one.
fn add_outbox_tickets(conn: &Connection) -> Result<(), String> {
    let tx = rusqlite::Transaction::new_unchecked(conn, rusqlite::TransactionBehavior::Immediate)
        .map_err(|e| format!("Failed to start outbox ticket migration: {e}"))?;
    let has_ticket = tx
        .query_row(
            "SELECT 1 FROM pragma_table_info('outbox_ops') WHERE name = 'ticket'",
            [],
            |_| Ok(()),
        )
        .optional()
        .map_err(|e| format!("Failed to inspect outbox schema: {e}"))?
        .is_some();
    if !has_ticket {
        tx.execute("ALTER TABLE outbox_ops ADD COLUMN ticket TEXT", [])
            .map_err(|e| format!("Failed to add outbox ticket column: {e}"))?;
    }
    tx.execute(
        &format!("UPDATE outbox_ops SET ticket = {NEW_TICKET} WHERE ticket IS NULL"),
        [],
    )
    .map_err(|e| format!("Failed to backfill outbox tickets: {e}"))?;
    tx.commit()
        .map_err(|e| format!("Failed to commit outbox ticket migration: {e}"))
}

pub struct OfflineDb {
    conn: Mutex<Connection>,
}

impl OfflineDb {
    pub fn open(config_dir: &Path) -> Result<Self, String> {
        ensure_private_dir(config_dir)?;
        let db_path = config_dir.join("mailbox.sqlite3");
        let conn = Connection::open(&db_path)
            .map_err(|e| format!("Failed to open offline SQLite database: {e}"))?;

        conn.execute_batch(
            "
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = NORMAL;
            PRAGMA foreign_keys = ON;
            PRAGMA busy_timeout = 5000;
            ",
        )
        .map_err(|e| format!("Failed to configure SQLite PRAGMAs: {e}"))?;

        let current_version: i32 = conn
            .query_row("PRAGMA user_version", [], |row| row.get(0))
            .unwrap_or(0);

        if current_version < SCHEMA_VERSION {
            // Create or upgrade in place: v2 added cursor, outbox retry and fts_sig columns; v3 the walk and
            // detail queue; v4 the confirmed account list, the cursor flag and the ticket counter.
            conn.execute_batch(
                "
                CREATE TABLE IF NOT EXISTS mailbox_snapshot (
                    scope_key TEXT PRIMARY KEY,
                    server_url TEXT NOT NULL,
                    user TEXT NOT NULL,
                    boot_json TEXT,
                    accounts_json TEXT NOT NULL,
                    proposals_json TEXT NOT NULL,
                    todos_json TEXT NOT NULL,
                    imap_configs_json TEXT NOT NULL,
                    latest_seq INTEGER NOT NULL DEFAULT 0,
                    seen_op_ids_json TEXT NOT NULL DEFAULT '[]',
                    updated_at INTEGER NOT NULL,
                    accounts_confirmed INTEGER NOT NULL DEFAULT 0,
                    cursor_initialized INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    scope_key TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    email_account TEXT NOT NULL,
                    folder_state TEXT NOT NULL,
                    last_message_at TEXT NOT NULL,
                    seen INTEGER NOT NULL,
                    starred INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    fts_sig TEXT NOT NULL DEFAULT '',
                    row_json TEXT NOT NULL,
                    seen_gen INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (scope_key, thread_id)
                );

                CREATE TABLE IF NOT EXISTS sync_walk (
                    scope_key TEXT PRIMARY KEY,
                    generation INTEGER NOT NULL DEFAULT 0,
                    after_id TEXT,
                    completed_generation INTEGER NOT NULL DEFAULT 0,
                    completed_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS detail_queue (
                    scope_key TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 0,
                    ticket INTEGER NOT NULL,
                    PRIMARY KEY (scope_key, thread_id)
                );

                CREATE TABLE IF NOT EXISTS detail_ticket (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_conversations_scope_date
                    ON conversations (scope_key, last_message_at DESC);

                CREATE TABLE IF NOT EXISTS conversation_details (
                    scope_key TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    body_text TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (scope_key, thread_id)
                );

                CREATE INDEX IF NOT EXISTS idx_details_scope_updated
                    ON conversation_details (scope_key, updated_at DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
                    scope_key UNINDEXED,
                    thread_id UNINDEXED,
                    subject,
                    snippet,
                    participants,
                    body_text
                );

                CREATE TABLE IF NOT EXISTS outbox_ops (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    op_id TEXT NOT NULL UNIQUE,
                    op_name TEXT NOT NULL,
                    method TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    via TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT ''
                );
                ",
            )
            .map_err(|e| format!("Failed to initialize SQLite v2 schema: {e}"))?;

            // Add v2 columns if upgrading an existing v1 database in-place.
            let _ = conn.execute(
                "ALTER TABLE mailbox_snapshot ADD COLUMN seen_op_ids_json TEXT NOT NULL DEFAULT '[]'",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE conversations ADD COLUMN starred INTEGER NOT NULL DEFAULT 0",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE conversations ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE conversations ADD COLUMN fts_sig TEXT NOT NULL DEFAULT ''",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE conversations ADD COLUMN seen_gen INTEGER NOT NULL DEFAULT 0",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE outbox_ops ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE outbox_ops ADD COLUMN next_retry_at INTEGER NOT NULL DEFAULT 0",
                [],
            );
            for column in ["accounts_confirmed", "cursor_initialized"] {
                let _ = conn.execute(
                    &format!("ALTER TABLE mailbox_snapshot ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"),
                    [],
                );
            }
            // v3 treated an empty list as unknown and a zero cursor as unseeded; keep that reading.
            conn.execute_batch(
                "UPDATE mailbox_snapshot SET accounts_confirmed = 1 WHERE json_array_length(accounts_json) > 0;
                 UPDATE mailbox_snapshot SET cursor_initialized = 1 WHERE latest_seq > 0;
                 INSERT OR IGNORE INTO detail_ticket (id, last) SELECT 1, COALESCE(MAX(ticket), 0) FROM detail_queue;",
            )
            .map_err(|e| format!("Failed to migrate SQLite to v4: {e}"))?;
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outbox_scope_status_id
                    ON outbox_ops (scope_key, status, id ASC)",
                [],
            )
            .map_err(|e| format!("Failed to create outbox index: {e}"))?;
            conn.execute_batch(&format!("PRAGMA user_version = {SCHEMA_VERSION};"))
                .map_err(|e| format!("Failed to bump SQLite user_version: {e}"))?;
        }
        add_outbox_tickets(&conn)?;

        tighten_db_permissions(&db_path);
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn load_snapshot(
        &self,
        server_url: &str,
        user: Option<&str>,
    ) -> Result<Option<OfflineSnapshotOutput>, String> {
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;

        let meta_row: Option<(
            String,
            String,
            String,
            Option<String>,
            String,
            String,
            String,
            String,
            i64,
            i64,
        )> = if let Some(u) = user.filter(|s| !s.trim().is_empty()) {
            let scope = make_scope_key(server_url, u);
            conn.query_row(
                "SELECT scope_key, server_url, user, boot_json, accounts_json, proposals_json, todos_json, imap_configs_json, latest_seq, updated_at
                 FROM mailbox_snapshot WHERE scope_key = ?1",
                params![scope],
                |row| {
                    Ok((
                        row.get(0)?,
                        row.get(1)?,
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                        row.get(5)?,
                        row.get(6)?,
                        row.get(7)?,
                        row.get(8)?,
                        row.get(9)?,
                    ))
                },
            )
            .optional()
            .map_err(|e| format!("Failed to query snapshot: {e}"))?
        } else {
            conn.query_row(
                "SELECT scope_key, server_url, user, boot_json, accounts_json, proposals_json, todos_json, imap_configs_json, latest_seq, updated_at
                 FROM mailbox_snapshot WHERE lower(server_url) = lower(?1) ORDER BY updated_at DESC LIMIT 1",
                params![server_url.trim()],
                |row| {
                    Ok((
                        row.get(0)?,
                        row.get(1)?,
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                        row.get(5)?,
                        row.get(6)?,
                        row.get(7)?,
                        row.get(8)?,
                        row.get(9)?,
                    ))
                },
            )
            .optional()
            .map_err(|e| format!("Failed to query latest snapshot: {e}"))?
        };

        let Some((
            scope_key,
            saved_server,
            saved_user,
            boot_json,
            accounts_json,
            proposals_json,
            todos_json,
            imap_configs_json,
            latest_seq,
            updated_at,
        )) = meta_row
        else {
            return Ok(None);
        };

        let mut conv_stmt = conn
            .prepare(
                &format!("SELECT c.row_json FROM conversations c WHERE c.scope_key = ?1 AND {VISIBLE}
                 ORDER BY c.last_message_at DESC, c.thread_id DESC LIMIT 500"),
            )
            .map_err(|e| format!("Failed to prepare conversations query: {e}"))?;
        let conversations: Vec<Value> = conv_stmt
            .query_map(params![&scope_key], |row| row.get::<_, String>(0))
            .map_err(|e| format!("Failed to read conversations: {e}"))?
            .filter_map(|r| r.ok())
            .filter_map(|raw| serde_json::from_str::<Value>(&raw).ok())
            .collect();

        // Hydrate only the 25 most recent details at startup to keep boot instant; older ones load on demand.
        let mut detail_stmt = conn
            .prepare(
                &format!("SELECT d.thread_id, d.detail_json FROM conversation_details d
                 LEFT JOIN conversations c ON c.scope_key = d.scope_key AND c.thread_id = d.thread_id
                 WHERE d.scope_key = ?1 AND {VISIBLE} ORDER BY d.updated_at DESC LIMIT 25"),
            )
            .map_err(|e| format!("Failed to prepare details query: {e}"))?;
        let mut details = HashMap::new();
        let detail_iter = detail_stmt
            .query_map(params![&scope_key], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })
            .map_err(|e| format!("Failed to read details: {e}"))?;
        for item in detail_iter.flatten() {
            if let Ok(parsed) = serde_json::from_str::<Value>(&item.1) {
                details.insert(item.0, parsed);
            }
        }

        let pending_outbox_count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1 AND status = 'pending'",
                params![&scope_key],
                |row| row.get(0),
            )
            .unwrap_or(0);
        let conflict_outbox_count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1 AND status = 'conflict'",
                params![&scope_key],
                |row| row.get(0),
            )
            .unwrap_or(0);

        Ok(Some(OfflineSnapshotOutput {
            server_url: saved_server,
            user: saved_user,
            boot: boot_json.and_then(|s| serde_json::from_str(&s).ok()),
            accounts: serde_json::from_str(&accounts_json).unwrap_or_default(),
            conversations,
            details,
            proposals: serde_json::from_str(&proposals_json).unwrap_or_default(),
            todos: serde_json::from_str(&todos_json).unwrap_or_default(),
            imap_configs: serde_json::from_str(&imap_configs_json)
                .unwrap_or(Value::Object(Default::default())),
            latest_seq,
            pending_outbox_count: pending_outbox_count.max(0) as usize,
            conflict_outbox_count: conflict_outbox_count.max(0) as usize,
            updated_at,
        }))
    }

    /// Upserts frontend metadata and conversation rows. A caller-supplied list may be partial, so this
    /// never prunes rows and never moves the delta cursor; only a completed walk reconciles deletions.
    /// The frontend list may be stale, so `accounts` is stored only until native sync confirms a list,
    /// and it never confirms one: only `save_confirmed_meta` decides which accounts are readable.
    pub fn save_snapshot(
        &self,
        server_url: &str,
        user: &str,
        snapshot: OfflineSnapshotInput,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let now = now_epoch_secs();
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start SQLite transaction: {e}"))?;

        let existing_boot: Option<String> = tx
            .query_row(
                "SELECT boot_json FROM mailbox_snapshot WHERE scope_key = ?1",
                params![&scope],
                |row| row.get(0),
            )
            .optional()
            .unwrap_or(None)
            .flatten();

        let sanitized_boot = strip_csrf_from_boot(snapshot.boot);
        let boot_str = match sanitized_boot {
            Some(b) => Some(serde_json::to_string(&b).unwrap_or_default()),
            None => existing_boot,
        };

        tx.execute(
            "INSERT INTO mailbox_snapshot (scope_key, server_url, user, boot_json, accounts_json, proposals_json, todos_json, imap_configs_json, latest_seq, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
             ON CONFLICT(scope_key) DO UPDATE SET
               boot_json = excluded.boot_json,
               accounts_json = CASE WHEN mailbox_snapshot.accounts_confirmed = 1
                 THEN mailbox_snapshot.accounts_json ELSE excluded.accounts_json END,
               proposals_json = excluded.proposals_json,
               todos_json = excluded.todos_json,
               imap_configs_json = excluded.imap_configs_json,
               updated_at = excluded.updated_at",
            params![
                &scope,
                server_url.trim(),
                user.trim(),
                boot_str,
                serde_json::to_string(&snapshot.accounts).unwrap_or_else(|_| "[]".to_string()),
                serde_json::to_string(&snapshot.proposals).unwrap_or_else(|_| "[]".to_string()),
                serde_json::to_string(&snapshot.todos).unwrap_or_else(|_| "[]".to_string()),
                serde_json::to_string(&snapshot.imap_configs).unwrap_or_else(|_| "{}".to_string()),
                0,
                now,
            ],
        )
        .map_err(|e| format!("Failed to upsert mailbox snapshot: {e}"))?;

        Self::upsert_conversations_in_tx(&tx, &scope, &snapshot.conversations, None)?;

        tx.commit()
            .map_err(|e| format!("Failed to commit SQLite snapshot: {e}"))?;
        Ok(())
    }

    /// Native sync's account list is the only source of confirmed grants; an empty list hides every
    /// row. Proposals, todos and IMAP configs that failed to load are `None` and keep their stored value.
    pub fn save_confirmed_meta(
        &self,
        server_url: &str,
        user: &str,
        accounts: &[Value],
        proposals: Option<&[Value]>,
        todos: Option<&[Value]>,
        imap_configs: Option<&Value>,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start metadata save: {e}"))?;
        ensure_scope_rows(&tx, &scope, server_url, user)?;
        tx.execute(
            "UPDATE mailbox_snapshot SET accounts_json = ?2, accounts_confirmed = 1, updated_at = ?3 WHERE scope_key = ?1",
            params![&scope, serde_json::to_string(accounts).unwrap_or_else(|_| "[]".to_string()), now_epoch_secs()],
        )
        .map_err(|e| format!("Failed to confirm accounts: {e}"))?;
        write_meta_columns(
            &tx,
            &scope,
            &[
                ("proposals_json", rows_json(proposals)),
                ("todos_json", rows_json(todos)),
                ("imap_configs_json", imap_configs.map(Value::to_string)),
            ],
        )?;
        tx.commit().map_err(|e| format!("Failed to commit metadata: {e}"))
    }

    /// Marks a thread for refetch while keeping its cached body readable offline.
    pub fn queue_detail_refresh(&self, server_url: &str, user: &str, thread_id: &str) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start detail refresh: {e}"))?;
        enqueue_details_in_tx(&tx, &scope, &[thread_id.to_string()])?;
        tx.commit().map_err(|e| format!("Failed to queue detail refresh: {e}"))
    }

    fn upsert_conversations_in_tx(
        tx: &rusqlite::Transaction<'_>,
        scope: &str,
        rows: &[Value],
        seen_gen: Option<i64>,
    ) -> Result<(), String> {
        let mut get_existing = tx
            .prepare("SELECT fts_sig FROM conversations WHERE scope_key = ?1 AND thread_id = ?2")
            .map_err(|e| format!("Failed to prepare fts_sig check: {e}"))?;
        let mut get_body = tx
            .prepare("SELECT body_text FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2")
            .map_err(|e| format!("Failed to prepare body lookup: {e}"))?;
        let mut upsert_conv = tx
            .prepare(
                "INSERT INTO conversations (scope_key, thread_id, email_account, folder_state, last_message_at, seen, starred, pinned, fts_sig, row_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
                 ON CONFLICT(scope_key, thread_id) DO UPDATE SET
                   email_account = excluded.email_account,
                   folder_state = excluded.folder_state,
                   last_message_at = excluded.last_message_at,
                   seen = excluded.seen,
                   starred = excluded.starred,
                   pinned = excluded.pinned,
                   fts_sig = excluded.fts_sig,
                   row_json = excluded.row_json
                 WHERE COALESCE(json_extract(conversations.row_json, '$.thread_rev'), 0)
                    <= COALESCE(json_extract(excluded.row_json, '$.thread_rev'), 0)",
            )
            .map_err(|e| format!("Failed to prepare conversation upsert: {e}"))?;
        let mut mark_seen = tx
            .prepare("UPDATE conversations SET seen_gen = MAX(seen_gen, ?3) WHERE scope_key = ?1 AND thread_id = ?2")
            .map_err(|e| format!("Failed to prepare seen marker: {e}"))?;
        let mut del_fts = tx
            .prepare("DELETE FROM conversations_fts WHERE scope_key = ?1 AND thread_id = ?2")
            .map_err(|e| format!("Failed to prepare FTS delete: {e}"))?;
        let mut ins_fts = tx
            .prepare(
                "INSERT INTO conversations_fts (scope_key, thread_id, subject, snippet, participants, body_text)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            )
            .map_err(|e| format!("Failed to prepare FTS insert: {e}"))?;

        for row in rows {
            let Some(thread_id) = row.get("thread_id").and_then(Value::as_str) else {
                continue;
            };
            let email_account = row.get("email_account").and_then(Value::as_str).unwrap_or("");
            let folder_state = row.get("folder_state").and_then(Value::as_str).unwrap_or("inbox");
            let last_message_at = row.get("last_message_at").and_then(Value::as_str).unwrap_or("");
            let seen = if row.get("seen").and_then(Value::as_bool).unwrap_or(false) { 1 } else { 0 };
            let starred = if row.get("starred").and_then(Value::as_bool).unwrap_or(false) { 1 } else { 0 };
            let pinned = if row.get("pinned").and_then(Value::as_bool).unwrap_or(false) { 1 } else { 0 };
            let subject = row.get("subject").and_then(Value::as_str).unwrap_or("");
            let snippet = row.get("snippet").and_then(Value::as_str).unwrap_or("");
            let participants = row
                .get("participants")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<_>>()
                        .join(" ")
                })
                .unwrap_or_default();
            let fts_sig = format!("{subject}\u{1f}{snippet}\u{1f}{participants}");
            let raw_json = serde_json::to_string(row).unwrap_or_else(|_| "{}".to_string());

            let prev_sig: Option<String> = get_existing
                .query_row(params![scope, thread_id], |r| r.get(0))
                .optional()
                .unwrap_or(None);

            let changed = upsert_conv
                .execute(params![
                    scope,
                    thread_id,
                    email_account,
                    folder_state,
                    last_message_at,
                    seen,
                    starred,
                    pinned,
                    &fts_sig,
                    raw_json
                ])
                .map_err(|e| format!("Failed to upsert conversation: {e}"))?;
            if let Some(generation) = seen_gen {
                mark_seen
                    .execute(params![scope, thread_id, generation])
                    .map_err(|e| format!("Failed to mark conversation seen: {e}"))?;
            }

            // A row older than the cached thread_rev is skipped above and keeps its FTS entry.
            if changed > 0 && prev_sig.as_deref() != Some(fts_sig.as_str()) {
                let cached_body: String = get_body
                    .query_row(params![scope, thread_id], |r| r.get(0))
                    .optional()
                    .unwrap_or(None)
                    .unwrap_or_default();
                del_fts
                    .execute(params![scope, thread_id])
                    .map_err(|e| format!("Failed to clear old FTS row: {e}"))?;
                ins_fts
                    .execute(params![
                        scope,
                        thread_id,
                        subject,
                        snippet,
                        participants,
                        cached_body
                    ])
                    .map_err(|e| format!("Failed to index conversation in FTS5: {e}"))?;
            }
        }
        Ok(())
    }

    pub fn save_detail(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
        detail: &Value,
        raw_body_text: &str,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start detail transaction: {e}"))?;
        Self::save_detail_in_tx(&tx, &scope, thread_id, detail, raw_body_text, true)?;
        tx.commit()
            .map_err(|e| format!("Failed to commit conversation detail: {e}"))?;
        Ok(())
    }

    /// Returns false when the answer is older than the cached detail or row and was discarded.
    /// `full_context` says whether the answer was fetched with linked context. An answer without it
    /// keeps the cached `context_lens`; `context_complete` records whether the stored lens came from a
    /// full-context read, so an empty lens is a confirmed "no links" only when it is true.
    fn save_detail_in_tx(
        tx: &rusqlite::Transaction<'_>,
        scope: &str,
        thread_id: &str,
        detail: &Value,
        raw_body_text: &str,
        full_context: bool,
    ) -> Result<bool, String> {
        let scope = scope.to_string();
        let now = now_epoch_secs();
        let body_text = if raw_body_text.trim().is_empty() {
            extract_detail_plain_text(detail)
        } else {
            decode_html_to_plain_text(raw_body_text)
        };

        // thread_rev only grows on the server, so a snapshot below the cached detail or list row was
        // read earlier and must not undo it. Within one snapshot age, a draft keeps its higher cached
        // revision. Drafts only leave the active set by sending, which bumps thread_rev, so a snapshot
        // at the cached detail's revision that omits a cached draft was read before that draft was saved.
        let cached = read_cached_detail(tx, &scope, thread_id)?;
        let row_rev: Option<i64> = tx
            .query_row(
                "SELECT CASE json_type(row_json, '$.thread_rev') WHEN 'integer' THEN json_extract(row_json, '$.thread_rev') END
                 FROM conversations WHERE scope_key = ?1 AND thread_id = ?2",
                params![&scope, thread_id],
                |r| r.get(0),
            )
            .optional()
            .map_err(|e| format!("Failed to read cached thread revision: {e}"))?
            .flatten();
        let known_rev = cached.as_ref().and_then(detail_thread_rev).max(row_rev);
        if matches!((known_rev, detail_thread_rev(detail)), (Some(known), Some(new)) if known > new) {
            return Ok(false);
        }
        let cached_drafts = cached
            .as_ref()
            .and_then(|c| c.get("drafts").and_then(Value::as_array).cloned())
            .unwrap_or_default();
        let same_age = matches!(
            (cached.as_ref().and_then(detail_thread_rev), detail_thread_rev(detail)),
            (Some(a), Some(b)) if a == b
        );
        let mut detail = detail.clone();
        if let Some(obj) = detail.as_object_mut() {
            let cached_lens = cached.as_ref().filter(|_| !full_context).and_then(|c| {
                let complete = c.get("context_complete").cloned().unwrap_or(Value::Bool(false));
                Some((c.get("context_lens")?.clone(), complete))
            });
            let (lens, complete) = match cached_lens {
                Some(kept) => (Some(kept.0), kept.1),
                None => (None, Value::Bool(full_context)),
            };
            if let Some(lens) = lens {
                obj.insert("context_lens".to_string(), lens);
            }
            obj.insert("context_complete".to_string(), complete);
        }
        if let Some(drafts) = detail.get_mut("drafts").and_then(Value::as_array_mut) {
            for d in drafts.iter_mut() {
                let newer = cached_drafts.iter().find(|c| {
                    c.get("name") == d.get("name")
                        && int_field(c, "draft_revision") > int_field(d, "draft_revision")
                });
                if let Some(newer) = newer {
                    *d = newer.clone();
                }
            }
            if same_age {
                let omitted: Vec<Value> = cached_drafts
                    .iter()
                    .filter(|c| !drafts.iter().any(|d| d.get("name") == c.get("name")))
                    .cloned()
                    .collect();
                drafts.extend(omitted);
            }
        }
        let detail = &detail;
        let detail_json = serde_json::to_string(detail)
            .map_err(|e| format!("Failed to serialize conversation detail: {e}"))?;

        // Merge detail.thread into any existing list row so narrow detail payloads never wipe
        // last_message_at, message_count, imap_folder, pending_proposals, or open_todos.
        if let Some(thread_obj) = detail.get("thread").and_then(Value::as_object) {
            let existing_row: Option<Value> = tx
                .query_row(
                    "SELECT row_json FROM conversations WHERE scope_key = ?1 AND thread_id = ?2",
                    params![&scope, thread_id],
                    |r| r.get::<_, String>(0),
                )
                .optional()
                .unwrap_or(None)
                .and_then(|raw| serde_json::from_str::<Value>(&raw).ok());

            let mut merged = match existing_row {
                Some(Value::Object(map)) => map,
                _ => serde_json::Map::new(),
            };
            for (k, v) in thread_obj {
                merged.insert(k.clone(), v.clone());
            }
            if let Some(last_date) = detail
                .get("messages")
                .and_then(Value::as_array)
                .and_then(|msgs| msgs.last())
                .and_then(|m| m.get("communication_date"))
                .and_then(Value::as_str)
            {
                let prev_date = merged
                    .get("last_message_at")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                if prev_date.is_empty() || last_date > prev_date {
                    merged.insert(
                        "last_message_at".to_string(),
                        Value::String(last_date.to_string()),
                    );
                }
            }
            if let Some(msgs) = detail.get("messages").and_then(Value::as_array) {
                if !merged.contains_key("message_count") || !msgs.is_empty() {
                    merged.insert("message_count".to_string(), Value::from(msgs.len() as u64));
                }
            }
            if let Some(props) = detail.get("proposals").and_then(Value::as_array) {
                let pending = props
                    .iter()
                    .filter(|p| p.get("status").and_then(Value::as_str) == Some("proposed"))
                    .count();
                merged.insert("pending_proposals".to_string(), Value::from(pending as u64));
            }
            if let Some(todos) = detail.get("todos").and_then(Value::as_array) {
                let open = todos
                    .iter()
                    .filter(|t| t.get("status").and_then(Value::as_str) == Some("Open"))
                    .count();
                merged.insert("open_todos".to_string(), Value::from(open as u64));
            }
            let merged_val = Value::Object(merged);
            let generation = current_generation(tx, &scope)?;
            Self::upsert_conversations_in_tx(tx, &scope, std::slice::from_ref(&merged_val), Some(generation))?;
        }

        tx.execute(
            "INSERT INTO conversation_details (scope_key, thread_id, detail_json, body_text, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(scope_key, thread_id) DO UPDATE SET
               detail_json = excluded.detail_json,
               body_text = excluded.body_text,
               updated_at = excluded.updated_at",
            params![&scope, thread_id, detail_json, &body_text, now],
        )
        .map_err(|e| format!("Failed to upsert conversation detail: {e}"))?;

        let subject = detail
            .get("thread")
            .and_then(|t| t.get("subject"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let snippet = detail
            .get("thread")
            .and_then(|t| t.get("snippet"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let participants = detail
            .get("thread")
            .and_then(|t| t.get("participants"))
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(" ")
            })
            .unwrap_or_default();

        tx.execute(
            "DELETE FROM conversations_fts WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id],
        )
        .map_err(|e| format!("Failed to refresh FTS row: {e}"))?;
        tx.execute(
            "INSERT INTO conversations_fts (scope_key, thread_id, subject, snippet, participants, body_text)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![&scope, thread_id, subject, snippet, participants, &body_text],
        )
        .map_err(|e| format!("Failed to insert FTS detail row: {e}"))?;

        Ok(true)
    }

    /// Puts a server-confirmed draft into the cached detail. The cache wins when it already holds
    /// this draft at the same or a higher revision (sealing and undo keep the revision), or when it
    /// omits the draft in a snapshot read after the thread moved past the draft's base_thread_rev
    /// (the draft was sent or otherwise left the active set). A queued fetch of the thread gets a new
    /// ticket, so a batch answer read before this save is discarded and the thread is fetched again.
    /// Returns the cached detail afterwards, or None when the thread has no readable cached detail.
    pub fn merge_saved_draft(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
        draft: &Value,
    ) -> Result<Option<Value>, String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start draft transaction: {e}"))?;
        tx.execute(
            "UPDATE detail_queue SET ticket = ?3 WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id, next_ticket(&tx)?],
        )
        .map_err(|e| format!("Failed to invalidate detail claim: {e}"))?;
        let cached = match thread_visible(&tx, &scope, thread_id)? {
            true => read_cached_detail(&tx, &scope, thread_id)?,
            false => None,
        };
        let Some(Value::Object(mut detail)) = cached else {
            tx.commit().map_err(|e| format!("Failed to commit draft claim: {e}"))?;
            return Ok(None);
        };
        let name = draft.get("name");
        let cached = detail.get("drafts").and_then(Value::as_array).cloned().unwrap_or_default();
        let known = cached.iter().find(|d| d.get("name") == name);
        let keep_cache = match known {
            Some(d) => int_field(d, "draft_revision") >= int_field(draft, "draft_revision"),
            None => matches!(
                (detail.get("thread").and_then(|t| int_field(t, "thread_rev")), int_field(draft, "base_thread_rev")),
                (Some(seen), Some(base)) if seen > base
            ),
        };
        if keep_cache {
            tx.commit().map_err(|e| format!("Failed to commit draft claim: {e}"))?;
            return Ok(Some(Value::Object(detail)));
        }
        let drafts = std::iter::once(draft.clone())
            .chain(cached.into_iter().filter(|d| d.get("name") != name))
            .collect();
        detail.insert("drafts".to_string(), Value::Array(drafts));
        let detail = Value::Object(detail);
        let detail_json = serde_json::to_string(&detail)
            .map_err(|e| format!("Failed to serialize conversation detail: {e}"))?;
        tx.execute(
            "UPDATE conversation_details SET detail_json = ?3 WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id, detail_json],
        )
        .map_err(|e| format!("Failed to save draft into cached detail: {e}"))?;
        tx.commit()
            .map_err(|e| format!("Failed to commit draft into cached detail: {e}"))?;
        Ok(Some(detail))
    }

    pub fn get_detail(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
    ) -> Result<Option<Value>, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let raw: Option<String> = conn
            .query_row(
                &format!("SELECT d.detail_json FROM conversation_details d
                 LEFT JOIN conversations c ON c.scope_key = d.scope_key AND c.thread_id = d.thread_id
                 WHERE d.scope_key = ?1 AND d.thread_id = ?2 AND {VISIBLE}"),
                params![&scope, thread_id],
                |row| row.get(0),
            )
            .optional()
            .map_err(|e| format!("Failed to read cached detail: {e}"))?;
        Ok(raw.and_then(|s| serde_json::from_str(&s).ok()))
    }

    /// Pages through every cached conversation, newest first, keyset by (last_message_at, thread_id).
    pub fn query_conversations(
        &self,
        server_url: &str,
        user: &str,
        q: &ConversationQuery,
    ) -> Result<ConversationPage, String> {
        use rusqlite::types::Value as Sql;
        let scope = make_scope_key(server_url, user);
        let limit = q.limit.clamp(1, 500);
        let mut sql = format!("SELECT c.row_json, c.last_message_at, c.thread_id FROM conversations c WHERE c.scope_key = ?1 AND {VISIBLE}");
        let mut args: Vec<Sql> = vec![Sql::Text(scope.clone())];
        let mut bind = |sql: &mut String, clause: &str, values: Vec<Sql>| {
            let mut clause = clause.to_string();
            for v in values {
                args.push(v);
                clause = clause.replacen("?_", &format!("?{}", args.len()), 1);
            }
            sql.push_str(" AND ");
            sql.push_str(&clause);
        };
        if let Some(acct) = q.email_account.as_deref().filter(|s| !s.is_empty()) {
            bind(&mut sql, "c.email_account = ?_", vec![Sql::Text(acct.to_string())]);
        }
        if q.unread_only {
            bind(&mut sql, "c.seen = 0", vec![]);
        }
        match q.folder.as_deref().unwrap_or("inbox") {
            "starred" => bind(&mut sql, "c.starred = 1", vec![]),
            "pinned" => bind(&mut sql, "c.pinned = 1", vec![]),
            f @ ("inbox" | "archived" | "snoozed" | "trashed") => {
                bind(&mut sql, "c.folder_state = ?_", vec![Sql::Text(f.to_string())])
            }
            _ => {}
        }
        if let Some(before) = &q.before {
            bind(
                &mut sql,
                "(c.last_message_at, c.thread_id) < (?_, ?_)",
                vec![Sql::Text(before.last_message_at.clone()), Sql::Text(before.thread_id.clone())],
            );
        }
        let q_lower = q.query.as_deref().unwrap_or("").trim().to_lowercase();
        if !q_lower.is_empty() {
            let hay = "instr(lower(COALESCE(json_extract(c.row_json, '$.subject'), '') || ' ' || COALESCE(json_extract(c.row_json, '$.snippet'), '')
                || ' ' || COALESCE((SELECT group_concat(p.value, ' ') FROM json_each(c.row_json, '$.participants') p), '')), ?_) > 0";
            let fts_q = if q_lower.chars().count() >= 2 { sanitize_fts_query(&q_lower) } else { String::new() };
            if fts_q.is_empty() {
                bind(&mut sql, hay, vec![Sql::Text(q_lower)]);
            } else {
                bind(
                    &mut sql,
                    &format!("(c.thread_id IN (SELECT thread_id FROM conversations_fts WHERE scope_key = ?1 AND conversations_fts MATCH ?_) OR {hay})"),
                    vec![Sql::Text(fts_q), Sql::Text(q_lower)],
                );
            }
        }
        sql.push_str(&format!(" ORDER BY c.last_message_at DESC, c.thread_id DESC LIMIT {limit}"));

        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(&sql)
            .map_err(|e| format!("Failed to query SQLite conversations: {e}"))?;
        let raw: Vec<(String, String, String)> = stmt
            .query_map(rusqlite::params_from_iter(args), |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .map_err(|e| format!("Failed to iterate conversations: {e}"))?
            .collect::<Result<_, _>>()
            .map_err(|e| format!("Failed to read conversation row: {e}"))?;
        let next_before = (raw.len() == limit).then(|| {
            let (_, at, tid) = raw.last().cloned().unwrap_or_default();
            PageCursor { last_message_at: at, thread_id: tid }
        });
        let rows = raw.into_iter().filter_map(|(json, _, _)| serde_json::from_str(&json).ok()).collect();
        Ok(ConversationPage { rows, next_before })
    }

    pub fn search_fts(
        &self,
        server_url: &str,
        user: &str,
        raw_query: &str,
        limit: usize,
    ) -> Result<Vec<String>, String> {
        Ok(self.search_fts_rows(server_url, user, raw_query, limit)?.0)
    }

    pub fn search_fts_rows(
        &self,
        server_url: &str,
        user: &str,
        raw_query: &str,
        limit: usize,
    ) -> Result<(Vec<String>, Vec<Value>), String> {
        let fts_query = sanitize_fts_query(raw_query);
        if fts_query.is_empty() {
            return Ok((Vec::new(), Vec::new()));
        }
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(&format!(
                "SELECT c.thread_id, c.row_json FROM conversations_fts
                 JOIN conversations c ON c.scope_key = conversations_fts.scope_key AND c.thread_id = conversations_fts.thread_id
                 WHERE conversations_fts.scope_key = ?1 AND conversations_fts MATCH ?2 AND {VISIBLE}
                 ORDER BY bm25(conversations_fts) LIMIT ?3"
            ))
            .map_err(|e| format!("Failed to prepare FTS5 search: {e}"))?;
        let hits: Vec<(String, String)> = stmt
            .query_map(params![&scope, fts_query, limit.clamp(1, 500) as i64], |r| Ok((r.get(0)?, r.get(1)?)))
            .map_err(|e| format!("FTS5 search failed: {e}"))?
            .collect::<Result<_, _>>()
            .map_err(|e| format!("FTS5 row read failed: {e}"))?;
        let mut ids = Vec::with_capacity(hits.len());
        let mut rows = Vec::with_capacity(hits.len());
        for (tid, raw) in hits {
            if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                ids.push(tid);
                rows.push(val);
            }
        }
        Ok((ids, rows))
    }

    pub fn get_sync_cursor(&self, server_url: &str, user: &str) -> Result<SyncCursor, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let row: Option<(i64, String)> = conn
            .query_row(
                "SELECT latest_seq, seen_op_ids_json FROM mailbox_snapshot WHERE scope_key = ?1",
                params![&scope],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()
            .map_err(|e| format!("Failed to read sync cursor: {e}"))?;
        match row {
            Some((latest_seq, raw_seen)) => Ok(SyncCursor {
                latest_seq,
                seen_op_ids: serde_json::from_str(&raw_seen).unwrap_or_default(),
            }),
            None => Ok(SyncCursor::default()),
        }
    }

    /// True once a walk or legacy list seeded the delta cursor, or a delta page advanced it; a
    /// seeded cursor may legitimately sit at seq 0.
    pub fn cursor_initialized(&self, server_url: &str, user: &str) -> Result<bool, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.query_row(
            "SELECT cursor_initialized FROM mailbox_snapshot WHERE scope_key = ?1",
            params![&scope],
            |r| r.get::<_, bool>(0),
        )
        .optional()
        .map(Option::unwrap_or_default)
        .map_err(|e| format!("Failed to read cursor state: {e}"))
    }

    pub fn walk_state(&self, server_url: &str, user: &str) -> Result<WalkState, String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start walk read: {e}"))?;
        read_walk_state(&tx, &scope)
    }

    /// Opens the next generation unless a walk is already in progress, and returns the state to resume.
    pub fn begin_walk(&self, server_url: &str, user: &str) -> Result<WalkState, String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start walk: {e}"))?;
        ensure_scope_rows(&tx, &scope, server_url, user)?;
        tx.execute(
            "UPDATE sync_walk SET generation = generation + 1, after_id = '' WHERE scope_key = ?1 AND after_id IS NULL",
            params![&scope],
        )
        .map_err(|e| format!("Failed to open walk generation: {e}"))?;
        let state = read_walk_state(&tx, &scope)?;
        tx.commit().map_err(|e| format!("Failed to commit walk start: {e}"))?;
        Ok(state)
    }

    /// Commits one keyset page of the current walk together with its position. The last page
    /// (no next_after) reconciles deletions, so a partial or failed walk never removes anything.
    pub fn apply_walk_page(
        &self,
        server_url: &str,
        user: &str,
        after_id: &str,
        rows: &[Value],
        next_after: Option<&str>,
        as_of_seq: i64,
    ) -> Result<WalkState, String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start walk page: {e}"))?;
        ensure_scope_rows(&tx, &scope, server_url, user)?;
        let state = read_walk_state(&tx, &scope)?;
        if state.after_id.as_deref() != Some(after_id) {
            return Err("Walk position moved; page discarded.".to_string());
        }
        // The server orders by its own collation, so only a repeated position is detectable here.
        if next_after.is_some_and(|next| next == after_id) {
            return Err("Walk page did not advance the keyset.".to_string());
        }
        if after_id.is_empty() {
            seed_cursor(&tx, &scope, as_of_seq)?;
        }
        Self::upsert_conversations_in_tx(&tx, &scope, rows, Some(state.generation))?;
        enqueue_stale_details_in_tx(&tx, &scope, rows)?;
        match next_after {
            Some(next) => {
                tx.execute("UPDATE sync_walk SET after_id = ?2 WHERE scope_key = ?1", params![&scope, next])
                    .map_err(|e| format!("Failed to save walk position: {e}"))?;
            }
            None => {
                reconcile_walk_in_tx(&tx, &scope, state.generation)?;
                enqueue_detail_repair_in_tx(&tx, &scope)?;
                tx.execute(
                    "UPDATE sync_walk SET after_id = NULL, completed_generation = generation, completed_at = ?2 WHERE scope_key = ?1",
                    params![&scope, now_epoch_secs()],
                )
                .map_err(|e| format!("Failed to complete walk: {e}"))?;
            }
        }
        let next_state = read_walk_state(&tx, &scope)?;
        tx.commit().map_err(|e| format!("Failed to commit walk page: {e}"))?;
        Ok(next_state)
    }

    /// Old servers expose only a capped list: merge it, queue stale details, and never prune.
    pub fn merge_legacy_rows(&self, server_url: &str, user: &str, rows: &[Value], latest_seq: i64) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start legacy merge: {e}"))?;
        ensure_scope_rows(&tx, &scope, server_url, user)?;
        seed_cursor(&tx, &scope, latest_seq)?;
        Self::upsert_conversations_in_tx(&tx, &scope, rows, None)?;
        enqueue_stale_details_in_tx(&tx, &scope, rows)?;
        tx.execute("UPDATE sync_walk SET completed_at = ?2 WHERE scope_key = ?1", params![&scope, now_epoch_secs()])
            .map_err(|e| format!("Failed to stamp legacy refresh: {e}"))?;
        tx.commit().map_err(|e| format!("Failed to commit legacy merge: {e}"))
    }

    /// Queues the touched threads and advances the delta cursor in one transaction.
    #[allow(clippy::too_many_arguments)]
    pub fn apply_delta_page(
        &self,
        server_url: &str,
        user: &str,
        touched: &[String],
        latest_seq: i64,
        seen_op_ids: &[String],
        proposals: Option<&[Value]>,
        todos: Option<&[Value]>,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start delta page: {e}"))?;
        ensure_scope_rows(&tx, &scope, server_url, user)?;
        enqueue_details_in_tx(&tx, &scope, touched)?;
        write_meta_columns(&tx, &scope, &[("proposals_json", rows_json(proposals)), ("todos_json", rows_json(todos))])?;
        write_cursor(&tx, &scope, latest_seq, seen_op_ids)?;
        tx.commit().map_err(|e| format!("Failed to commit delta page: {e}"))
    }

    /// Claims the next detail fetches: delta-touched threads first, then newest threads. `skip` holds
    /// threads whose answer was rejected earlier in this tick; they stay queued for the next tick.
    pub fn next_detail_batch(
        &self,
        server_url: &str,
        user: &str,
        limit: usize,
        skip: &[String],
    ) -> Result<Vec<(String, i64)>, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(
                "SELECT q.thread_id, q.ticket FROM detail_queue q
                 LEFT JOIN conversations c ON c.scope_key = q.scope_key AND c.thread_id = q.thread_id
                 WHERE q.scope_key = ?1 AND q.thread_id NOT IN (SELECT value FROM json_each(?3))
                 ORDER BY q.priority DESC, c.last_message_at DESC, q.thread_id LIMIT ?2",
            )
            .map_err(|e| format!("Failed to prepare detail queue read: {e}"))?;
        let rows = stmt
            .query_map(params![&scope, limit as i64, Value::from(skip).to_string()], |r| Ok((r.get(0)?, r.get(1)?)))
            .map_err(|e| format!("Failed to read detail queue: {e}"))?;
        rows.collect::<Result<_, _>>().map_err(|e| format!("Failed to read detail queue row: {e}"))
    }

    pub fn detail_queue_len(&self, server_url: &str, user: &str) -> Result<usize, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.query_row("SELECT COUNT(*) FROM detail_queue WHERE scope_key = ?1", params![&scope], |r| r.get::<_, i64>(0))
            .map(|n| n.max(0) as usize)
            .map_err(|e| format!("Failed to count detail queue: {e}"))
    }

    /// Saves a batch answer in one transaction. Only claims whose ticket is still queued count: a
    /// changed ticket means a newer delta or a confirmed draft save re-queued the thread during the
    /// fetch, so its detail or missing answer is discarded and the thread stays queued; a vanished
    /// entry means a walk pruned it. Answers were read without linked context. A detail older than
    /// the cached revision keeps its claim queued and is returned, so the caller retries it later.
    pub fn apply_detail_batch(
        &self,
        server_url: &str,
        user: &str,
        claimed: &[(String, i64)],
        details: &[Value],
        missing: &[String],
    ) -> Result<Vec<String>, String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn.transaction().map_err(|e| format!("Failed to start detail batch: {e}"))?;
        let mut current = std::collections::HashSet::new();
        {
            let mut queued = tx
                .prepare("SELECT 1 FROM detail_queue WHERE scope_key = ?1 AND thread_id = ?2 AND ticket = ?3")
                .map_err(|e| format!("Failed to prepare claim check: {e}"))?;
            for (tid, ticket) in claimed {
                if queued.exists(params![&scope, tid, ticket]).map_err(|e| format!("Failed to check claim: {e}"))? {
                    current.insert(tid.as_str());
                }
            }
        }
        let is_claimed = |tid: &str| current.contains(tid);
        let mut retained: Vec<String> = Vec::new();
        for detail in details {
            let Some(tid) = detail.get("thread").and_then(|t| t.get("thread_id")).and_then(Value::as_str) else {
                continue;
            };
            if is_claimed(tid) && !Self::save_detail_in_tx(&tx, &scope, tid, detail, "", false)? {
                retained.push(tid.to_string());
            }
        }
        for tid in missing.iter().filter(|tid| is_claimed(tid)) {
            delete_thread_in_tx(&tx, &scope, tid)?;
        }
        for (tid, ticket) in claimed.iter().filter(|(tid, _)| !retained.contains(tid)) {
            tx.execute(
                "DELETE FROM detail_queue WHERE scope_key = ?1 AND thread_id = ?2 AND ticket = ?3",
                params![&scope, tid, ticket],
            )
            .map_err(|e| format!("Failed to release detail claim: {e}"))?;
        }
        tx.commit().map_err(|e| format!("Failed to commit detail batch: {e}"))?;
        Ok(retained)
    }

    pub fn enqueue_op(
        &self,
        server_url: &str,
        user: &str,
        op: OutboxOpInput,
    ) -> Result<usize, String> {
        if !ALLOWED_OUTBOX_OPS.contains(&op.op_name.as_str()) {
            return Err(format!(
                "Operation '{}' cannot be queued offline and requires a live server connection (GP-03).",
                op.op_name
            ));
        }
        let scope = make_scope_key(server_url, user);
        let now = now_epoch_secs();
        let params_json = serde_json::to_string(&op.params)
            .map_err(|e| format!("Failed to serialize outbox params: {e}"))?;
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let written = conn
            .execute(
                &format!(
                    "INSERT INTO outbox_ops (scope_key, op_id, op_name, method, params_json, via, status, created_at, next_retry_at, ticket)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'pending', ?7, 0, {NEW_TICKET})
                     ON CONFLICT(op_id) DO UPDATE SET
                       params_json = excluded.params_json,
                       status = 'pending',
                       next_retry_at = 0,
                       last_error = '',
                       ticket = excluded.ticket
                     WHERE outbox_ops.scope_key = excluded.scope_key AND outbox_ops.op_name = excluded.op_name"
                ),
                params![&scope, op.op_id, op.op_name, op.method, params_json, op.via, now],
            )
            .map_err(|e| format!("Failed to enqueue offline op: {e}"))?;
        if written == 0 {
            return Err(format!(
                "Operation id '{}' is already queued for another account or operation.",
                op.op_id
            ));
        }

        let count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1 AND status = 'pending'",
                params![&scope],
                |row| row.get(0),
            )
            .unwrap_or(0);
        Ok(count.max(0) as usize)
    }

    pub fn list_outbox(&self, server_url: &str, user: &str) -> Result<Vec<OutboxOpRecord>, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(
                "SELECT op_id, op_name, method, params_json, via, status, created_at, attempts, next_retry_at, last_error, ticket
                 FROM outbox_ops WHERE scope_key = ?1 ORDER BY id ASC",
            )
            .map_err(|e| format!("Failed to prepare outbox query: {e}"))?;
        let rows = stmt
            .query_map(params![&scope], |row| {
                let raw_params: String = row.get(3)?;
                Ok(OutboxOpRecord {
                    op_id: row.get(0)?,
                    op_name: row.get(1)?,
                    method: row.get(2)?,
                    params: serde_json::from_str(&raw_params)
                        .unwrap_or(Value::Object(Default::default())),
                    via: row.get(4)?,
                    status: row.get(5)?,
                    created_at: row.get(6)?,
                    attempts: row.get(7)?,
                    next_retry_at: row.get(8)?,
                    last_error: row.get(9)?,
                    ticket: row.get::<_, Option<String>>(10)?.unwrap_or_default(),
                })
            })
            .map_err(|e| format!("Failed to read outbox: {e}"))?;
        Ok(rows.filter_map(|r| r.ok()).collect())
    }

    /// Strict FIFO: returns contiguous pending ops ready to replay without letting later ops
    /// jump ahead of an earlier pending op waiting on retry backoff.
    pub fn list_due_outbox(
        &self,
        server_url: &str,
        user: &str,
        ignore_backoff: bool,
    ) -> Result<Vec<OutboxOpRecord>, String> {
        let now = now_epoch_secs();
        let all = self.list_outbox(server_url, user)?;
        let mut due = Vec::new();
        for op in all {
            if op.status != "pending" {
                continue;
            }
            if !ignore_backoff && op.next_retry_at > now {
                break;
            }
            due.push(op);
        }
        Ok(due)
    }

    pub fn retry_conflict_ops(&self, server_url: &str, user: &str) -> Result<usize, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let changed = conn
            .execute(
                &format!(
                    "UPDATE outbox_ops
                     SET status = 'pending', attempts = 0, next_retry_at = 0, last_error = '', ticket = {NEW_TICKET}
                     WHERE scope_key = ?1 AND status = 'conflict'"
                ),
                params![&scope],
            )
            .map_err(|e| format!("Failed to reset conflict ops: {e}"))?;
        Ok(changed)
    }

    pub fn discard_conflict_ops(&self, server_url: &str, user: &str) -> Result<usize, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let deleted = conn
            .execute(
                "DELETE FROM outbox_ops WHERE scope_key = ?1 AND status = 'conflict'",
                params![&scope],
            )
            .map_err(|e| format!("Failed to discard conflict ops: {e}"))?;
        Ok(deleted)
    }

    pub fn count_outbox(&self, server_url: &str, user: &str) -> (usize, usize) {
        let scope = make_scope_key(server_url, user);
        let Ok(conn) = self.conn.lock() else {
            return (0, 0);
        };
        let pending: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1 AND status = 'pending'",
                params![&scope],
                |r| r.get(0),
            )
            .unwrap_or(0);
        let conflicts: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1 AND status = 'conflict'",
                params![&scope],
                |r| r.get(0),
            )
            .unwrap_or(0);
        (pending.max(0) as usize, conflicts.max(0) as usize)
    }

    pub fn remove_outbox_op(&self, op_id: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute("DELETE FROM outbox_ops WHERE op_id = ?1", params![op_id])
            .map_err(|e| format!("Failed to remove outbox op: {e}"))?;
        Ok(())
    }

    /// True while the row the flush listed is still pending under the ticket it was listed with
    /// and is the scope's earliest pending row, whatever its backoff. An older row that became
    /// pending again mid-flush, such as a retried conflict, goes first.
    pub fn is_outbox_op_current(
        &self,
        server_url: &str,
        user: &str,
        sent: &OutboxOpRecord,
    ) -> Result<bool, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.query_row(
            &format!(
                "SELECT 1 FROM outbox_ops WHERE {SENT_ROW} AND id =
                   (SELECT MIN(id) FROM outbox_ops WHERE scope_key = ?1 AND status = 'pending')"
            ),
            params![&scope, sent.op_id, sent.op_name, sent.ticket],
            |_| Ok(()),
        )
        .optional()
        .map(|row| row.is_some())
        .map_err(|e| format!("Failed to check outbox op: {e}"))
    }

    /// Applies a replay result only to the row that was sent: same scope, operation and
    /// ticket, still pending. A coalesced edit, recreation or manual retry renews the ticket and
    /// makes the result `Superseded`, even when the payload returned to what was sent (A, B, A),
    /// so a stale ack, rejection or failure never deletes, quarantines or delays the newer row.
    pub fn settle_outbox_op(
        &self,
        server_url: &str,
        user: &str,
        sent: &OutboxOpRecord,
        result: OutboxReplayResult,
    ) -> Result<OutboxTransition, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let changed = match result {
            OutboxReplayResult::Acked => {
                conn.execute(
                &format!("DELETE FROM outbox_ops WHERE {SENT_ROW}"),
                params![&scope, sent.op_id, sent.op_name, sent.ticket],
            )
            }
            OutboxReplayResult::Transient(error) => conn.execute(
                &format!(
                    "UPDATE outbox_ops
                     SET attempts = attempts + 1,
                         next_retry_at = ?5 + CASE attempts WHEN 0 THEN 5 WHEN 1 THEN 15 WHEN 2 THEN 45 ELSE 120 END,
                         last_error = ?6
                     WHERE {SENT_ROW}"
                ),
                params![&scope, sent.op_id, sent.op_name, sent.ticket, now_epoch_secs(), error],
            ),
            OutboxReplayResult::Rejected(error) => conn.execute(
                &format!(
                    "UPDATE outbox_ops SET status = 'conflict', attempts = attempts + 1, last_error = ?5
                     WHERE {SENT_ROW}"
                ),
                params![&scope, sent.op_id, sent.op_name, sent.ticket, error],
            ),
        }
        .map_err(|e| format!("Failed to settle outbox op: {e}"))?;
        Ok(if changed > 0 {
            OutboxTransition::Applied
        } else {
            OutboxTransition::Superseded
        })
    }

    pub fn clear_scope(
        &self,
        server_url: &str,
        user: &str,
        preserve_outbox: bool,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start clear transaction: {e}"))?;
        tx.execute(
            "DELETE FROM mailbox_snapshot WHERE scope_key = ?1",
            params![&scope],
        )
        .map_err(|e| format!("Failed to clear snapshot: {e}"))?;
        tx.execute(
            "DELETE FROM conversations WHERE scope_key = ?1",
            params![&scope],
        )
        .map_err(|e| format!("Failed to clear conversations: {e}"))?;
        tx.execute(
            "DELETE FROM conversation_details WHERE scope_key = ?1",
            params![&scope],
        )
        .map_err(|e| format!("Failed to clear details: {e}"))?;
        for table in ["conversations_fts", "sync_walk", "detail_queue"] {
            tx.execute(&format!("DELETE FROM {table} WHERE scope_key = ?1"), params![&scope])
                .map_err(|e| format!("Failed to clear {table}: {e}"))?;
        }
        if !preserve_outbox {
            tx.execute(
                "DELETE FROM outbox_ops WHERE scope_key = ?1",
                params![&scope],
            )
            .map_err(|e| format!("Failed to clear outbox: {e}"))?;
        }
        tx.commit()
            .map_err(|e| format!("Failed to commit clear scope: {e}"))?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn incremental_sqlite_strips_csrf_decodes_german_fts_and_preserves_conflicts() {
        let tmp =
            std::env::temp_dir().join(format!("frappe-mail-sqlite-v2-test-{}", now_epoch_secs()));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();

        db.save_snapshot(
            "http://mailclient.localhost:18000",
            "alice@acme.example",
            OfflineSnapshotInput {
                boot: Some(json!({
                    "user": "alice@acme.example",
                    "brand_name": "Mail",
                    "csrf_token": "secret-must-not-persist"
                })),
                accounts: vec![json!({ "name": "Support", "enabled_in_mailclient": true })],
                conversations: vec![json!({
                    "thread_id": "t-1042",
                    "email_account": "Support",
                    "folder_state": "inbox",
                    "last_message_at": "2026-12-09 10:00:00",
                    "seen": false,
                    "subject": "Order SO-1042 shipment",
                    "snippet": "Can you ship Friday?",
                    "participants": ["clara@nordwerk.example"]
                })],
                proposals: vec![],
                todos: vec![],
                imap_configs: json!({}),
                latest_seq: 42,
            },
        )
        .unwrap();

        // CSRF token must be scrubbed from persisted SQLite boot payload.
        let loaded = db
            .load_snapshot("http://mailclient.localhost:18000", Some("alice@acme.example"))
            .unwrap()
            .unwrap();
        assert_eq!(
            loaded.boot.as_ref().unwrap().get("csrf_token").unwrap(),
            ""
        );

        // Save detail with German HTML entities and verify FTS5 finds decoded text!
        db.save_detail(
            "http://mailclient.localhost:18000",
            "alice@acme.example",
            "t-1042",
            &json!({
                "thread": {
                    "thread_id": "t-1042",
                    "subject": "Order SO-1042 shipment",
                    "snippet": "Can you ship Friday?",
                    "participants": ["clara@nordwerk.example"]
                },
                "messages": [{ "body_html": "<p>R&uuml;cksendung &amp; Gr&ouml;&szlig;e gepr&uuml;ft</p>" }]
            }),
            "",
        )
        .unwrap();

        let (hits, rows) = db
            .search_fts_rows(
                "http://mailclient.localhost:18000",
                "alice@acme.example",
                "Rücksendung",
                20,
            )
            .unwrap();
        assert_eq!(hits, vec!["t-1042".to_string()]);
        assert_eq!(rows.len(), 1);

        // Outbox retry + conflict preservation (never silently deleted!)
        let count = db
            .enqueue_op(
                "http://mailclient.localhost:18000",
                "alice@acme.example",
                OutboxOpInput {
                    op_id: "op_offline_1".to_string(),
                    op_name: "add_comment".to_string(),
                    method: "POST".to_string(),
                    params: json!({ "thread_id": "t-1042", "content": "Important note" }),
                    via: "human_ui".to_string(),
                },
            )
            .unwrap();
        assert_eq!(count, 1);

        settle_current(&db, "http://mailclient.localhost:18000", "alice@acme.example", "op_offline_1", OutboxReplayResult::Transient("HTTP 503".into()));
        assert_eq!(
            db.count_outbox("http://mailclient.localhost:18000", "alice@acme.example"),
            (1, 0)
        );
        settle_current(&db, "http://mailclient.localhost:18000", "alice@acme.example", "op_offline_1", OutboxReplayResult::Rejected("HTTP 409 Stale".into()));
        assert_eq!(
            db.count_outbox("http://mailclient.localhost:18000", "alice@acme.example"),
            (0, 1)
        );

        // Offline logout preserves pending/conflict outbox when preserve_outbox=true.
        db.clear_scope("http://mailclient.localhost:18000", "alice@acme.example", true)
            .unwrap();
        assert_eq!(
            db.count_outbox("http://mailclient.localhost:18000", "alice@acme.example"),
            (0, 1)
        );

        // seal_and_send is strictly forbidden offline.
        assert!(db
            .enqueue_op(
                "http://mailclient.localhost:18000",
                "alice@acme.example",
                OutboxOpInput {
                    op_id: "op_send".to_string(),
                    op_name: "seal_and_send".to_string(),
                    method: "POST".to_string(),
                    params: json!({ "draft_id": "D-1" }),
                    via: "human_ui".to_string(),
                },
            )
            .is_err());

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn migrates_v1_database_cleanly_to_v2() {
        let tmp = std::env::temp_dir().join(format!(
            "frappe-mail-offline-v1-mig-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let db_path = tmp.join("mailbox.sqlite3");

        // Create a legacy v1 schema (user_version = 0, no status/next_retry_at/seen_op_ids_json/fts_sig).
        {
            let conn = Connection::open(&db_path).unwrap();
            conn.execute_batch(
                "
                CREATE TABLE mailbox_snapshot (
                    scope_key TEXT PRIMARY KEY,
                    server_url TEXT NOT NULL,
                    user TEXT NOT NULL,
                    boot_json TEXT,
                    accounts_json TEXT NOT NULL,
                    proposals_json TEXT NOT NULL,
                    todos_json TEXT NOT NULL,
                    imap_configs_json TEXT NOT NULL,
                    latest_seq INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE conversations (
                    scope_key TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    email_account TEXT NOT NULL,
                    folder_state TEXT NOT NULL,
                    last_message_at TEXT NOT NULL,
                    seen INTEGER NOT NULL,
                    row_json TEXT NOT NULL,
                    PRIMARY KEY (scope_key, thread_id)
                );
                CREATE TABLE outbox_ops (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    op_id TEXT NOT NULL UNIQUE,
                    op_name TEXT NOT NULL,
                    method TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    via TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT ''
                );
                ",
            )
            .unwrap();
            let scope = make_scope_key("http://mailclient.localhost:18000", "alice@acme.example");
            conn.execute(
                "INSERT INTO outbox_ops (scope_key, op_id, op_name, method, params_json, via, created_at)
                 VALUES (?1, 'op_legacy', 'triage', 'POST', '{}', 'human_ui', 100)",
                params![scope],
            )
            .unwrap();
        }

        let db = OfflineDb::open(&tmp).unwrap();
        assert_eq!(
            db.count_outbox("http://mailclient.localhost:18000", "alice@acme.example"),
            (1, 0)
        );
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn detail_merge_preserves_list_fields_coalesces_drafts_hides_revoked_and_keeps_fifo() {
        let tmp = std::env::temp_dir().join(format!(
            "frappe-mail-offline-r2-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();
        let server = "http://mailclient.localhost:18000";
        let user = "alice@acme.example";

        db.save_snapshot(
            server,
            user,
            OfflineSnapshotInput {
                boot: None,
                accounts: vec![json!({ "name": "Support" })],
                conversations: vec![
                    json!({
                        "thread_id": "t-keep",
                        "email_account": "Support",
                        "folder_state": "inbox",
                        "last_message_at": "2026-12-09 10:00:00",
                        "message_count": 4,
                        "imap_folder": "INBOX",
                        "seen": false,
                        "subject": "Order keep",
                        "snippet": "Keep me",
                        "participants": ["a@b.example"]
                    }),
                    json!({
                        "thread_id": "t-revoked",
                        "email_account": "Executive",
                        "folder_state": "inbox",
                        "last_message_at": "2026-12-09 09:00:00",
                        "seen": false,
                        "subject": "Secret revoked thread",
                        "snippet": "Should be pruned",
                        "participants": ["ceo@b.example"]
                    }),
                ],
                proposals: vec![],
                todos: vec![],
                imap_configs: json!({}),
                latest_seq: 10,
            },
        )
        .unwrap();

        // save_detail with narrow detail.thread (missing last_message_at / imap_folder) must preserve them!
        db.save_detail(
            server,
            user,
            "t-keep",
            &json!({
                "thread": {
                    "thread_id": "t-keep",
                    "email_account": "Support",
                    "folder_state": "inbox",
                    "seen": true,
                    "subject": "Order keep",
                    "snippet": "Keep me",
                    "participants": ["a@b.example"]
                },
                "messages": [{ "body_html": "<p>Hello</p>" }],
                "proposals": [{ "status": "proposed" }],
                "todos": [{ "status": "Open" }]
            }),
            "",
        )
        .unwrap();

        let rows = db
            .query_conversations(server, user, &ConversationQuery { limit: 10, ..Default::default() })
            .unwrap()
            .rows;
        let keep_row = rows.iter().find(|r| r["thread_id"] == "t-keep").unwrap();
        assert_eq!(keep_row["last_message_at"], "2026-12-09 10:00:00");
        assert_eq!(keep_row["imap_folder"], "INBOX");
        assert_eq!(keep_row["pending_proposals"], 1);
        assert_eq!(keep_row["open_todos"], 1);

        // A caller snapshot is partial: it never prunes, and once native sync confirms the account
        // list the dropped account stays hidden.
        db.save_confirmed_meta(server, user, &[json!({ "name": "Support" })], None, None, None).unwrap();
        db.save_snapshot(
            server,
            user,
            OfflineSnapshotInput {
                boot: None,
                accounts: vec![json!({ "name": "Support" })],
                conversations: vec![keep_row.clone()],
                proposals: vec![],
                todos: vec![],
                imap_configs: json!({}),
                latest_seq: 11,
            },
        )
        .unwrap();
        assert!(db.search_fts(server, user, "Secret", 10).unwrap().is_empty());
        let all = ConversationQuery { folder: Some("all".into()), limit: 10, ..Default::default() };
        assert_eq!(db.query_conversations(server, user, &all).unwrap().rows.len(), 1);
        let stored: i64 = db.conn.lock().unwrap()
            .query_row("SELECT COUNT(*) FROM conversations", [], |r| r.get(0)).unwrap();
        assert_eq!(stored, 2);
        assert_eq!(db.get_sync_cursor(server, user).unwrap().latest_seq, 0);

        // Re-enqueueing same draft op_id must coalesce cleanly (no NOT NULL constraint error!).
        db.enqueue_op(
            server,
            user,
            OutboxOpInput {
                op_id: "op_draft_1".to_string(),
                op_name: "upsert_draft".to_string(),
                method: "POST".to_string(),
                params: json!({ "subject": "v1" }),
                via: "human_ui".to_string(),
            },
        )
        .unwrap();
        db.enqueue_op(
            server,
            user,
            OutboxOpInput {
                op_id: "op_draft_1".to_string(),
                op_name: "upsert_draft".to_string(),
                method: "POST".to_string(),
                params: json!({ "subject": "v2" }),
                via: "human_ui".to_string(),
            },
        )
        .unwrap();
        let outbox = db.list_outbox(server, user).unwrap();
        assert_eq!(outbox.len(), 1);
        assert_eq!(outbox[0].params["subject"], "v2");

        // Strict FIFO: if head op is waiting on backoff, a later op must NOT jump ahead.
        db.enqueue_op(
            server,
            user,
            OutboxOpInput {
                op_id: "op_undo_2".to_string(),
                op_name: "undo_triage".to_string(),
                method: "POST".to_string(),
                params: json!({ "thread_id": "t-keep" }),
                via: "human_ui".to_string(),
            },
        )
        .unwrap();
        settle_current(&db, server, user, "op_draft_1", OutboxReplayResult::Transient("HTTP 503".into()));
        assert!(db.list_due_outbox(server, user, false).unwrap().is_empty());
        assert_eq!(db.list_due_outbox(server, user, true).unwrap().len(), 2);

        // Conflict retry + discard helpers work cleanly.
        settle_current(&db, server, user, "op_draft_1", OutboxReplayResult::Rejected("HTTP 409".into()));
        assert_eq!(db.count_outbox(server, user), (1, 1));
        assert_eq!(db.retry_conflict_ops(server, user).unwrap(), 1);
        assert_eq!(db.count_outbox(server, user), (2, 0));
        settle_current(&db, server, user, "op_draft_1", OutboxReplayResult::Rejected("HTTP 409".into()));
        assert_eq!(db.discard_conflict_ops(server, user).unwrap(), 1);
        assert_eq!(db.count_outbox(server, user), (1, 0));

        let _ = fs::remove_dir_all(&tmp);
    }

    fn settle_current(
        db: &OfflineDb,
        server: &str,
        user: &str,
        op_id: &str,
        result: OutboxReplayResult,
    ) -> OutboxTransition {
        let row = db
            .list_outbox(server, user)
            .unwrap()
            .into_iter()
            .find(|op| op.op_id == op_id)
            .unwrap();
        db.settle_outbox_op(server, user, &row, result).unwrap()
    }

    #[test]
    fn stale_replay_results_never_touch_a_newer_draft_edit() {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-outbox-cas-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();
        let (server, user) = ("http://mailclient.localhost:18000", "alice@acme.example");
        let draft = |subject: &str| OutboxOpInput {
            op_id: "op_draft".to_string(),
            op_name: "upsert_draft".to_string(),
            method: "POST".to_string(),
            params: json!({ "draft": "D-1", "subject": subject }),
            via: "human_ui".to_string(),
        };
        let row = |db: &OfflineDb| db.list_outbox(server, user).unwrap().pop().unwrap();

        let stale_results = [
            OutboxReplayResult::Acked,
            OutboxReplayResult::Transient("HTTP 503".into()),
            OutboxReplayResult::Rejected("Draft is sealed".into()),
        ];
        for stale in stale_results {
            db.clear_scope(server, user, false).unwrap();
            db.enqueue_op(server, user, draft("A")).unwrap();
            let sent_a = db.list_due_outbox(server, user, false).unwrap().remove(0);
            db.enqueue_op(server, user, draft("B")).unwrap();

            assert!(!db.is_outbox_op_current(server, user, &sent_a).unwrap());
            assert_eq!(
                db.settle_outbox_op(server, user, &sent_a, stale.clone()).unwrap(),
                OutboxTransition::Superseded,
                "{stale:?}"
            );
            let b = row(&db);
            assert_eq!(
                (b.params["subject"].as_str(), b.status.as_str(), b.attempts, b.next_retry_at, b.last_error.as_str()),
                (Some("B"), "pending", 0, 0, ""),
                "{stale:?}"
            );
            assert_eq!(db.list_due_outbox(server, user, false).unwrap().len(), 1, "{stale:?}");
        }

        let other_scope = row(&db);
        assert_eq!(
            db.settle_outbox_op(server, "bob@acme.example", &other_scope, OutboxReplayResult::Acked)
                .unwrap(),
            OutboxTransition::Superseded
        );
        let mut renamed = other_scope.clone();
        renamed.op_name = "add_comment".to_string();
        assert_eq!(
            db.settle_outbox_op(server, user, &renamed, OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Superseded
        );

        db.enqueue_op(server, user, draft("B")).unwrap();
        let sent_b = row(&db);
        assert!(db.is_outbox_op_current(server, user, &sent_b).unwrap());
        assert_eq!(
            db.settle_outbox_op(server, user, &sent_b, OutboxReplayResult::Transient("HTTP 503".into()))
                .unwrap(),
            OutboxTransition::Applied
        );
        let retried = row(&db);
        assert_eq!((retried.status.as_str(), retried.attempts, retried.last_error.as_str()), ("pending", 1, "HTTP 503"));
        assert!(retried.next_retry_at >= now_epoch_secs() + 5);
        assert!(db.list_due_outbox(server, user, false).unwrap().is_empty());

        assert_eq!(
            db.settle_outbox_op(server, user, &retried, OutboxReplayResult::Rejected("Draft is sealed".into()))
                .unwrap(),
            OutboxTransition::Applied
        );
        assert_eq!(db.count_outbox(server, user), (0, 1));
        assert_eq!(row(&db).last_error, "Draft is sealed");
        assert_eq!(
            db.settle_outbox_op(server, user, &retried, OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Superseded
        );

        db.retry_conflict_ops(server, user).unwrap();
        let replayed = row(&db);
        assert_eq!(
            db.settle_outbox_op(server, user, &replayed, OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Applied
        );
        assert_eq!(db.count_outbox(server, user), (0, 0));
        assert_eq!(
            db.settle_outbox_op(server, user, &replayed, OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Superseded
        );
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn merge_saved_draft_keeps_a_newer_synced_revision_and_other_detail_fields() {
        let tmp = std::env::temp_dir().join(format!(
            "frappe-mail-offline-draft-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();
        let server = "http://mailclient.localhost:18000";
        let user = "alice@acme.example";
        let draft = |revision: i64, body: &str| {
            json!({ "name": "DR-1", "draft_revision": revision, "body_html": body })
        };

        assert_eq!(db.merge_saved_draft(server, user, "t-1", &draft(2, "v2")).unwrap(), None);
        assert_eq!(db.get_detail(server, user, "t-1").unwrap(), None);

        db.save_detail(
            server,
            user,
            "t-1",
            &json!({
                "thread": { "thread_id": "t-1", "subject": "Synced" },
                "messages": [{ "body_html": "<p>Synced message</p>" }],
                "drafts": [draft(3, "v3"), { "name": "DR-OTHER", "draft_revision": 1 }]
            }),
            "",
        )
        .unwrap();

        let kept = db.merge_saved_draft(server, user, "t-1", &draft(2, "v2")).unwrap().unwrap();
        assert_eq!(kept["drafts"][0], draft(3, "v3"));
        let stored = db.get_detail(server, user, "t-1").unwrap().unwrap();
        assert_eq!(stored, kept);

        let merged = db.merge_saved_draft(server, user, "t-1", &draft(4, "v4")).unwrap().unwrap();
        assert_eq!(
            merged["drafts"],
            json!([draft(4, "v4"), { "name": "DR-OTHER", "draft_revision": 1 }])
        );
        assert_eq!(merged["thread"]["subject"], "Synced");
        assert_eq!(merged["messages"][0]["body_html"], "<p>Synced message</p>");
        assert_eq!(db.get_detail(server, user, "t-1").unwrap().unwrap(), merged);
        assert_eq!(db.search_fts(server, user, "Synced", 10).unwrap(), vec!["t-1".to_string()]);
        let _ = fs::remove_dir_all(&tmp);
    }

    /// Removes the test directory even when an assertion panics.
    struct Scratch(std::path::PathBuf);

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    impl std::ops::Deref for Scratch {
        type Target = std::path::PathBuf;
        fn deref(&self) -> &Self::Target {
            &self.0
        }
    }

    impl AsRef<Path> for Scratch {
        fn as_ref(&self) -> &Path {
            &self.0
        }
    }

    fn draft_db(tag: &str) -> (Scratch, OfflineDb) {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-offline-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();
        (Scratch(tmp), db)
    }

    fn claim(db: &OfflineDb, tid: &str) -> Vec<(String, i64)> {
        db.queue_detail_refresh(S, U, tid).unwrap();
        db.next_detail_batch(S, U, 2000, &[]).unwrap().into_iter().filter(|(id, _)| id == tid).collect()
    }

    fn thread_detail(thread_rev: i64, drafts: Value) -> Value {
        json!({ "thread": { "thread_id": "t-1", "thread_rev": thread_rev }, "messages": [], "drafts": drafts })
    }

    fn rev_draft(revision: i64, base_thread_rev: i64, state: &str) -> Value {
        json!({ "name": "DR-1", "draft_revision": revision, "base_thread_rev": base_thread_rev, "draft_state": state })
    }

    #[test]
    fn merge_saved_draft_keeps_a_seal_at_the_same_revision_and_a_removal_after_the_thread_moved() {
        let (tmp, db) = draft_db("merge-guard");
        let (s, u) = ("http://mailclient.localhost:18000", "alice@acme.example");

        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(2, 5, "queued_undo")])), "").unwrap();
        let kept = db.merge_saved_draft(s, u, "t-1", &rev_draft(2, 5, "editing")).unwrap().unwrap();
        assert_eq!(kept["drafts"], json!([rev_draft(2, 5, "queued_undo")]));

        db.save_detail(s, u, "t-1", &thread_detail(6, json!([])), "").unwrap();
        let kept = db.merge_saved_draft(s, u, "t-1", &rev_draft(2, 5, "editing")).unwrap().unwrap();
        assert_eq!(kept["drafts"], json!([]));
        assert_eq!(db.get_detail(s, u, "t-1").unwrap().unwrap()["drafts"], json!([]));

        let created = json!({ "name": "DR-2", "draft_revision": 1, "base_thread_rev": 6, "draft_state": "editing" });
        let merged = db.merge_saved_draft(s, u, "t-1", &created).unwrap().unwrap();
        assert_eq!(merged["drafts"], json!([created]));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn save_detail_never_lets_an_older_snapshot_undo_newer_drafts() {
        let (tmp, db) = draft_db("save-guard");
        let (s, u) = ("http://mailclient.localhost:18000", "alice@acme.example");

        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(1, 5, "editing")])), "").unwrap();
        db.merge_saved_draft(s, u, "t-1", &rev_draft(3, 5, "editing")).unwrap();
        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(1, 5, "editing")])), "").unwrap();
        assert_eq!(db.get_detail(s, u, "t-1").unwrap().unwrap()["drafts"], json!([rev_draft(3, 5, "editing")]));

        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(3, 5, "queued_undo")])), "").unwrap();
        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(3, 5, "editing")])), "").unwrap();
        assert_eq!(db.get_detail(s, u, "t-1").unwrap().unwrap()["drafts"], json!([rev_draft(3, 5, "editing")]));

        db.save_detail(s, u, "t-1", &thread_detail(6, json!([])), "").unwrap();
        db.save_detail(s, u, "t-1", &thread_detail(5, json!([rev_draft(3, 5, "queued_undo")])), "").unwrap();
        let mut newest = thread_detail(6, json!([]));
        newest["context_complete"] = json!(true);
        assert_eq!(db.get_detail(s, u, "t-1").unwrap().unwrap(), newest);
        let _ = fs::remove_dir_all(&tmp);
    }

    fn draft_op(op_id: &str, op_name: &str, subject: &str) -> OutboxOpInput {
        OutboxOpInput {
            op_id: op_id.to_string(),
            op_name: op_name.to_string(),
            method: "POST".to_string(),
            params: json!({ "draft": "D-1", "subject": subject }),
            via: "human_ui".to_string(),
        }
    }

    #[test]
    fn a_result_for_a_b_a_or_a_recreated_row_is_superseded() {
        let (tmp, db) = draft_db("outbox-aba");
        let (s, u) = ("http://mailclient.localhost:18000", "alice@acme.example");
        let head = |db: &OfflineDb| db.list_outbox(s, u).unwrap().remove(0);
        for stale in [
            OutboxReplayResult::Acked,
            OutboxReplayResult::Transient("HTTP 503".into()),
            OutboxReplayResult::Rejected("Draft is sealed".into()),
        ] {
            db.clear_scope(s, u, false).unwrap();
            db.enqueue_op(s, u, draft_op("op", "upsert_draft", "A")).unwrap();
            let sent = head(&db);
            db.enqueue_op(s, u, draft_op("op", "upsert_draft", "B")).unwrap();
            db.enqueue_op(s, u, draft_op("op", "upsert_draft", "A")).unwrap();
            assert!(!db.is_outbox_op_current(s, u, &sent).unwrap(), "{stale:?}");
            assert_eq!(db.settle_outbox_op(s, u, &sent, stale.clone()).unwrap(), OutboxTransition::Superseded, "{stale:?}");

            db.remove_outbox_op("op").unwrap();
            db.enqueue_op(s, u, draft_op("op", "upsert_draft", "A")).unwrap();
            assert_eq!(db.settle_outbox_op(s, u, &sent, stale.clone()).unwrap(), OutboxTransition::Superseded, "{stale:?}");
            let row = head(&db);
            assert_eq!(
                (row.status.as_str(), row.attempts, row.next_retry_at, row.last_error.as_str()),
                ("pending", 0, 0, ""),
                "{stale:?}"
            );
        }

        db.settle_outbox_op(s, u, &head(&db), OutboxReplayResult::Rejected("sealed".into())).unwrap();
        let quarantined = head(&db);
        db.retry_conflict_ops(s, u).unwrap();
        assert_eq!(
            db.settle_outbox_op(s, u, &quarantined, OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Superseded
        );
        assert_eq!(db.count_outbox(s, u), (1, 0));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn only_the_earliest_pending_row_of_the_scope_is_current() {
        let (tmp, db) = draft_db("outbox-head");
        let s = "http://mailclient.localhost:18000";
        let (alice, bob) = ("alice@acme.example", "bob@acme.example");
        db.enqueue_op(s, alice, draft_op("old", "upsert_draft", "A")).unwrap();
        db.enqueue_op(s, alice, draft_op("first", "upsert_draft", "B")).unwrap();
        db.enqueue_op(s, alice, draft_op("later", "upsert_draft", "C")).unwrap();
        db.enqueue_op(s, bob, draft_op("bob", "upsert_draft", "D")).unwrap();
        let rows = db.list_outbox(s, alice).unwrap();
        db.settle_outbox_op(s, alice, &rows[0], OutboxReplayResult::Rejected("sealed".into())).unwrap();
        assert!(db.is_outbox_op_current(s, bob, &db.list_outbox(s, bob).unwrap()[0]).unwrap());
        assert!(db.is_outbox_op_current(s, alice, &rows[1]).unwrap());
        assert!(!db.is_outbox_op_current(s, alice, &rows[2]).unwrap());

        db.settle_outbox_op(s, alice, &rows[1], OutboxReplayResult::Acked).unwrap();
        assert!(db.is_outbox_op_current(s, alice, &rows[2]).unwrap());
        db.retry_conflict_ops(s, alice).unwrap();
        assert!(!db.is_outbox_op_current(s, alice, &rows[2]).unwrap());

        let old = db.list_outbox(s, alice).unwrap().remove(0);
        db.settle_outbox_op(s, alice, &old, OutboxReplayResult::Transient("HTTP 503".into())).unwrap();
        assert!(db.list_due_outbox(s, alice, false).unwrap().is_empty());
        assert!(!db.is_outbox_op_current(s, alice, &rows[2]).unwrap());
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn an_op_id_collision_never_rewrites_another_scope_or_operation() {
        let (tmp, db) = draft_db("outbox-collision");
        let s = "http://mailclient.localhost:18000";
        let (alice, bob) = ("alice@acme.example", "bob@acme.example");
        db.enqueue_op(s, alice, draft_op("op", "upsert_draft", "A")).unwrap();
        let before = db.list_outbox(s, alice).unwrap().remove(0);
        assert!(db.enqueue_op(s, bob, draft_op("op", "upsert_draft", "B")).is_err());
        assert!(db.enqueue_op(s, alice, draft_op("op", "add_comment", "C")).is_err());
        let after = db.list_outbox(s, alice).unwrap().remove(0);
        assert_eq!((after.params["subject"].as_str(), after.ticket), (Some("A"), before.ticket));
        assert!(db.list_outbox(s, bob).unwrap().is_empty());
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn ticket_migration_keeps_rows_and_schema_version_and_is_idempotent() {
        let (tmp, db) = draft_db("outbox-ticket-migration");
        let (s, u) = ("http://mailclient.localhost:18000", "alice@acme.example");
        db.enqueue_op(s, u, draft_op("op-1", "upsert_draft", "A")).unwrap();
        db.enqueue_op(s, u, draft_op("op-2", "triage", "B")).unwrap();
        drop(db);
        {
            let conn = Connection::open(tmp.join("mailbox.sqlite3")).unwrap();
            conn.execute_batch("ALTER TABLE outbox_ops DROP COLUMN ticket").unwrap();
        }

        let db = OfflineDb::open(&tmp).unwrap();
        let migrated = db.list_outbox(s, u).unwrap();
        let tickets: Vec<&str> = migrated.iter().map(|op| op.ticket.as_str()).collect();
        assert_eq!(migrated.iter().map(|op| op.params["subject"].as_str().unwrap()).collect::<Vec<_>>(), ["A", "B"]);
        assert!(tickets.iter().all(|t| t.len() == 32) && tickets[0] != tickets[1], "{tickets:?}");
        assert_eq!(
            db.settle_outbox_op(s, u, &migrated[0], OutboxReplayResult::Acked).unwrap(),
            OutboxTransition::Applied
        );
        drop(db);

        let db = OfflineDb::open(&tmp).unwrap();
        assert_eq!(db.list_outbox(s, u).unwrap()[0].ticket, tickets[1]);
        let version: i32 = db.conn.lock().unwrap().query_row("PRAGMA user_version", [], |r| r.get(0)).unwrap();
        assert_eq!(version, SCHEMA_VERSION);
        let _ = fs::remove_dir_all(&tmp);
    }

    const S: &str = "http://mailclient.localhost:18000";
    const U: &str = "alice@acme.example";

    fn sync_row(i: usize, account: &str, rev: i64) -> Value {
        json!({
            "thread_id": format!("T{i:04}"),
            "email_account": account,
            "folder_state": "inbox",
            "last_message_at": format!("2026-11-{:02} {:02}:{:02}:00", i / 1440 + 1, i / 60 % 24, i % 60),
            "seen": false,
            "thread_rev": rev,
            "subject": format!("Subject {i}"),
            "snippet": "synthetic",
            "participants": ["a@b.example"]
        })
    }

    fn sync_detail(i: usize, rev: i64, drafts: Value) -> Value {
        json!({
            "thread": sync_row(i, "Support", rev),
            "messages": [{ "body_html": format!("<p>body-{i}-{rev}</p>") }],
            "drafts": drafts
        })
    }

    fn table_count(db: &OfflineDb, sql: &str) -> i64 {
        db.conn.lock().unwrap().query_row(sql, [], |r| r.get(0)).unwrap()
    }

    fn confirm(db: &OfflineDb, names: &[&str]) {
        let names: Vec<Value> = names.iter().map(|n| json!({ "name": n })).collect();
        db.save_confirmed_meta(S, U, &names, None, None, None).unwrap();
    }

    fn accounts(names: &[&str]) -> OfflineSnapshotInput {
        OfflineSnapshotInput {
            boot: None,
            accounts: names.iter().map(|n| json!({ "name": n })).collect(),
            conversations: vec![],
            proposals: vec![],
            todos: vec![],
            imap_configs: json!({}),
            latest_seq: 999,
        }
    }

    #[test]
    fn migrates_v2_cache_to_v4_keeping_rows_details_cursor_and_outbox() {
        let (tmp, _) = draft_db("v2-mig");
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        {
            let conn = Connection::open(tmp.join("mailbox.sqlite3")).unwrap();
            conn.execute_batch(
                "CREATE TABLE mailbox_snapshot (scope_key TEXT PRIMARY KEY, server_url TEXT NOT NULL, user TEXT NOT NULL,
                   boot_json TEXT, accounts_json TEXT NOT NULL, proposals_json TEXT NOT NULL, todos_json TEXT NOT NULL,
                   imap_configs_json TEXT NOT NULL, latest_seq INTEGER NOT NULL DEFAULT 0,
                   seen_op_ids_json TEXT NOT NULL DEFAULT '[]', updated_at INTEGER NOT NULL);
                 CREATE TABLE conversations (scope_key TEXT NOT NULL, thread_id TEXT NOT NULL, email_account TEXT NOT NULL,
                   folder_state TEXT NOT NULL, last_message_at TEXT NOT NULL, seen INTEGER NOT NULL,
                   starred INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0, fts_sig TEXT NOT NULL DEFAULT '',
                   row_json TEXT NOT NULL, PRIMARY KEY (scope_key, thread_id));
                 CREATE TABLE conversation_details (scope_key TEXT NOT NULL, thread_id TEXT NOT NULL, detail_json TEXT NOT NULL,
                   body_text TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL, PRIMARY KEY (scope_key, thread_id));
                 CREATE VIRTUAL TABLE conversations_fts USING fts5(scope_key UNINDEXED, thread_id UNINDEXED, subject, snippet, participants, body_text);
                 CREATE TABLE outbox_ops (id INTEGER PRIMARY KEY AUTOINCREMENT, scope_key TEXT NOT NULL, op_id TEXT NOT NULL UNIQUE,
                   op_name TEXT NOT NULL, method TEXT NOT NULL, params_json TEXT NOT NULL, via TEXT NOT NULL,
                   status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                   next_retry_at INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '');
                 PRAGMA user_version = 2;",
            )
            .unwrap();
            let scope = make_scope_key(S, U);
            conn.execute(
                "INSERT INTO mailbox_snapshot VALUES (?1, ?2, ?3, NULL, '[{\"name\":\"Support\"}]', '[]', '[]', '{}', 77, '[\"op-77\"]', 1)",
                params![scope, S, U],
            )
            .unwrap();
            for (tid, at) in [("T0001", "2026-11-01 00:01:00"), ("T-old", "2026-01-01 00:00:00")] {
                let row = json!({ "thread_id": tid, "email_account": "Support", "folder_state": "inbox", "last_message_at": at });
                conn.execute(
                    "INSERT INTO conversations (scope_key, thread_id, email_account, folder_state, last_message_at, seen, row_json)
                     VALUES (?1, ?2, 'Support', 'inbox', ?3, 0, ?4)",
                    params![scope, tid, at, row.to_string()],
                )
                .unwrap();
                conn.execute(
                    "INSERT INTO conversation_details VALUES (?1, ?2, ?3, 'legacy body', 1)",
                    params![scope, tid, json!({ "thread": row, "messages": [] }).to_string()],
                )
                .unwrap();
            }
            conn.execute(
                "INSERT INTO outbox_ops (scope_key, op_id, op_name, method, params_json, via, created_at)
                 VALUES (?1, 'op-draft', 'upsert_draft', 'POST', '{\"thread_id\":\"T-old\"}', 'human_ui', 1)",
                params![scope],
            )
            .unwrap();
        }

        let db = OfflineDb::open(&tmp).unwrap();
        assert_eq!(table_count(&db, "PRAGMA user_version"), 4);
        let cursor = db.get_sync_cursor(S, U).unwrap();
        assert_eq!((cursor.latest_seq, cursor.seen_op_ids), (77, vec!["op-77".to_string()]));
        assert!(db.cursor_initialized(S, U).unwrap());
        assert_eq!(db.walk_state(S, U).unwrap(), WalkState::default());
        assert_eq!(db.get_detail(S, U, "T-old").unwrap().unwrap()["thread"]["thread_id"], "T-old");
        let all = ConversationQuery { folder: Some("all".into()), limit: 10, ..Default::default() };
        assert_eq!(db.query_conversations(S, U, &all).unwrap().rows.len(), 2);

        let walk = db.begin_walk(S, U).unwrap();
        assert_eq!((walk.generation, walk.after_id.as_deref()), (1, Some("")));
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 1)], None, 500).unwrap();
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 77);
        assert!(db.get_detail(S, U, "T-old").unwrap().is_none());
        assert!(db.get_detail(S, U, "T0001").unwrap().is_some());
        assert_eq!(db.count_outbox(S, U), (1, 0));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn walk_of_1200_threads_resumes_after_failure_and_prunes_only_when_complete() {
        let (tmp, db) = draft_db("walk-1200");
        confirm(&db, &["Support"]);
        let cached: Vec<Value> = (0..1300).map(|i| sync_row(i, "Support", 1)).collect();
        db.merge_legacy_rows(S, U, &cached, 800).unwrap();
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 800);
        db.save_detail(S, U, "T0007", &sync_detail(7, 5, json!([rev_draft(3, 5, "editing")])), "").unwrap();
        db.enqueue_op(S, U, OutboxOpInput {
            op_id: "op-draft".into(),
            op_name: "upsert_draft".into(),
            method: "POST".into(),
            params: json!({ "thread_id": "T1250" }),
            via: "human_ui".into(),
        })
        .unwrap();

        let server: Vec<Value> = (0..1200).map(|i| sync_row(i, "Support", if i == 7 { 4 } else { 2 })).collect();
        let page = |after: &str| -> (Vec<Value>, Option<String>) {
            let rows: Vec<Value> = server
                .iter()
                .filter(|r| r["thread_id"].as_str().unwrap() > after)
                .take(500)
                .cloned()
                .collect();
            let next = (rows.len() == 500).then(|| rows[499]["thread_id"].as_str().unwrap().to_string());
            (rows, next)
        };

        let state = db.begin_walk(S, U).unwrap();
        let (rows, next) = page("");
        let state = db.apply_walk_page(S, U, state.after_id.as_deref().unwrap(), &rows, next.as_deref(), 900).unwrap();
        assert_eq!(state.after_id.as_deref(), Some("T0499"));
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 800);
        assert!(db.apply_walk_page(S, U, "", &rows, next.as_deref(), 901).is_err());
        db.apply_detail_batch(S, U, &claim(&db, "T9999"), &[json!({ "thread": sync_row(9999, "Support", 1), "messages": [] })], &[])
            .unwrap();
        drop(db);

        // The walk failed after one page: nothing was pruned and the reopened cache resumes the same generation.
        let db = OfflineDb::open(&tmp).unwrap();
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 1301);
        let resumed = db.begin_walk(S, U).unwrap();
        assert_eq!((resumed.generation, resumed.after_id.as_deref()), (1, Some("T0499")));
        let mut state = resumed;
        while let Some(after) = state.after_id.clone() {
            let (rows, next) = page(&after);
            state = db.apply_walk_page(S, U, &after, &rows, next.as_deref(), 950).unwrap();
        }
        assert_eq!((state.completed_generation, state.generation), (1, 1));
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 1201);
        assert!(db.get_detail(S, U, "T9999").unwrap().is_some());
        assert_eq!(db.count_outbox(S, U), (1, 0));
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 800);
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 1200);
        assert!(db.cursor_initialized(S, U).unwrap());

        // Older detail answers never undo a newer cached revision or draft.
        db.apply_detail_batch(S, U, &claim(&db, "T0007"), &[sync_detail(7, 4, json!([rev_draft(1, 4, "editing")]))], &[]).unwrap();
        let kept = db.get_detail(S, U, "T0007").unwrap().unwrap();
        assert_eq!(kept["drafts"], json!([rev_draft(3, 5, "editing")]));

        let mut seen = Vec::new();
        let mut q = ConversationQuery { folder: Some("all".into()), limit: 500, ..Default::default() };
        loop {
            let page = db.query_conversations(S, U, &q).unwrap();
            seen.extend(page.rows.iter().map(|r| r["thread_id"].as_str().unwrap().to_string()));
            match page.next_before {
                Some(cursor) => q.before = Some(cursor),
                None => break,
            }
        }
        assert_eq!(seen.len(), 1201);
        assert_eq!(seen[1], "T1199");
        assert_eq!(seen.last().unwrap(), "T0000");
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn detail_queue_keeps_requeued_claims_and_deletes_only_missing_threads() {
        let (tmp, db) = draft_db("detail-queue");
        confirm(&db, &["Support"]);
        db.begin_walk(S, U).unwrap();
        let rows: Vec<Value> = (0..30).map(|i| sync_row(i, "Support", 1)).collect();
        db.apply_walk_page(S, U, "", &rows, None, 40).unwrap();

        let claimed = db.next_detail_batch(S, U, 20, &[]).unwrap();
        assert_eq!(claimed.len(), 20);
        assert_eq!(claimed[0].0, "T0029");
        let changed = vec![claimed[0].0.clone(), "T0003".to_string()];
        db.apply_delta_page(S, U, &changed, 41, &["op-41".to_string()], None, None).unwrap();

        let details: Vec<Value> = claimed[2..].iter().map(|(tid, _)| json!({ "thread": { "thread_id": tid, "thread_rev": 1 }, "messages": [] })).collect();
        db.apply_detail_batch(S, U, &claimed, &details, &[claimed[1].0.clone()]).unwrap();

        assert!(db.get_detail(S, U, &claimed[1].0).unwrap().is_none());
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 29);
        let next = db.next_detail_batch(S, U, 20, &[]).unwrap();
        let ids: Vec<&str> = next.iter().map(|(id, _)| id.as_str()).collect();
        assert_eq!(&ids[..2], &["T0029", "T0003"]);
        assert_eq!(next.len(), 11);
        let cursor = db.get_sync_cursor(S, U).unwrap();
        assert_eq!((cursor.latest_seq, cursor.seen_op_ids), (41, vec!["op-41".to_string()]));
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn revoked_account_is_hidden_at_once_and_removed_when_the_next_walk_completes() {
        let (tmp, db) = draft_db("revoke");
        confirm(&db, &["Support", "Executive"]);
        db.begin_walk(S, U).unwrap();
        let rows = vec![sync_row(1, "Support", 1), sync_row(2, "Executive", 1)];
        db.apply_walk_page(S, U, "", &rows, None, 10).unwrap();
        let secret = json!({ "thread": sync_row(2, "Executive", 1), "messages": [{ "body_html": "board secret" }] });
        db.apply_detail_batch(S, U, &claim(&db, "T0002"), &[secret], &[]).unwrap();
        db.save_detail(S, U, "T0001", &json!({ "thread": sync_row(1, "Support", 1), "messages": [] }), "").unwrap();
        assert_eq!(db.search_fts(S, U, "secret", 10).unwrap(), vec!["T0002".to_string()]);

        confirm(&db, &["Support"]);
        let all = ConversationQuery { folder: Some("all".into()), limit: 10, ..Default::default() };
        let hidden = |db: &OfflineDb, visible: usize| {
            assert!(db.search_fts(S, U, "secret", 10).unwrap().is_empty());
            let searched = ConversationQuery { query: Some("secret".into()), ..all.clone() };
            assert!(db.query_conversations(S, U, &searched).unwrap().rows.is_empty());
            assert_eq!(db.query_conversations(S, U, &all).unwrap().rows.len(), visible);
            assert!(db.get_detail(S, U, "T0002").unwrap().is_none());
            assert!(db.merge_saved_draft(S, U, "T0002", &rev_draft(1, 1, "editing")).unwrap().is_none());
            let boot = db.load_snapshot(S, Some(U)).unwrap().unwrap();
            assert_eq!((boot.conversations.len(), boot.details.contains_key("T0002")), (visible, false));
            assert_eq!(boot.details.len(), visible);
        };
        hidden(&db, 1);

        // The walk that would prune is interrupted: the reopened cache still returns nothing revoked.
        db.begin_walk(S, U).unwrap();
        drop(db);
        let db = OfflineDb::open(&tmp).unwrap();
        hidden(&db, 1);
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversation_details"), 2);

        // A confirmed empty list is not "unknown": every account is gone.
        confirm(&db, &[]);
        hidden(&db, 0);
        assert!(db.get_detail(S, U, "T0001").unwrap().is_none());
        confirm(&db, &["Support"]);

        let walk = db.walk_state(S, U).unwrap();
        db.apply_walk_page(S, U, walk.after_id.as_deref().unwrap(), &rows[..1], Some("T0001"), 11).unwrap();
        db.apply_walk_page(S, U, "T0001", &[], None, 11).unwrap();
        assert!(db.get_detail(S, U, "T0002").unwrap().is_none());
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations_fts WHERE thread_id = 'T0002'"), 0);
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn unknown_account_list_shows_cached_rows() {
        let (_tmp, db) = draft_db("unknown-accounts");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 1)], None, 10).unwrap();
        db.apply_detail_batch(S, U, &claim(&db, "T0001"), &[sync_detail(1, 1, json!([]))], &[]).unwrap();
        assert_eq!(db.get_detail(S, U, "T0001").unwrap().unwrap()["thread"]["thread_id"], "T0001");
        assert_eq!(db.search_fts(S, U, "body-1-1", 10).unwrap(), vec!["T0001".to_string()]);
    }

    #[test]
    fn walk_seeds_an_initialized_cursor_at_watermark_zero() {
        let (_tmp, db) = draft_db("zero-cursor");
        assert!(!db.cursor_initialized(S, U).unwrap());
        confirm(&db, &["Support"]);
        assert!(!db.cursor_initialized(S, U).unwrap());
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[], None, 0).unwrap();
        assert!(db.cursor_initialized(S, U).unwrap());
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 0);
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[], None, 50).unwrap();
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 0);
        db.apply_delta_page(S, U, &[], 3, &[], None, None).unwrap();
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 3);
    }

    #[test]
    fn stale_claims_never_apply_missing_or_detail_answers() {
        let (_tmp, db) = draft_db("stale-claims");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(0, "Support", 1)], None, 10).unwrap();

        let old = claim(&db, "T0000");
        db.queue_detail_refresh(S, U, "T0000").unwrap();
        db.apply_detail_batch(S, U, &old, &[], &["T0000".to_string()]).unwrap();
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 1);
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 1);

        // The queue empties and the thread is queued again: the old ticket is never reissued.
        let current = db.next_detail_batch(S, U, 1, &[]).unwrap();
        db.apply_detail_batch(S, U, &current, &[sync_detail(0, 1, json!([]))], &[]).unwrap();
        db.queue_detail_refresh(S, U, "T0000").unwrap();
        db.apply_detail_batch(S, U, &current, &[], &["T0000".to_string()]).unwrap();
        assert!(db.get_detail(S, U, "T0000").unwrap().is_some());
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 1);
    }

    #[test]
    fn walk_reconcile_keeps_a_delta_touched_thread_behind_the_walk_position() {
        let (_tmp, db) = draft_db("walk-delta");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 1)], Some("T0001"), 1000).unwrap();
        confirm(&db, &["Support"]);
        let mut snapshot = accounts(&["Support"]);
        snapshot.conversations = vec![sync_row(0, "Support", 1)];
        db.save_snapshot(S, U, snapshot).unwrap();
        db.apply_delta_page(S, U, &["T0000".to_string()], 1001, &["op-1001".to_string()], None, None).unwrap();
        db.apply_walk_page(S, U, "T0001", &[], None, 1001).unwrap();

        let queued = db.next_detail_batch(S, U, 20, &[]).unwrap();
        assert_eq!(queued.iter().map(|(id, _)| id.as_str()).collect::<Vec<_>>(), vec!["T0000", "T0001"]);
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 2);
        assert_eq!(db.get_sync_cursor(S, U).unwrap().latest_seq, 1001);

        // The fetch settles it: a missing answer deletes the thread.
        let t0 = queued.into_iter().filter(|(id, _)| id == "T0000").collect::<Vec<_>>();
        db.apply_detail_batch(S, U, &t0, &[], &["T0000".to_string()]).unwrap();
        assert_eq!(table_count(&db, "SELECT COUNT(*) FROM conversations"), 1);
    }

    #[test]
    fn detail_below_the_known_row_revision_is_rejected_with_its_fts_body() {
        let (_tmp, db) = draft_db("row-rev");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(0, "Support", 2)], None, 10).unwrap();
        let mut old = sync_detail(0, 1, json!([]));
        old["messages"][0]["body_html"] = json!("historical body");
        db.save_detail(S, U, "T0000", &old, "").unwrap();
        assert!(db.get_detail(S, U, "T0000").unwrap().is_none());
        assert!(db.search_fts(S, U, "historical", 5).unwrap().is_empty());
        assert_eq!(db.search_fts(S, U, "Subject", 5).unwrap(), vec!["T0000".to_string()]);
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 1);

        db.save_detail(S, U, "T0000", &sync_detail(0, 2, json!([])), "").unwrap();
        assert_eq!(db.get_detail(S, U, "T0000").unwrap().unwrap()["thread"]["thread_rev"], 2);
    }

    #[test]
    fn confirmed_draft_save_discards_an_equal_revision_answer_fetched_before_it() {
        let (_tmp, db) = draft_db("draft-claim");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(0, "Support", 1)], None, 10).unwrap();
        let before_save = sync_detail(0, 1, json!([]));
        db.save_detail(S, U, "T0000", &before_save, "").unwrap();
        let inflight = claim(&db, "T0000");
        let saved = json!({ "name": "D-1", "draft_revision": 1, "base_thread_rev": 1, "draft_state": "editing" });
        db.merge_saved_draft(S, U, "T0000", &saved).unwrap().unwrap();

        db.apply_detail_batch(S, U, &inflight, &[before_save], &[]).unwrap();
        assert_eq!(db.get_detail(S, U, "T0000").unwrap().unwrap()["drafts"], json!([saved]));
        let refetch = db.next_detail_batch(S, U, 1, &[]).unwrap();
        assert_eq!(refetch.len(), 1);
        assert_ne!(refetch, inflight);

        // Even a current claim cannot drop the draft at the same thread age; sending moves the thread.
        db.apply_detail_batch(S, U, &refetch, &[sync_detail(0, 1, json!([]))], &[]).unwrap();
        assert_eq!(db.get_detail(S, U, "T0000").unwrap().unwrap()["drafts"], json!([saved]));
        db.apply_detail_batch(S, U, &claim(&db, "T0000"), &[sync_detail(0, 2, json!([]))], &[]).unwrap();
        assert_eq!(db.get_detail(S, U, "T0000").unwrap().unwrap()["drafts"], json!([]));
    }

    fn all_visible(db: &OfflineDb) -> usize {
        let q = ConversationQuery { folder: Some("all".into()), limit: 500, ..Default::default() };
        db.query_conversations(S, U, &q).unwrap().rows.len()
    }

    #[test]
    fn stale_frontend_snapshot_never_restores_revoked_access() {
        let (_tmp, db) = draft_db("grant-authority");
        let mut stale = accounts(&["Support"]);
        stale.conversations = vec![sync_row(1, "Support", 1)];
        db.save_snapshot(S, U, stale.clone()).unwrap();
        db.save_detail(S, U, "T0001", &sync_detail(1, 1, json!([])), "").unwrap();
        assert_eq!(all_visible(&db), 1, "an unconfirmed list shows cached rows");

        confirm(&db, &[]);
        db.save_snapshot(S, U, stale).unwrap();
        assert_eq!(all_visible(&db), 0);
        assert!(db.get_detail(S, U, "T0001").unwrap().is_none());
        assert!(db.search_fts(S, U, "body-1-1", 10).unwrap().is_empty());
        assert_eq!(db.load_snapshot(S, Some(U)).unwrap().unwrap().accounts, Vec::<Value>::new());

        confirm(&db, &["Support"]);
        assert_eq!(all_visible(&db), 1);
    }

    #[test]
    fn confirmed_meta_keeps_lists_that_failed_to_load() {
        let (_tmp, db) = draft_db("meta-partial");
        let names = [json!({ "name": "Support" })];
        let proposal = [json!({ "name": "P-1" })];
        db.save_confirmed_meta(S, U, &names, Some(&proposal), Some(&[]), Some(&json!({ "Support": {} }))).unwrap();
        db.save_confirmed_meta(S, U, &[], None, None, None).unwrap();
        let snap = db.load_snapshot(S, Some(U)).unwrap().unwrap();
        assert_eq!(snap.accounts, Vec::<Value>::new());
        assert_eq!(snap.proposals, vec![json!({ "name": "P-1" })]);
        assert_eq!(snap.imap_configs, json!({ "Support": {} }));
    }

    #[test]
    fn detail_rejected_on_revision_keeps_its_claim_for_a_later_tick() {
        let (_tmp, db) = draft_db("retain-claim");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 2), sync_row(2, "Support", 1)], None, 10).unwrap();
        let claimed = db.next_detail_batch(S, U, 10, &[]).unwrap();
        let retained = db
            .apply_detail_batch(S, U, &claimed, &[sync_detail(1, 1, json!([])), sync_detail(2, 1, json!([]))], &[])
            .unwrap();
        assert_eq!(retained, vec!["T0001".to_string()]);
        assert_eq!(db.next_detail_batch(S, U, 10, &retained).unwrap(), vec![]);
        let again = db.next_detail_batch(S, U, 10, &[]).unwrap();
        assert_eq!(again.iter().map(|(id, _)| id.as_str()).collect::<Vec<_>>(), vec!["T0001"]);
        assert!(db.apply_detail_batch(S, U, &again, &[sync_detail(1, 2, json!([]))], &[]).unwrap().is_empty());
        assert_eq!(db.get_detail(S, U, "T0001").unwrap().unwrap()["thread"]["thread_rev"], 2);
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 0);
    }

    #[test]
    fn background_detail_keeps_linked_context_and_marks_unknown_context() {
        let (_tmp, db) = draft_db("context");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 1), sync_row(2, "Support", 1)], None, 10).unwrap();
        let narrow = |i: usize, rev: i64| {
            let mut d = sync_detail(i, rev, json!([]));
            d["context_lens"] = json!({ "linked_entities": [], "suggested_entities": [] });
            d
        };
        let linked = json!({ "linked_entities": [{ "doctype": "Customer", "name": "Fixture" }], "suggested_entities": [] });
        let mut full = sync_detail(1, 1, json!([]));
        full["context_lens"] = linked.clone();
        db.save_detail(S, U, "T0001", &full, "").unwrap();

        let claimed = db.next_detail_batch(S, U, 10, &[]).unwrap();
        db.apply_detail_batch(S, U, &claimed, &[narrow(1, 2), narrow(2, 1)], &[]).unwrap();
        let kept = db.get_detail(S, U, "T0001").unwrap().unwrap();
        assert_eq!((kept["context_lens"].clone(), kept["context_complete"].clone()), (linked, json!(true)));
        assert_eq!(kept["thread"]["thread_rev"], 2);
        assert_eq!(db.get_detail(S, U, "T0002").unwrap().unwrap()["context_complete"], json!(false));

        db.save_detail(S, U, "T0002", &narrow(2, 1), "").unwrap();
        let confirmed_empty = db.get_detail(S, U, "T0002").unwrap().unwrap();
        assert_eq!((confirmed_empty["context_lens"]["linked_entities"].clone(), confirmed_empty["context_complete"].clone()), (json!([]), json!(true)));
    }

    #[test]
    fn substring_search_matches_participants_like_the_frontend() {
        let (_tmp, db) = draft_db("participant-substring");
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &[sync_row(1, "Support", 1)], None, 10).unwrap();
        let before = PageCursor { last_message_at: "2026-12-01".into(), thread_id: "T9999".into() };
        for needle in ["b.exam", "a@b", "ample"] {
            let q = ConversationQuery { query: Some(needle.into()), before: Some(before.clone()), limit: 50, ..Default::default() };
            assert_eq!(db.query_conversations(S, U, &q).unwrap().rows.len(), 1, "{needle}");
        }
    }

    #[test]
    fn completed_walk_requeues_the_least_recently_refreshed_details() {
        let (_tmp, db) = draft_db("repair");
        let rows: Vec<Value> = (0..250).map(|i| sync_row(i, "Support", 1)).collect();
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &rows, None, 10).unwrap();
        let claimed = db.next_detail_batch(S, U, 500, &[]).unwrap();
        let details: Vec<Value> = (0..250).map(|i| sync_detail(i, 1, json!([]))).collect();
        db.apply_detail_batch(S, U, &claimed, &details, &[]).unwrap();

        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &rows, None, 10).unwrap();
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 0, "fresh details are not refetched");

        db.conn.lock().unwrap().execute("UPDATE conversation_details SET updated_at = 0 WHERE thread_id < 'T0005'", []).unwrap();
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &rows, None, 10).unwrap();
        let queued = db.next_detail_batch(S, U, 500, &[]).unwrap();
        assert_eq!(queued.len(), 5);
        db.conn.lock().unwrap().execute("UPDATE conversation_details SET updated_at = 0", []).unwrap();
        db.begin_walk(S, U).unwrap();
        db.apply_walk_page(S, U, "", &rows, None, 10).unwrap();
        assert_eq!(db.detail_queue_len(S, U).unwrap(), 5 + 200, "still-queued repairs plus one bounded slice");
    }
}
