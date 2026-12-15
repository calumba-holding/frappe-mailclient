use crate::config::ensure_private_dir;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

const SCHEMA_VERSION: i32 = 2;
const MAX_CACHED_DETAILS: i64 = 250;
const MAX_SEEN_OP_IDS: usize = 256;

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
            // Cleanly create or upgrade schema to v2 (adds sync_cursor, outbox status/next_retry_at, fts_hash).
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
                    updated_at INTEGER NOT NULL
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
                    PRIMARY KEY (scope_key, thread_id)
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
                "ALTER TABLE outbox_ops ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'",
                [],
            );
            let _ = conn.execute(
                "ALTER TABLE outbox_ops ADD COLUMN next_retry_at INTEGER NOT NULL DEFAULT 0",
                [],
            );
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
                "SELECT row_json FROM conversations WHERE scope_key = ?1 ORDER BY last_message_at DESC LIMIT 500",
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
                "SELECT thread_id, detail_json FROM conversation_details WHERE scope_key = ?1 ORDER BY updated_at DESC LIMIT 25",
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

    /// Incremental snapshot save: upserts metadata + conversations without wiping older cached rows
    /// and updates FTS5 ONLY for conversations whose searchable text changed.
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
               accounts_json = excluded.accounts_json,
               proposals_json = excluded.proposals_json,
               todos_json = excluded.todos_json,
               imap_configs_json = excluded.imap_configs_json,
               latest_seq = MAX(mailbox_snapshot.latest_seq, excluded.latest_seq),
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
                snapshot.latest_seq,
                now,
            ],
        )
        .map_err(|e| format!("Failed to upsert mailbox snapshot: {e}"))?;

        Self::upsert_conversations_in_tx(&tx, &scope, &snapshot.conversations)?;

        // Reconcile deletions / revoked account permissions: prune cached threads not in the fresh full snapshot.
        let fresh_ids: std::collections::HashSet<&str> = snapshot
            .conversations
            .iter()
            .filter_map(|r| r.get("thread_id").and_then(Value::as_str))
            .collect();
        let existing_ids: Vec<String> = {
            let mut stmt = tx
                .prepare("SELECT thread_id FROM conversations WHERE scope_key = ?1")
                .map_err(|e| format!("Failed to list existing conversation ids: {e}"))?;
            let rows = stmt
                .query_map(params![&scope], |r| r.get::<_, String>(0))
                .map_err(|e| format!("Failed to query existing conversation ids: {e}"))?;
            rows.filter_map(|r| r.ok()).collect()
        };
        for old_id in existing_ids {
            if !fresh_ids.contains(old_id.as_str()) {
                let _ = tx.execute(
                    "DELETE FROM conversations WHERE scope_key = ?1 AND thread_id = ?2",
                    params![&scope, &old_id],
                );
                let _ = tx.execute(
                    "DELETE FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2",
                    params![&scope, &old_id],
                );
                let _ = tx.execute(
                    "DELETE FROM conversations_fts WHERE scope_key = ?1 AND thread_id = ?2",
                    params![&scope, &old_id],
                );
            }
        }

        tx.commit()
            .map_err(|e| format!("Failed to commit SQLite snapshot: {e}"))?;
        Ok(())
    }

    pub fn update_proposals_and_todos(
        &self,
        server_url: &str,
        user: &str,
        proposals: Option<&[Value]>,
        todos: Option<&[Value]>,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        if let Some(props) = proposals {
            let json_str = serde_json::to_string(props).unwrap_or_else(|_| "[]".to_string());
            conn.execute(
                "UPDATE mailbox_snapshot SET proposals_json = ?2, updated_at = ?3 WHERE scope_key = ?1",
                params![&scope, json_str, now_epoch_secs()],
            )
            .map_err(|e| format!("Failed to update proposals snapshot: {e}"))?;
        }
        if let Some(todo_rows) = todos {
            let json_str = serde_json::to_string(todo_rows).unwrap_or_else(|_| "[]".to_string());
            conn.execute(
                "UPDATE mailbox_snapshot SET todos_json = ?2, updated_at = ?3 WHERE scope_key = ?1",
                params![&scope, json_str, now_epoch_secs()],
            )
            .map_err(|e| format!("Failed to update todos snapshot: {e}"))?;
        }
        Ok(())
    }

    pub fn delete_thread(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start delete_thread tx: {e}"))?;
        let _ = tx.execute(
            "DELETE FROM conversations WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id],
        );
        let _ = tx.execute(
            "DELETE FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id],
        );
        let _ = tx.execute(
            "DELETE FROM conversations_fts WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id],
        );
        tx.commit()
            .map_err(|e| format!("Failed to commit delete_thread: {e}"))?;
        Ok(())
    }

    pub fn invalidate_detail(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute(
            "DELETE FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2",
            params![&scope, thread_id],
        )
        .map_err(|e| format!("Failed to invalidate conversation detail: {e}"))?;
        Ok(())
    }

    fn upsert_conversations_in_tx(
        tx: &rusqlite::Transaction<'_>,
        scope: &str,
        rows: &[Value],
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
                   row_json = excluded.row_json",
            )
            .map_err(|e| format!("Failed to prepare conversation upsert: {e}"))?;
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

            upsert_conv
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

            // Incremental FTS5 update: skip untouched threads completely!
            if prev_sig.as_deref() != Some(fts_sig.as_str()) {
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
        let now = now_epoch_secs();
        let body_text = if raw_body_text.trim().is_empty() {
            extract_detail_plain_text(detail)
        } else {
            decode_html_to_plain_text(raw_body_text)
        };

        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start detail transaction: {e}"))?;

        // thread_rev only grows on the server, so a snapshot below the cached one was read earlier
        // and must not undo it. Within one snapshot age, a draft keeps its higher cached revision;
        // drafts the snapshot omits stay removed.
        let cached = read_cached_detail(&tx, &scope, thread_id)?;
        let cached_drafts = match &cached {
            Some(c) if matches!((detail_thread_rev(c), detail_thread_rev(detail)), (Some(a), Some(b)) if a > b) => {
                return Ok(());
            }
            Some(c) => c.get("drafts").and_then(Value::as_array).cloned().unwrap_or_default(),
            None => Vec::new(),
        };
        let mut detail = detail.clone();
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
            Self::upsert_conversations_in_tx(&tx, &scope, std::slice::from_ref(&merged_val))?;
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

        // LRU cache budget pruning on conversation_details so disk usage stays bounded.
        tx.execute(
            "DELETE FROM conversation_details
             WHERE scope_key = ?1 AND thread_id NOT IN (
               SELECT thread_id FROM conversation_details
               WHERE scope_key = ?1
               ORDER BY updated_at DESC
               LIMIT ?2
             )",
            params![&scope, MAX_CACHED_DETAILS],
        )
        .map_err(|e| format!("Failed to prune old conversation details: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit conversation detail: {e}"))?;
        Ok(())
    }

    /// Puts a server-confirmed draft into the cached detail. The cache wins when it already holds
    /// this draft at the same or a higher revision (sealing and undo keep the revision), or when it
    /// omits the draft in a snapshot read after the thread moved past the draft's base_thread_rev
    /// (the draft was sent or otherwise left the active set). Returns the cached detail afterwards,
    /// or None when the thread has no cached detail.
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
        let Some(Value::Object(mut detail)) = read_cached_detail(&tx, &scope, thread_id)? else {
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
                "SELECT detail_json FROM conversation_details WHERE scope_key = ?1 AND thread_id = ?2",
                params![&scope, thread_id],
                |row| row.get(0),
            )
            .optional()
            .map_err(|e| format!("Failed to read cached detail: {e}"))?;
        Ok(raw.and_then(|s| serde_json::from_str(&s).ok()))
    }

    pub fn query_conversations(
        &self,
        server_url: &str,
        user: &str,
        folder: Option<&str>,
        email_account: Option<&str>,
        query: Option<&str>,
        unread_only: bool,
        limit: usize,
    ) -> Result<Vec<Value>, String> {
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(
                "SELECT row_json FROM conversations WHERE scope_key = ?1 ORDER BY last_message_at DESC",
            )
            .map_err(|e| format!("Failed to query SQLite conversations: {e}"))?;

        let folder_val = folder.unwrap_or("inbox");
        let q_lower = query.unwrap_or("").trim().to_ascii_lowercase();
        let fts_hits: Option<std::collections::HashSet<String>> = if q_lower.len() >= 2 {
            let fts_q = sanitize_fts_query(&q_lower);
            if !fts_q.is_empty() {
                conn.prepare(
                    "SELECT thread_id FROM conversations_fts WHERE scope_key = ?1 AND conversations_fts MATCH ?2 LIMIT 200",
                )
                .ok()
                .and_then(|mut s| {
                    s.query_map(params![&scope, fts_q], |r| r.get::<_, String>(0))
                        .ok()
                        .map(|iter| iter.filter_map(|r| r.ok()).collect())
                })
            } else {
                None
            }
        } else {
            None
        };

        let max_rows = limit.clamp(1, 200);
        let rows = stmt
            .query_map(params![&scope], |r| r.get::<_, String>(0))
            .map_err(|e| format!("Failed to iterate conversations: {e}"))?;

        let mut out = Vec::new();
        for raw in rows.flatten() {
            let Ok(row) = serde_json::from_str::<Value>(&raw) else {
                continue;
            };
            if let Some(acct) = email_account.filter(|s| !s.is_empty()) {
                if row.get("email_account").and_then(Value::as_str) != Some(acct) {
                    continue;
                }
            }
            if unread_only && row.get("seen").and_then(Value::as_bool).unwrap_or(false) {
                continue;
            }
            match folder_val {
                "starred" => {
                    if !row.get("starred").and_then(Value::as_bool).unwrap_or(false) {
                        continue;
                    }
                }
                "pinned" => {
                    if !row.get("pinned").and_then(Value::as_bool).unwrap_or(false) {
                        continue;
                    }
                }
                "inbox" | "archived" | "snoozed" | "trashed" => {
                    if row.get("folder_state").and_then(Value::as_str) != Some(folder_val) {
                        continue;
                    }
                }
                _ => {}
            }
            if !q_lower.is_empty() {
                let tid = row.get("thread_id").and_then(Value::as_str).unwrap_or("");
                let hay = format!(
                    "{} {}",
                    row.get("subject").and_then(Value::as_str).unwrap_or(""),
                    row.get("snippet").and_then(Value::as_str).unwrap_or("")
                )
                .to_ascii_lowercase();
                let in_fts = fts_hits.as_ref().map(|s| s.contains(tid)).unwrap_or(false);
                if !hay.contains(&q_lower) && !in_fts {
                    continue;
                }
            }
            out.push(row);
            if out.len() >= max_rows {
                break;
            }
        }
        Ok(out)
    }

    pub fn search_fts(
        &self,
        server_url: &str,
        user: &str,
        raw_query: &str,
        limit: usize,
    ) -> Result<Vec<String>, String> {
        let fts_query = sanitize_fts_query(raw_query);
        if fts_query.is_empty() {
            return Ok(Vec::new());
        }
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare(
                "SELECT thread_id FROM conversations_fts
                 WHERE scope_key = ?1 AND conversations_fts MATCH ?2
                 ORDER BY bm25(conversations_fts) LIMIT ?3",
            )
            .map_err(|e| format!("Failed to prepare FTS5 search: {e}"))?;
        let ids: Vec<String> = stmt
            .query_map(params![&scope, fts_query, limit.clamp(1, 200) as i64], |row| {
                row.get::<_, String>(0)
            })
            .map_err(|e| format!("FTS5 search failed: {e}"))?
            .filter_map(|r| r.ok())
            .collect();
        Ok(ids)
    }

    pub fn search_fts_rows(
        &self,
        server_url: &str,
        user: &str,
        raw_query: &str,
        limit: usize,
    ) -> Result<(Vec<String>, Vec<Value>), String> {
        let ids = self.search_fts(server_url, user, raw_query, limit)?;
        if ids.is_empty() {
            return Ok((ids, Vec::new()));
        }
        let scope = make_scope_key(server_url, user);
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let mut stmt = conn
            .prepare("SELECT row_json FROM conversations WHERE scope_key = ?1 AND thread_id = ?2")
            .map_err(|e| format!("Failed to prepare FTS row lookup: {e}"))?;
        let mut rows = Vec::with_capacity(ids.len());
        for tid in &ids {
            if let Ok(Some(raw)) = stmt
                .query_row(params![&scope, tid], |r| r.get::<_, String>(0))
                .optional()
            {
                if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                    rows.push(val);
                }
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

    pub fn save_sync_cursor(
        &self,
        server_url: &str,
        user: &str,
        latest_seq: i64,
        seen_op_ids: &[String],
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let start = seen_op_ids.len().saturating_sub(MAX_SEEN_OP_IDS);
        let trimmed_json = serde_json::to_string(&seen_op_ids[start..])
            .unwrap_or_else(|_| "[]".to_string());
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute(
            "UPDATE mailbox_snapshot
             SET latest_seq = MAX(latest_seq, ?2), seen_op_ids_json = ?3, updated_at = ?4
             WHERE scope_key = ?1",
            params![&scope, latest_seq, trimmed_json, now_epoch_secs()],
        )
        .map_err(|e| format!("Failed to update sync cursor: {e}"))?;
        Ok(())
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
        tx.execute(
            "DELETE FROM conversations_fts WHERE scope_key = ?1",
            params![&scope],
        )
        .map_err(|e| format!("Failed to clear FTS: {e}"))?;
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
    fn detail_merge_preserves_list_fields_coalesces_drafts_prunes_revoked_and_keeps_fifo() {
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
            .query_conversations(server, user, Some("inbox"), None, None, false, 10)
            .unwrap();
        let keep_row = rows.iter().find(|r| r["thread_id"] == "t-keep").unwrap();
        assert_eq!(keep_row["last_message_at"], "2026-12-09 10:00:00");
        assert_eq!(keep_row["imap_folder"], "INBOX");
        assert_eq!(keep_row["pending_proposals"], 1);
        assert_eq!(keep_row["open_todos"], 1);

        // Full snapshot without t-revoked must prune it from conversations + FTS!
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

    fn draft_db(tag: &str) -> (std::path::PathBuf, OfflineDb) {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-offline-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();
        (tmp, db)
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
        assert_eq!(db.get_detail(s, u, "t-1").unwrap().unwrap(), thread_detail(6, json!([])));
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
}
