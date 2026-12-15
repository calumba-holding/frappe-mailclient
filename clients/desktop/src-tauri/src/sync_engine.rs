use crate::http_client::FrappeHttpClient;
use crate::offline_db::{
    OfflineDb, OfflineSnapshotInput, OutboxOpRecord, OutboxReplayResult, OutboxTransition,
};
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

    pub fn set_active_profile(
        &self,
        server_url: String,
        user: String,
        csrf_token: String,
    ) -> Result<u64, String> {
        let normalized_origin = self.http.set_allowed_origin(&server_url)?;
        let epoch = self.epoch_counter.fetch_add(1, Ordering::SeqCst);
        if let Ok(mut guard) = self.profile.write() {
            *guard = Some(ActiveProfile {
                server_url: normalized_origin,
                user,
                csrf_token,
                epoch,
            });
        }
        Ok(epoch)
    }

    /// Revalidates the live Frappe session cookie against `prof.user` and refreshes `csrf_token`.
    /// Returns `Ok(Some(csrf))` when confirmed, `Ok(None)` ONLY on confirmed auth/user mismatch
    /// (401/403 or Guest/wrong user), or `Err(...)` on transient 5xx/429/408/captive-portal/network errors.
    pub async fn refresh_profile_csrf(&self, prof: &ActiveProfile) -> Result<Option<String>, String> {
        let resp = self
            .http
            .call_mail_op(
                &prof.server_url,
                "get_boot_context",
                "GET",
                &json!({}),
                "",
                "human_ui",
                false,
            )
            .await?;

        if resp.status == 401 || resp.status == 403 {
            return Ok(None);
        }
        if !resp.ok {
            return Err(format!("Transient boot context HTTP {}", resp.status));
        }
        let parsed: Value = serde_json::from_str(&resp.body_text)
            .map_err(|e| format!("Non-JSON boot context response (proxy/captive portal): {e}"))?;
        let Some(data) = parsed.get("message").and_then(|m| m.get("data")) else {
            return Err("Unexpected boot context envelope.".to_string());
        };
        let remote_user = data.get("user").and_then(Value::as_str).unwrap_or("Guest");
        let remote_csrf = data
            .get("csrf_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if remote_user.is_empty()
            || remote_user.eq_ignore_ascii_case("Guest")
            || !remote_user.eq_ignore_ascii_case(&prof.user)
        {
            return Ok(None);
        }
        if remote_csrf.is_empty() {
            return Err("Boot context omitted csrf_token.".to_string());
        }
        if let Ok(mut guard) = self.profile.write() {
            if let Some(active) = guard.as_mut() {
                if active.epoch == prof.epoch {
                    active.csrf_token = remote_csrf.clone();
                }
            }
        }
        Ok(Some(remote_csrf))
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

    /// Settles a replayed row only if it still holds the sent ticket. `Err` is a storage
    /// failure: the row stays as it was, which is not the same as being superseded.
    async fn settle_outbox(
        &self,
        prof: &ActiveProfile,
        item: &OutboxOpRecord,
        result: OutboxReplayResult,
    ) -> Result<OutboxTransition, String> {
        let db = self.db.clone();
        let (s, u, item) = (prof.server_url.clone(), prof.user.clone(), item.clone());
        tauri::async_runtime::spawn_blocking(move || db.settle_outbox_op(&s, &u, &item, result))
            .await
            .map_err(|e| format!("Outbox settlement task failed: {e}"))?
    }

    /// Dispatch preflight: the row is still the unchanged FIFO head, and the profile is still
    /// active after that SQLite await, since a switch can land while the check runs.
    async fn may_dispatch(&self, prof: &ActiveProfile, item: &OutboxOpRecord) -> bool {
        let db = self.db.clone();
        let (s, u, sent) = (prof.server_url.clone(), prof.user.clone(), item.clone());
        let current =
            tauri::async_runtime::spawn_blocking(move || db.is_outbox_op_current(&s, &u, &sent))
                .await;
        matches!(current, Ok(Ok(true))) && self.is_epoch_current(prof.epoch)
    }

    /// Connectivity and session verdicts from a profile that is no longer active must not leak
    /// into the profile that replaced it.
    fn set_offline_for(&self, epoch: u64, offline: bool) {
        if self.is_epoch_current(epoch) {
            self.set_offline(offline);
        }
    }

    fn emit_session_expired_for<R: Runtime>(&self, app: &AppHandle<R>, epoch: u64) {
        if self.is_epoch_current(epoch) {
            let _ = app.emit("mailclient://session-expired", json!({}));
        }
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
            let db = self.db.clone();
            let s = prof.server_url.clone();
            let u = prof.user.clone();
            let (pending, conflicts) =
                tauri::async_runtime::spawn_blocking(move || db.count_outbox(&s, &u))
                    .await
                    .unwrap_or((0, 0));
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
        let mut active_csrf = prof.csrf_token.clone();

        // Always verify cookie-jar user identity and obtain a live CSRF token before replaying
        // after a cold offline boot (where SQLite scrubbed csrf_token to "").
        if active_csrf.is_empty() {
            match self.refresh_profile_csrf(&prof).await {
                Ok(Some(fresh_csrf)) => {
                    active_csrf = fresh_csrf;
                    self.set_offline_for(prof.epoch, false);
                }
                Ok(None) => {
                    self.syncing.store(false, Ordering::SeqCst);
                    self.emit_session_expired_for(app, prof.epoch);
                    self.emit_status(app);
                    let db = self.db.clone();
                    let s = prof.server_url.clone();
                    let u = prof.user.clone();
                    let (pending, conflicts) =
                        tauri::async_runtime::spawn_blocking(move || db.count_outbox(&s, &u))
                            .await
                            .unwrap_or((0, 0));
                    return FlushOutcome {
                        synced: 0,
                        pending,
                        conflicts,
                        is_offline: false,
                    };
                }
                Err(_) => {
                    self.set_offline_for(prof.epoch, true);
                    self.syncing.store(false, Ordering::SeqCst);
                    self.emit_status(app);
                    let db = self.db.clone();
                    let s = prof.server_url.clone();
                    let u = prof.user.clone();
                    let (pending, conflicts) =
                        tauri::async_runtime::spawn_blocking(move || db.count_outbox(&s, &u))
                            .await
                            .unwrap_or((0, 0));
                    return FlushOutcome {
                        synced: 0,
                        pending,
                        conflicts,
                        is_offline: true,
                    };
                }
            }
        }

        for item in due {
            // Switched profile, or edited, cancelled or unreadable since listing: the next flush relists it.
            if !self.may_dispatch(&prof, &item).await {
                break;
            }
            let enforce_agent = item.via != "human_ui";
            let mut res = self
                .http
                .call_mail_op(
                    &prof.server_url,
                    &item.op_name,
                    &item.method,
                    &item.params,
                    &active_csrf,
                    &item.via,
                    enforce_agent,
                )
                .await;

            // If Frappe rejects with 400 CSRFTokenError or 403 PermissionError (guest/expired),
            // revalidate session & CSRF once before classifying as session-expired or conflict.
            if let Ok(ref http_resp) = res {
                let maybe_csrf_or_auth = http_resp.status == 403
                    || (http_resp.status == 400
                        && (http_resp.body_text.contains("CSRF")
                            || http_resp.body_text.contains("Invalid Request")));
                if maybe_csrf_or_auth {
                    if !self.is_epoch_current(prof.epoch) {
                        break;
                    }
                    match self.refresh_profile_csrf(&prof).await {
                        Ok(Some(fresh_csrf)) => {
                            if !self.may_dispatch(&prof, &item).await {
                                break;
                            }
                            active_csrf = fresh_csrf;
                            res = self
                                .http
                                .call_mail_op(
                                    &prof.server_url,
                                    &item.op_name,
                                    &item.method,
                                    &item.params,
                                    &active_csrf,
                                    &item.via,
                                    enforce_agent,
                                )
                                .await;
                        }
                        Ok(None) => {
                            self.emit_session_expired_for(app, prof.epoch);
                            break;
                        }
                        Err(net_err) => {
                            self.set_offline_for(prof.epoch, true);
                            let _ = self
                                .settle_outbox(&prof, &item, OutboxReplayResult::Transient(net_err))
                                .await;
                            break;
                        }
                    }
                }
            }

            let result = match res {
                Err(net_err) => {
                    self.set_offline_for(prof.epoch, true);
                    OutboxReplayResult::Transient(net_err)
                }
                Ok(http_resp) => {
                    self.set_offline_for(prof.epoch, false);
                    let parsed: Option<Value> = serde_json::from_str(&http_resp.body_text).ok();
                    let inner_ok = parsed
                        .as_ref()
                        .and_then(|v| v.get("message"))
                        .and_then(|m| m.get("ok"))
                        .and_then(Value::as_bool)
                        .unwrap_or(false);

                    if http_resp.ok && inner_ok {
                        OutboxReplayResult::Acked
                    } else if http_resp.status == 401
                        || parsed
                            .as_ref()
                            .and_then(|v| v.get("exc_type"))
                            .and_then(Value::as_str)
                            == Some("AuthenticationError")
                    {
                        self.emit_session_expired_for(app, prof.epoch);
                        break;
                    } else if http_resp.status >= 500
                        || http_resp.status == 429
                        || http_resp.status == 408
                    {
                        // Transient server/proxy/rate-limit error: retry with backoff, NEVER delete user work!
                        OutboxReplayResult::Transient(format!("Transient HTTP {}", http_resp.status))
                    } else {
                        // Permanent 4xx conflict/policy rejection: quarantine for review, NEVER silently delete!
                        OutboxReplayResult::Rejected(
                            parsed
                                .as_ref()
                                .and_then(|v| v.get("message"))
                                .and_then(|m| m.get("error"))
                                .and_then(|e| e.get("message"))
                                .and_then(Value::as_str)
                                .unwrap_or("Rejected by server")
                                .to_string(),
                        )
                    }
                }
            };
            let (acked, transient) = (
                result == OutboxReplayResult::Acked,
                matches!(result, OutboxReplayResult::Transient(_)),
            );
            // FIFO: a later row may go only once this head is settled. A superseded head is still
            // pending in a newer form, and a storage failure left it untouched.
            match self.settle_outbox(&prof, &item, result).await {
                Ok(OutboxTransition::Applied) if !transient => synced += usize::from(acked),
                _ => break,
            }
        }

        self.syncing.store(false, Ordering::SeqCst);
        let db = self.db.clone();
        let s = prof.server_url.clone();
        let u = prof.user.clone();
        let (pending, conflicts) =
            tauri::async_runtime::spawn_blocking(move || db.count_outbox(&s, &u))
                .await
                .unwrap_or((0, 0));
        self.emit_status(app);
        if synced > 0 && self.is_epoch_current(prof.epoch) {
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

        // Cap query-string seen_op_ids to the 32 most recent IDs (~1.4 KB) to stay well under
        // Gunicorn's 4094-byte request-line limit; full 256-entry dedup runs locally below.
        let query_seen_start = cursor.seen_op_ids.len().saturating_sub(32);
        let query_seen = &cursor.seen_op_ids[query_seen_start..];
        let params = json!({
            "since_seq": cursor.latest_seq,
            "seen_op_ids": query_seen,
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
            let op_id = ev
                .get("op_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            // Rely on op_id deduplication rather than rejecting seq_id <= cursor.latest_seq so
            // late-committed transactions inside Frappe's 64-event overlap window are never dropped.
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
        let mut refresh_proposals = false;
        let mut refresh_todos = false;
        for ev in &new_events {
            if let Some(tid) = ev.get("thread_id").and_then(Value::as_str) {
                if !tid.is_empty() && touched_set.insert(tid.to_string()) {
                    touched_threads.push(tid.to_string());
                }
            }
            let kind = ev.get("event_type").and_then(Value::as_str).unwrap_or("");
            if kind.contains("proposal") {
                refresh_proposals = true;
            }
            if kind.contains("todo") || kind.contains("handoff") {
                refresh_todos = true;
            }
        }

        let mut all_updates_ok = true;
        if touched_threads.len() <= 8 {
            for tid in &touched_threads {
                if !self.is_epoch_current(prof.epoch) {
                    return Ok(0);
                }
                match self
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
                    Ok(detail_resp) if detail_resp.ok => {
                        if let Some(detail) = serde_json::from_str::<Value>(&detail_resp.body_text)
                            .ok()
                            .and_then(|v| v.get("message").and_then(|m| m.get("data")).cloned())
                        {
                            let db = self.db.clone();
                            let s = prof.server_url.clone();
                            let u = prof.user.clone();
                            let t = tid.clone();
                            let saved = tauri::async_runtime::spawn_blocking(move || {
                                db.save_detail(&s, &u, &t, &detail, "")
                            })
                            .await
                            .ok()
                            .and_then(Result::ok);
                            if saved.is_none() {
                                all_updates_ok = false;
                            }
                        } else {
                            all_updates_ok = false;
                        }
                    }
                    Ok(detail_resp) if detail_resp.status == 404 || detail_resp.status == 403 => {
                        // Thread deleted or access revoked: purge locally and let cursor advance.
                        let db = self.db.clone();
                        let s = prof.server_url.clone();
                        let u = prof.user.clone();
                        let t = tid.clone();
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            db.delete_thread(&s, &u, &t)
                        })
                        .await;
                    }
                    _ => {
                        all_updates_ok = false;
                    }
                }
            }

            if refresh_proposals || refresh_todos {
                let props = if refresh_proposals {
                    self.http
                        .call_mail_op(
                            &prof.server_url,
                            "list_proposals",
                            "GET",
                            &json!({ "status": "proposed" }),
                            &prof.csrf_token,
                            "human_ui",
                            false,
                        )
                        .await
                        .ok()
                        .and_then(|r| extract_data_array(r).ok())
                } else {
                    None
                };
                let todo_rows = if refresh_todos {
                    self.http
                        .call_mail_op(
                            &prof.server_url,
                            "list_todos",
                            "GET",
                            &json!({ "scope": "team", "include_closed": true }),
                            &prof.csrf_token,
                            "human_ui",
                            false,
                        )
                        .await
                        .ok()
                        .and_then(|r| extract_data_array(r).ok())
                } else {
                    None
                };
                if (refresh_proposals && props.is_none()) || (refresh_todos && todo_rows.is_none()) {
                    all_updates_ok = false;
                } else {
                    let db = self.db.clone();
                    let s = prof.server_url.clone();
                    let u = prof.user.clone();
                    let saved = tauri::async_runtime::spawn_blocking(move || {
                        db.update_proposals_and_todos(&s, &u, props.as_deref(), todo_rows.as_deref())
                    })
                    .await
                    .ok()
                    .and_then(Result::ok);
                    if saved.is_none() {
                        all_updates_ok = false;
                    }
                }
            }
        } else if self.sync_full_snapshot(app).await.is_err() {
            all_updates_ok = false;
        }

        // Advance cursor ONLY AFTER all SQLite commits succeeded!
        if !all_updates_ok {
            return Err("Partial delta update failed; deferring cursor advance.".to_string());
        }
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
            tauri::async_runtime::spawn_blocking(move || {
                db.save_sync_cursor(&s, &u, next_seq, &updated_seen)
            })
            .await
            .map_err(|e| format!("Cursor save join error: {e}"))??;
        }

        // Notify only for unseen external inbound messages or teammates' comments (never self-authored!).
        if cursor.latest_seq > 0 {
            if let Some(notifiable) = new_events.iter().find(|ev| {
                let kind = ev.get("event_type").and_then(Value::as_str).unwrap_or("");
                let actor = ev.get("actor_user").and_then(Value::as_str).unwrap_or("");
                (kind == "message_inserted" || kind == "inbound_message" || kind == "comment_added")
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

            self.set_offline_for(prof.epoch, false);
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
            self.set_offline_for(prof.epoch, true);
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
