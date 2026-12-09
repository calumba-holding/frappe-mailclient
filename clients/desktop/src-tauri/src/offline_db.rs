use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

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
    pub via: String,
    pub created_at: i64,
    pub attempts: i64,
    pub last_error: String,
}

fn now_epoch_secs() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn make_scope_key(server_url: &str, user: &str) -> String {
    format!("{}|{}", server_url.trim().to_ascii_lowercase(), user.trim().to_ascii_lowercase())
}

fn sanitize_fts_query(raw: &str) -> String {
    let tokens: Vec<String> = raw
        .split_whitespace()
        .map(|tok| {
            let clean: String = tok
                .chars()
                .filter(|c| c.is_alphanumeric() || *c == '@' || *c == '.' || *c == '-' || *c == '_')
                .collect();
            clean
        })
        .filter(|tok| !tok.is_empty())
        .map(|tok| format!("\"{tok}\"*"))
        .collect();
    tokens.join(" AND ")
}

pub struct OfflineDb {
    conn: Mutex<Connection>,
}

impl OfflineDb {
    pub fn open(config_dir: &Path) -> Result<Self, String> {
        fs::create_dir_all(config_dir)
            .map_err(|e| format!("Failed to create SQLite directory: {e}"))?;
        let db_path = config_dir.join("mailbox.sqlite3");
        let conn = Connection::open(&db_path)
            .map_err(|e| format!("Failed to open offline SQLite database: {e}"))?;

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600));
        }

        conn.execute_batch(
            "
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = NORMAL;
            PRAGMA foreign_keys = ON;
            PRAGMA busy_timeout = 5000;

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
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS conversations (
                scope_key TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                email_account TEXT NOT NULL,
                folder_state TEXT NOT NULL,
                last_message_at TEXT NOT NULL,
                seen INTEGER NOT NULL,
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
                created_at INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_outbox_scope_id
                ON outbox_ops (scope_key, id ASC);
            ",
        )
        .map_err(|e| format!("Failed to initialize SQLite schema: {e}"))?;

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

        let meta_row: Option<(String, String, String, Option<String>, String, String, String, String, i64, i64)> =
            if let Some(u) = user.filter(|s| !s.trim().is_empty()) {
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
                "SELECT row_json FROM conversations WHERE scope_key = ?1 ORDER BY last_message_at DESC",
            )
            .map_err(|e| format!("Failed to prepare conversations query: {e}"))?;
        let conversations: Vec<Value> = conv_stmt
            .query_map(params![&scope_key], |row| row.get::<_, String>(0))
            .map_err(|e| format!("Failed to read conversations: {e}"))?
            .filter_map(|r| r.ok())
            .filter_map(|raw| serde_json::from_str::<Value>(&raw).ok())
            .collect();

        let mut detail_stmt = conn
            .prepare(
                "SELECT thread_id, detail_json FROM conversation_details WHERE scope_key = ?1 ORDER BY updated_at DESC LIMIT 100",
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
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1",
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
            imap_configs: serde_json::from_str(&imap_configs_json).unwrap_or(Value::Object(Default::default())),
            latest_seq,
            pending_outbox_count: pending_outbox_count.max(0) as usize,
            updated_at,
        }))
    }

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

        let boot_str = match snapshot.boot {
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
               latest_seq = excluded.latest_seq,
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

        // Preserve any cached full body text for FTS5 while refreshing conversation rows.
        let mut body_by_thread: HashMap<String, String> = HashMap::new();
        {
            let mut stmt = tx
                .prepare("SELECT thread_id, body_text FROM conversation_details WHERE scope_key = ?1")
                .map_err(|e| format!("Failed to load cached bodies: {e}"))?;
            let rows = stmt
                .query_map(params![&scope], |row| {
                    Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
                })
                .map_err(|e| format!("Failed to iterate cached bodies: {e}"))?;
            for item in rows.flatten() {
                body_by_thread.insert(item.0, item.1);
            }
        }

        tx.execute("DELETE FROM conversations WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear old conversations: {e}"))?;
        tx.execute("DELETE FROM conversations_fts WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear FTS index: {e}"))?;

        {
            let mut insert_conv = tx
                .prepare(
                    "INSERT INTO conversations (scope_key, thread_id, email_account, folder_state, last_message_at, seen, row_json)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                )
                .map_err(|e| format!("Failed to prepare conversation insert: {e}"))?;
            let mut insert_fts = tx
                .prepare(
                    "INSERT INTO conversations_fts (scope_key, thread_id, subject, snippet, participants, body_text)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
                )
                .map_err(|e| format!("Failed to prepare FTS insert: {e}"))?;

            for row in &snapshot.conversations {
                let Some(thread_id) = row.get("thread_id").and_then(Value::as_str) else {
                    continue;
                };
                let email_account = row.get("email_account").and_then(Value::as_str).unwrap_or("");
                let folder_state = row.get("folder_state").and_then(Value::as_str).unwrap_or("inbox");
                let last_message_at = row.get("last_message_at").and_then(Value::as_str).unwrap_or("");
                let seen = if row.get("seen").and_then(Value::as_bool).unwrap_or(false) { 1 } else { 0 };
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
                let raw_json = serde_json::to_string(row).unwrap_or_else(|_| "{}".to_string());
                let cached_body = body_by_thread.get(thread_id).map(String::as_str).unwrap_or("");

                insert_conv
                    .execute(params![
                        &scope,
                        thread_id,
                        email_account,
                        folder_state,
                        last_message_at,
                        seen,
                        raw_json
                    ])
                    .map_err(|e| format!("Failed to insert conversation: {e}"))?;

                insert_fts
                    .execute(params![
                        &scope,
                        thread_id,
                        subject,
                        snippet,
                        participants,
                        cached_body
                    ])
                    .map_err(|e| format!("Failed to index conversation in FTS5: {e}"))?;
            }
        }

        tx.commit()
            .map_err(|e| format!("Failed to commit SQLite snapshot: {e}"))?;
        Ok(())
    }

    pub fn save_detail(
        &self,
        server_url: &str,
        user: &str,
        thread_id: &str,
        detail: &Value,
        body_text: &str,
    ) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let now = now_epoch_secs();
        let detail_json = serde_json::to_string(detail)
            .map_err(|e| format!("Failed to serialize conversation detail: {e}"))?;
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start detail transaction: {e}"))?;

        tx.execute(
            "INSERT INTO conversation_details (scope_key, thread_id, detail_json, body_text, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(scope_key, thread_id) DO UPDATE SET
               detail_json = excluded.detail_json,
               body_text = excluded.body_text,
               updated_at = excluded.updated_at",
            params![&scope, thread_id, detail_json, body_text, now],
        )
        .map_err(|e| format!("Failed to upsert conversation detail: {e}"))?;

        // Refresh FTS5 row so full message body is immediately searchable offline.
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
            params![&scope, thread_id, subject, snippet, participants, body_text],
        )
        .map_err(|e| format!("Failed to insert FTS detail row: {e}"))?;

        tx.commit()
            .map_err(|e| format!("Failed to commit conversation detail: {e}"))?;
        Ok(())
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

    pub fn enqueue_op(
        &self,
        server_url: &str,
        user: &str,
        op: OutboxOpInput,
    ) -> Result<usize, String> {
        // Security invariant (GP-03): never queue external irreversible send operations offline.
        if !ALLOWED_OUTBOX_OPS.contains(&op.op_name.as_str()) {
            return Err(format!(
                "Operation '{}' cannot be queued offline and requires a live server connection.",
                op.op_name
            ));
        }
        let scope = make_scope_key(server_url, user);
        let now = now_epoch_secs();
        let params_json = serde_json::to_string(&op.params)
            .map_err(|e| format!("Failed to serialize outbox params: {e}"))?;
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute(
            "INSERT OR IGNORE INTO outbox_ops (scope_key, op_id, op_name, method, params_json, via, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![&scope, op.op_id, op.op_name, op.method, params_json, op.via, now],
        )
        .map_err(|e| format!("Failed to enqueue offline op: {e}"))?;

        let count: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM outbox_ops WHERE scope_key = ?1",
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
                "SELECT op_id, op_name, method, params_json, via, created_at, attempts, last_error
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
                    params: serde_json::from_str(&raw_params).unwrap_or(Value::Object(Default::default())),
                    via: row.get(4)?,
                    created_at: row.get(5)?,
                    attempts: row.get(6)?,
                    last_error: row.get(7)?,
                })
            })
            .map_err(|e| format!("Failed to read outbox: {e}"))?;
        Ok(rows.filter_map(|r| r.ok()).collect())
    }

    pub fn remove_outbox_op(&self, op_id: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute("DELETE FROM outbox_ops WHERE op_id = ?1", params![op_id])
            .map_err(|e| format!("Failed to remove outbox op: {e}"))?;
        Ok(())
    }

    pub fn mark_outbox_error(&self, op_id: &str, error_msg: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        conn.execute(
            "UPDATE outbox_ops SET attempts = attempts + 1, last_error = ?2 WHERE op_id = ?1",
            params![op_id, error_msg],
        )
        .map_err(|e| format!("Failed to update outbox error: {e}"))?;
        Ok(())
    }

    pub fn clear_scope(&self, server_url: &str, user: &str) -> Result<(), String> {
        let scope = make_scope_key(server_url, user);
        let mut conn = self.conn.lock().map_err(|_| "Offline DB lock poisoned.".to_string())?;
        let tx = conn
            .transaction()
            .map_err(|e| format!("Failed to start clear transaction: {e}"))?;
        tx.execute("DELETE FROM mailbox_snapshot WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear snapshot: {e}"))?;
        tx.execute("DELETE FROM conversations WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear conversations: {e}"))?;
        tx.execute("DELETE FROM conversation_details WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear details: {e}"))?;
        tx.execute("DELETE FROM conversations_fts WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear FTS: {e}"))?;
        tx.execute("DELETE FROM outbox_ops WHERE scope_key = ?1", params![&scope])
            .map_err(|e| format!("Failed to clear outbox: {e}"))?;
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
    fn stores_snapshots_runs_fts5_search_and_queues_outbox_safely() {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-sqlite-test-{}", now_epoch_secs()));
        let _ = fs::remove_dir_all(&tmp);
        let db = OfflineDb::open(&tmp).unwrap();

        db.save_snapshot(
            "http://mailclient.localhost:18000",
            "alice@acme.example",
            OfflineSnapshotInput {
                boot: Some(json!({ "user": "alice@acme.example", "brand_name": "Mail" })),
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
                "messages": []
            }),
            "Warehouse dock B accepts express pallets until 15:30 CET",
        )
        .unwrap();

        // FTS5 finds full message body text offline!
        let hits = db
            .search_fts("http://mailclient.localhost:18000", "alice@acme.example", "pallets", 20)
            .unwrap();
        assert_eq!(hits, vec!["t-1042".to_string()]);

        // Allowed triage op queues cleanly; seal_and_send is strictly rejected!
        let count = db
            .enqueue_op(
                "http://mailclient.localhost:18000",
                "alice@acme.example",
                OutboxOpInput {
                    op_id: "op_offline_1".to_string(),
                    op_name: "triage".to_string(),
                    method: "POST".to_string(),
                    params: json!({ "thread_id": "t-1042", "action": "archive" }),
                    via: "human_ui".to_string(),
                },
            )
            .unwrap();
        assert_eq!(count, 1);

        let blocked = db.enqueue_op(
            "http://mailclient.localhost:18000",
            "alice@acme.example",
            OutboxOpInput {
                op_id: "op_illegal_send".to_string(),
                op_name: "seal_and_send".to_string(),
                method: "POST".to_string(),
                params: json!({ "draft_id": "D-1" }),
                via: "human_ui".to_string(),
            },
        );
        assert!(blocked.is_err());

        // Reload snapshot verifies full offline persistence + outbox count
        let loaded = db
            .load_snapshot("http://mailclient.localhost:18000", None)
            .unwrap()
            .expect("expected cached snapshot");
        assert_eq!(loaded.latest_seq, 42);
        assert_eq!(loaded.conversations.len(), 1);
        assert_eq!(loaded.details.len(), 1);
        assert_eq!(loaded.pending_outbox_count, 1);

        db.clear_scope("http://mailclient.localhost:18000", "alice@acme.example").unwrap();
        assert!(db
            .load_snapshot("http://mailclient.localhost:18000", Some("alice@acme.example"))
            .unwrap()
            .is_none());
        let _ = fs::remove_dir_all(&tmp);
    }
}
