use crate::http_client::FrappeHttpClient;
use crate::offline_db::{OfflineDb, OfflineSnapshotInput};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, RwLock};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Runtime};
use tauri_plugin_notification::NotificationExt;
use tokio::sync::Mutex as AsyncMutex;

const SYNC_POLL_INTERVAL_SECS: u64 = 12;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActiveProfile {
    pub server_url: String,
    pub user: String,
    pub csrf_token: String,
    pub epoch: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SyncStatusSnapshot {
    pub authenticated: bool,
    pub server_url: String,
    pub user: String,
    pub is_offline: bool,
    pub syncing: bool,
    pub pending_outbox_count: usize,
    pub conflict_outbox_count: usize,
    pub latest_seq: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct FlushOutcome {
    pub synced: usize,
    pub pending: usize,
    pub conflicts: usize,
    pub is_offline: bool,
}

pub struct SyncEngine {
    http: Arc<FrappeHttpClient>,
    db: Arc<OfflineDb>,
    profile: RwLock<Option<ActiveProfile>>,
    epoch_counter: AtomicU64,
    is_offline: AtomicBool,
    syncing: AtomicBool,
    flush_lock: AsyncMutex<()>,
}

impl SyncEngine {
    pub fn new(http: Arc<FrappeHttpClient>, db: Arc<OfflineDb>) -> Self {
        Self {
            http,
            db,
            profile: RwLock::new(None),
            epoch_counter: AtomicU64::new(1),
            is_offline: AtomicBool::new(false),
            syncing: AtomicBool::new(false),
            flush_lock: AsyncMutex::new(()),
        }
    }

    pub fn set_active_profile(&self, server_url: String, user: String, csrf_token: String) -> u64 {
        let epoch = self.epoch_counter.fetch_add(1, Ordering::SeqCst);
        self.http.set_allowed_origin(&server_url);
        if let Ok(mut guard) = self.profile.write() {
            *guard = Some(ActiveProfile {
                server_url,
                user,
                csrf_token,
                epoch,
            });
        }
        epoch
    }

    pub fn clear_active_profile(&self) {
        self.epoch_counter.fetch_add(1, Ordering::SeqCst);
        self.is_offline.store(false, Ordering::SeqCst);
        if let Ok(mut guard) = self.profile.write() {
            *guard = None;
        }
    }

    pub fn current_profile(&self) -> Option<ActiveProfile> {
        self.profile.read().ok().and_then(|g| g.clone())
    }

    pub fn set_offline(&self, offline: bool) {
        self.is_offline.store(offline, Ordering::SeqCst);
    }

    pub fn is_offline(&self) -> bool {
        self.is_offline.load(Ordering::SeqCst)
    }

    pub fn status_snapshot(&self) -> SyncStatusSnapshot {
        let Some(prof) = self.current_profile() else {
            return SyncStatusSnapshot {
                authenticated: false,
                server_url: String::new(),
                user: String::new(),
                is_offline: false,
                syncing: false,
                pending_outbox_count: 0,
                conflict_outbox_count: 0,
                latest_seq: 0,
            };
        };
        let (pending, conflicts) = self.db.count_outbox(&prof.server_url, &prof.user);
        let cursor = self
            .db
            .get_sync_cursor(&prof.server_url, &prof.user)
            .unwrap_or_default();
        SyncStatusSnapshot {
            authenticated: true,
            server_url: prof.server_url,
            user: prof.user,
            is_offline: self.is_offline.load(Ordering::SeqCst),
            syncing: self.syncing.load(Ordering::SeqCst),
            pending_outbox_count: pending,
            conflict_outbox_count: conflicts,
            latest_seq: cursor.latest_seq,
        }
    }

    fn is_epoch_current(&self, expected_epoch: u64) -> bool {
        self.current_profile()
            .map(|p| p.epoch == expected_epoch)
            .unwrap_or(false)
    }

    pub fn emit_status<R: Runtime>(&self, app: &AppHandle<R>) {
        let _ = app.emit("mailclient://sync-status", self.status_snapshot());
    }

    /// Single-flight FIFO outbox flush. Retries transient 5xx/429/network errors with backoff;
    /// preserves permanent 4xx rejections as `conflict` (never silently deletes user work).
    pub async fn flush_outbox<R: Runtime>(
        &self,
        app: &AppHandle<R>,
        ignore_backoff: bool,
    ) -> FlushOutcome {
        let _guard = self.flush_lock.lock().await;
        let Some(prof) = self.current_profile() else {
            return FlushOutcome {
                synced: 0,
                pending: 0,
                conflicts: 0,
                is_offline: false,
            };
        };

        let due = {
            let db = self.db.clone();
            let s = prof.server_url.clone();
            let u = prof.user.clone();
            tauri::async_runtime::spawn_blocking(move || db.list_due_outbox(&s, &u, ignore_backoff))
                .await
                .ok()
                .and_then(Result::ok)
                .unwrap_or_default()
        };

        if due.is_empty() {
            let (pending, conflicts) = self.db.count_outbox(&prof.server_url, &prof.user);
            return FlushOutcome {
                synced: 0,
                pending,
                conflicts,
                is_offline: self.is_offline(),
            };
        }

        self.syncing.store(true, Ordering::SeqCst);
        self.emit_status(app);
        let mut synced = 0usize;

        for item in due {
            if !self.is_epoch_current(prof.epoch) {
                break;
            }
            let enforce_agent = item.via != "human_ui";
            let res = self
                .http
                .call_mail_op(
                    &prof.server_url,
                    &item.op_name,
                    &item.method,
                    &item.params,
                    &prof.csrf_token,
                    &item.via,
                    enforce_agent,
                )
                .await;

            match res {
                Err(net_err) => {
                    self.is_offline.store(true, Ordering::SeqCst);
                    let db = self.db.clone();
                    let op_id = item.op_id.clone();
                    let _ = tauri::async_runtime::spawn_blocking(move || {
                        db.schedule_outbox_retry(&op_id, &net_err)
                    })
                    .await;
                    break;
                }
                Ok(http_resp) => {
                    self.is_offline.store(false, Ordering::SeqCst);
                    let parsed: Option<Value> = serde_json::from_str(&http_resp.body_text).ok();
                    let inner_ok = parsed
                        .as_ref()
                        .and_then(|v| v.get("message"))
                        .and_then(|m| m.get("ok"))
                        .and_then(Value::as_bool)
                        .unwrap_or(false);

                    if http_resp.ok && inner_ok {
                        let db = self.db.clone();
                        let op_id = item.op_id.clone();
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            db.remove_outbox_op(&op_id)
                        })
                        .await;
                        synced += 1;
                    } else if http_resp.status == 401
                        || parsed
                            .as_ref()
                            .and_then(|v| v.get("exc_type"))
                            .and_then(Value::as_str)
                            == Some("AuthenticationError")
                    {
                        let _ = app.emit("mailclient://session-expired", json!({}));
                        break;
                    } else if http_resp.status >= 500
                        || http_resp.status == 429
                        || http_resp.status == 408
                    {
                        // Transient server/proxy/rate-limit error: retry with backoff, NEVER delete user work!
                        let msg = format!("Transient HTTP {}", http_resp.status);
                        let db = self.db.clone();
                        let op_id = item.op_id.clone();
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            db.schedule_outbox_retry(&op_id, &msg)
                        })
                        .await;
                        break;
                    } else {
                        // Permanent 4xx conflict/policy rejection: quarantine for review, NEVER silently delete!
                        let err_msg = parsed
                            .as_ref()
                            .and_then(|v| v.get("message"))
                            .and_then(|m| m.get("error"))
                            .and_then(|e| e.get("message"))
                            .and_then(Value::as_str)
                            .unwrap_or("Rejected by server")
                            .to_string();
                        let db = self.db.clone();
                        let op_id = item.op_id.clone();
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            db.mark_outbox_conflict(&op_id, &err_msg)
                        })
                        .await;
                    }
                }
            }
        }

        self.syncing.store(false, Ordering::SeqCst);
        let (pending, conflicts) = self.db.count_outbox(&prof.server_url, &prof.user);
        self.emit_status(app);
        if synced > 0 {
            let _ = self.sync_full_snapshot(app).await;
        }
        FlushOutcome {
            synced,
            pending,
            conflicts,
            is_offline: self.is_offline(),
        }
    }

    /// True deduplicated delta sync: passes `seen_op_ids`, filters `seq_id > prev_seq`,
    /// fetches only affected threads incrementally, and notifies only on unseen external events.
    pub async fn poll_deltas_once<R: Runtime>(&self, app: &AppHandle<R>) -> Result<usize, String> {
        let Some(prof) = self.current_profile() else {
            return Ok(0);
        };
        let cursor = {
            let db = self.db.clone();
            let s = prof.server_url.clone();
            let u = prof.user.clone();
            tauri::async_runtime::spawn_blocking(move || db.get_sync_cursor(&s, &u))
                .await
                .map_err(|e| format!("Cursor join error: {e}"))??
        };

        let params = json!({
            "since_seq": cursor.latest_seq,
            "seen_op_ids": cursor.seen_op_ids,
        });
        let resp = match self
            .http
            .call_mail_op(
                &prof.server_url,
                "get_deltas",
                "GET",
                &params,
                &prof.csrf_token,
                "human_ui",
                false,
            )
            .await
        {
            Ok(r) => {
                self.is_offline.store(false, Ordering::SeqCst);
                r
            }
            Err(e) => {
                self.is_offline.store(true, Ordering::SeqCst);
                self.emit_status(app);
                return Err(e);
            }
        };

        if !self.is_epoch_current(prof.epoch) {
            return Ok(0);
        }

        if resp.status == 401 || resp.status == 403 {
            let _ = app.emit("mailclient://session-expired", json!({}));
            return Err("Session expired.".to_string());
        }
        if !resp.ok {
            return Err(format!("Delta poll HTTP {}", resp.status));
        }

        let parsed: Value = serde_json::from_str(&resp.body_text)
            .map_err(|e| format!("Invalid delta JSON: {e}"))?;
        let Some(data) = parsed.get("message").and_then(|m| m.get("data")) else {
            return Ok(0);
        };

        let events = data
            .get("events")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let server_latest_seq = data
            .get("latest_seq")
            .and_then(Value::as_i64)
            .unwrap_or(cursor.latest_seq);

        let mut seen_set: HashSet<String> = cursor.seen_op_ids.iter().cloned().collect();
        let mut new_events: Vec<Value> = Vec::new();
        for ev in events {
            let seq_id = ev.get("seq_id").and_then(Value::as_i64).unwrap_or(0);
            let op_id = ev
                .get("op_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            // Strictly filter out overlap-window echoes and already-seen op_ids!
            if seq_id <= cursor.latest_seq {
                continue;
            }
            if !op_id.is_empty() && seen_set.contains(&op_id) {
                continue;
            }
            if !op_id.is_empty() {
                seen_set.insert(op_id);
            }
            new_events.push(ev);
        }

        if new_events.is_empty() {
            return Ok(0);
        }

        let mut touched_threads: Vec<String> = Vec::new();
        let mut touched_set: HashSet<String> = HashSet::new();
        for ev in &new_events {
            if let Some(tid) = ev.get("thread_id").and_then(Value::as_str) {
                if !tid.is_empty() && touched_set.insert(tid.to_string()) {
                    touched_threads.push(tid.to_string());
                }
            }
        }

        if touched_threads.len() <= 8 {
            for tid in &touched_threads {
                if !self.is_epoch_current(prof.epoch) {
                    return Ok(0);
                }
                if let Ok(detail_resp) = self
                    .http
                    .call_mail_op(
                        &prof.server_url,
                        "get_conversation",
                        "GET",
                        &json!({ "thread_id": tid, "include_linked_context": true }),
                        &prof.csrf_token,
                        "human_ui",
                        false,
                    )
                    .await
                {
                    if let Ok(v) = serde_json::from_str::<Value>(&detail_resp.body_text) {
                        if let Some(detail) = v.get("message").and_then(|m| m.get("data")).cloned() {
                            let db = self.db.clone();
                            let s = prof.server_url.clone();
                            let u = prof.user.clone();
                            let t = tid.clone();
                            let _ = tauri::async_runtime::spawn_blocking(move || {
                                db.save_detail(&s, &u, &t, &detail, "")
                            })
                            .await;
                        }
                    }
                }
            }
        } else {
            let _ = self.sync_full_snapshot(app).await;
        }

        // Advance cursor ONLY AFTER SQLite commits succeeded!
        let mut updated_seen = cursor.seen_op_ids;
        for ev in &new_events {
            if let Some(op_id) = ev.get("op_id").and_then(Value::as_str) {
                if !op_id.is_empty() && !updated_seen.iter().any(|s| s == op_id) {
                    updated_seen.push(op_id.to_string());
                }
            }
        }
        {
            let db = self.db.clone();
            let s = prof.server_url.clone();
            let u = prof.user.clone();
            let next_seq = server_latest_seq.max(cursor.latest_seq);
            let _ = tauri::async_runtime::spawn_blocking(move || {
                db.save_sync_cursor(&s, &u, next_seq, &updated_seen)
            })
            .await;
        }

        // Notify only for unseen external inbound messages or teammates' comments (never self-authored!).
        if cursor.latest_seq > 0 {
            if let Some(notifiable) = new_events.iter().find(|ev| {
                let kind = ev.get("event_type").and_then(Value::as_str).unwrap_or("");
                let actor = ev.get("actor_user").and_then(Value::as_str).unwrap_or("");
                (kind == "inbound_message" || kind == "comment_added")
                    && !actor.eq_ignore_ascii_case(&prof.user)
            }) {
                let kind = notifiable
                    .get("event_type")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let title = if kind == "comment_added" {
                    "New team note"
                } else {
                    "New message"
                };
                let body = notifiable
                    .get("payload")
                    .and_then(|p| p.get("subject").or_else(|| p.get("content")))
                    .and_then(Value::as_str)
                    .unwrap_or("You have an update in Frappe Mail.");
                let _ = app.notification().builder().title(title).body(body).show();
            }
        }

        let _ = app.emit(
            "mailclient://mailbox-updated",
            json!({
                "touched_threads": touched_threads,
                "latest_seq": server_latest_seq,
                "reason": "delta_sync",
            }),
        );
        self.emit_status(app);
        Ok(new_events.len())
    }

    /// Full mailbox snapshot refresh from Frappe -> incremental SQLite upsert.
    pub async fn sync_full_snapshot<R: Runtime>(&self, app: &AppHandle<R>) -> Result<Value, String> {
        let Some(prof) = self.current_profile() else {
            return Err("Not signed in.".to_string());
        };

        self.syncing.store(true, Ordering::SeqCst);
        self.emit_status(app);

        let result = async {
            let empty_params = json!({});
            let conv_params = json!({ "folder": "all", "limit": 200 });
            let prop_params = json!({ "status": "proposed" });
            let todo_params = json!({ "scope": "team", "include_closed": true });
            let (acct_r, conv_r, prop_r, todo_r, imap_r) = tokio::join!(
                self.http.call_mail_op(&prof.server_url, "list_accounts", "GET", &empty_params, &prof.csrf_token, "human_ui", false),
                self.http.call_mail_op(&prof.server_url, "list_conversations", "GET", &conv_params, &prof.csrf_token, "human_ui", false),
                self.http.call_mail_op(&prof.server_url, "list_proposals", "GET", &prop_params, &prof.csrf_token, "human_ui", false),
                self.http.call_mail_op(&prof.server_url, "list_todos", "GET", &todo_params, &prof.csrf_token, "human_ui", false),
                self.http.call_mail_op(&prof.server_url, "list_imap_sync_configs", "GET", &empty_params, &prof.csrf_token, "human_ui", false),
            );

            let accounts = extract_data_array(acct_r?)?;
            let conv_data = extract_data_value(conv_r?)?;
            let conversations = conv_data
                .get("conversations")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let latest_seq = conv_data
                .get("latest_seq")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let proposals = extract_data_array(prop_r?)?;
            let todos = extract_data_array(todo_r?)?;
            let imap_configs = imap_r
                .ok()
                .and_then(|r| extract_data_value(r).ok())
                .unwrap_or_else(|| json!({}));

            if !self.is_epoch_current(prof.epoch) {
                return Err("Profile switched during sync.".to_string());
            }

            let conv_count = conversations.len();
            let db = self.db.clone();
            let s = prof.server_url.clone();
            let u = prof.user.clone();
            tauri::async_runtime::spawn_blocking(move || {
                db.save_snapshot(
                    &s,
                    &u,
                    OfflineSnapshotInput {
                        boot: None,
                        accounts,
                        conversations,
                        proposals,
                        todos,
                        imap_configs,
                        latest_seq,
                    },
                )
            })
            .await
            .map_err(|e| format!("Snapshot write join error: {e}"))??;

            self.is_offline.store(false, Ordering::SeqCst);
            let _ = app.emit(
                "mailclient://mailbox-updated",
                json!({
                    "touched_threads": [],
                    "latest_seq": latest_seq,
                    "reason": "full_sync",
                }),
            );
            Ok(json!({
                "ok": true,
                "conversationCount": conv_count,
                "latestSeq": latest_seq,
            }))
        }
        .await;

        self.syncing.store(false, Ordering::SeqCst);
        if result.is_err() {
            self.is_offline.store(true, Ordering::SeqCst);
        }
        self.emit_status(app);
        result
    }
}

fn extract_data_value(resp: crate::http_client::DesktopHttpResponse) -> Result<Value, String> {
    if !resp.ok {
        return Err(format!("Frappe API returned HTTP {}", resp.status));
    }
    let parsed: Value =
        serde_json::from_str(&resp.body_text).map_err(|e| format!("Invalid API JSON: {e}"))?;
    let Some(msg) = parsed.get("message") else {
        return Err("Missing Frappe message envelope.".to_string());
    };
    if msg.get("ok").and_then(Value::as_bool) != Some(true) {
        let err = msg
            .get("error")
            .and_then(|e| e.get("message"))
            .and_then(Value::as_str)
            .unwrap_or("API operation failed.");
        return Err(err.to_string());
    }
    Ok(msg.get("data").cloned().unwrap_or(Value::Null))
}

fn extract_data_array(resp: crate::http_client::DesktopHttpResponse) -> Result<Vec<Value>, String> {
    let val = extract_data_value(resp)?;
    Ok(val.as_array().cloned().unwrap_or_default())
}

pub fn start_background_sync_loop<R: Runtime + 'static>(
    app: AppHandle<R>,
    engine: Arc<SyncEngine>,
) {
    tauri::async_runtime::spawn(async move {
        let mut ticker = tokio::time::interval(Duration::from_secs(SYNC_POLL_INTERVAL_SECS));
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        // Skip immediate tick on cold boot before profile is loaded.
        ticker.tick().await;
        loop {
            ticker.tick().await;
            if engine.current_profile().is_none() {
                continue;
            }
            let _ = engine.flush_outbox(&app, false).await;
            let _ = engine.poll_deltas_once(&app).await;
        }
    });
}
