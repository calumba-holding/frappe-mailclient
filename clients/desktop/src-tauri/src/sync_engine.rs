use crate::http_client::FrappeHttpClient;
use crate::offline_db::{
    OfflineDb, OutboxOpRecord, OutboxReplayResult, OutboxTransition,
};
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicU8, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Runtime};
use tauri_plugin_notification::NotificationExt;
use tokio::sync::Mutex as AsyncMutex;

const SYNC_POLL_INTERVAL_SECS: u64 = 12;
const WALK_PAGE_LIMIT: usize = 500;
const WALK_PAGES_PER_TICK: usize = 4;
const DELTA_PAGE_LIMIT: usize = 500;
const DELTA_PAGES_PER_TICK: usize = 4;
const DETAIL_BATCH: usize = 20;
const LEGACY_DETAIL_BATCH: usize = 8;
const DETAIL_BATCHES_PER_TICK: usize = 25;
const REWALK_AFTER_SECS: i64 = 6 * 3600;
const MANUAL_REWALK_AFTER_SECS: i64 = 300;
/// Account access can be revoked at any time; the reader must stop showing a revoked account
/// within about a minute, independent of the 6-hour walk.
const META_REFRESH_SECS: i64 = 60;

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
    sync_lock: AsyncMutex<()>,
    api_mode: AtomicU8,
    /// `(epoch, cookie generation)` whose session user was confirmed to equal the profile user.
    verified: Mutex<Option<(u64, u64)>>,
    meta: Mutex<Option<MetaStamp>>,
}

struct MetaStamp {
    epoch: u64,
    at: i64,
    accounts: Vec<Value>,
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
            sync_lock: AsyncMutex::new(()),
            api_mode: AtomicU8::new(ApiMode::Unknown as u8),
            verified: Mutex::new(None),
            meta: Mutex::new(None),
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
        self.set_api_mode(ApiMode::Unknown);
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
        let cookie_gen = self.http.cookie_generation();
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
                    if let Ok(mut verified) = self.verified.lock() {
                        *verified = Some((prof.epoch, cookie_gen));
                    }
                }
            }
        }
        Ok(Some(remote_csrf))
    }

    /// True while `prof` is the active profile and the cookie jar still holds the session that was
    /// confirmed to belong to `prof.user`. Every response is checked before it is written or emitted.
    pub fn is_bound(&self, prof: &ActiveProfile) -> bool {
        self.is_epoch_current(prof.epoch)
            && self.verified.lock().ok().and_then(|v| *v) == Some((prof.epoch, self.http.cookie_generation()))
    }

    /// Returns the active profile with a live CSRF token once its session user is confirmed for the
    /// current cookie jar, revalidating after a profile switch, cold offline start, or login change.
    async fn bound_profile<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile) -> Result<ActiveProfile, String> {
        // A second pass covers a boot reply whose own Set-Cookie moved the jar during the check.
        for _ in 0..2 {
            if self.is_bound(prof) {
                break;
            }
            match self.refresh_profile_csrf(prof).await {
                Ok(Some(_)) => self.set_offline_for(prof.epoch, false),
                Ok(None) => {
                    self.emit_session_expired_for(app, prof.epoch);
                    return Err("Session expired.".to_string());
                }
                Err(e) => {
                    self.set_offline_for(prof.epoch, true);
                    self.emit_status(app);
                    return Err(e);
                }
            }
        }
        match self.current_profile() {
            Some(active) if active.epoch == prof.epoch && self.is_bound(&active) => Ok(active),
            _ => Err("Profile or session changed during sync.".to_string()),
        }
    }

    /// Clears a scope only between sync and flush steps, so no in-flight step writes it back.
    pub async fn clear_scope(&self, server_url: &str, user: &str, preserve_outbox: bool) -> Result<(), String> {
        let _flush = self.flush_lock.lock().await;
        let _sync = self.sync_lock.lock().await;
        let (s, u) = (server_url.to_string(), user.to_string());
        self.db_task(move |db| db.clear_scope(&s, &u, preserve_outbox)).await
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
        matches!(current, Ok(Ok(true))) && self.is_bound(prof)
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
        let prof = match self.bound_profile(app, &prof).await {
            Ok(bound) => bound,
            Err(_) => {
                self.syncing.store(false, Ordering::SeqCst);
                self.emit_status(app);
                let db = self.db.clone();
                let (s, u) = (prof.server_url.clone(), prof.user.clone());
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
        };
        let mut synced = 0usize;
        let mut active_csrf = prof.csrf_token.clone();

        for item in due {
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
            let _ = self.sync_tick(app).await;
        }
        FlushOutcome {
            synced,
            pending,
            conflicts,
            is_offline: self.is_offline(),
        }
    }

    /// One background step: resume or start the walk, page deltas, then drain queued details.
    /// Every stage commits its own progress, so an interrupted step resumes where it stopped.
    pub async fn sync_tick<R: Runtime>(&self, app: &AppHandle<R>) -> Result<usize, String> {
        self.sync_with_rewalk(app, REWALK_AFTER_SECS).await
    }

    async fn sync_with_rewalk<R: Runtime>(&self, app: &AppHandle<R>, rewalk_after_secs: i64) -> Result<usize, String> {
        let _guard = self.sync_lock.lock().await;
        let Some(prof) = self.current_profile() else {
            return Ok(0);
        };
        let prof = self.bound_profile(app, &prof).await?;
        let meta = if self.meta_due(&prof) { self.refresh_meta(app, &prof).await } else { Ok(()) };
        let walk = self.walk_step(app, &prof, rewalk_after_secs).await;
        let deltas = self.poll_deltas(app, &prof).await;
        let drained = self.drain_details(app, &prof).await;
        meta?;
        walk?;
        drained?;
        deltas
    }

    async fn db_task<T: Send + 'static>(
        &self,
        task: impl FnOnce(&OfflineDb) -> Result<T, String> + Send + 'static,
    ) -> Result<T, String> {
        let db = self.db.clone();
        tauri::async_runtime::spawn_blocking(move || task(&db))
            .await
            .map_err(|e| format!("SQLite task failed: {e}"))?
    }

    /// Sends one read with the profile's live CSRF token. A 401, 403 or CSRF rejection revalidates
    /// the session once and retries; only a confirmed user mismatch reports session expiry.
    async fn call_api<T: DeserializeOwned, R: Runtime>(
        &self,
        app: &AppHandle<R>,
        prof: &ActiveProfile,
        op: &str,
        method: &str,
        params: &Value,
    ) -> Result<T, ApiError> {
        let mut revalidated = false;
        loop {
            let csrf = match self.current_profile() {
                Some(active) if active.epoch == prof.epoch && self.is_bound(prof) => active.csrf_token,
                _ => return Err(ApiError::Failed("Profile or session changed during sync.".to_string())),
            };
            let resp = match self.http.call_mail_op(&prof.server_url, op, method, params, &csrf, "human_ui", false).await {
                Ok(r) => r,
                Err(e) => {
                    self.set_offline_for(prof.epoch, true);
                    self.emit_status(app);
                    return Err(ApiError::Failed(e));
                }
            };
            self.set_offline_for(prof.epoch, false);
            if !self.is_bound(prof) {
                return Err(ApiError::Failed("Profile or session changed during sync.".to_string()));
            }
            if !revalidated && needs_session_check(&resp) {
                revalidated = true;
                match self.refresh_profile_csrf(prof).await {
                    Ok(Some(_)) => continue,
                    Ok(None) => {
                        self.emit_session_expired_for(app, prof.epoch);
                        return Err(ApiError::Failed("Session expired.".to_string()));
                    }
                    Err(e) => {
                        self.set_offline_for(prof.epoch, true);
                        self.emit_status(app);
                        return Err(ApiError::Failed(e));
                    }
                }
            }
            let envelope: Option<Envelope<T>> = serde_json::from_str(&resp.body_text).ok();
            return match envelope {
                Some(Envelope { message: Reply { ok: true, data: Some(data), .. } }) if resp.ok => Ok(data),
                Some(Envelope { message: Reply { error: Some(err), .. } }) => Err(ApiError::Rejected(err)),
                _ if is_missing_endpoint(&resp) => Err(ApiError::Unsupported),
                _ => Err(ApiError::Failed(format!("{op} returned HTTP {}", resp.status))),
            };
        }
    }

    fn api_mode(&self) -> ApiMode {
        ApiMode::from(self.api_mode.load(Ordering::SeqCst))
    }

    fn set_api_mode(&self, mode: ApiMode) {
        self.api_mode.store(mode as u8, Ordering::SeqCst);
    }

    /// Advances the keyset walk by a bounded number of pages. A new generation starts only when the
    /// last completed one is older than `rewalk_after_secs`; old servers get a capped, non-pruning merge.
    async fn walk_step<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile, rewalk_after_secs: i64) -> Result<(), String> {
        let (s, u) = (prof.server_url.clone(), prof.user.clone());
        let mut state = self.db_task(move |db| db.walk_state(&s, &u)).await?;
        let due = now_epoch_secs() - state.completed_at >= rewalk_after_secs;
        if self.api_mode() == ApiMode::Legacy {
            return if due { self.legacy_refresh(app, prof).await } else { Ok(()) };
        }
        if state.after_id.is_none() && !due {
            return Ok(());
        }
        if state.after_id.is_none() {
            let (s, u) = (prof.server_url.clone(), prof.user.clone());
            state = self.db_task(move |db| db.begin_walk(&s, &u)).await?;
        }
        for _ in 0..WALK_PAGES_PER_TICK {
            let Some(after) = state.after_id.clone() else {
                break;
            };
            let page: SyncThreadsPage = match self
                .call_api(app, prof, "list_sync_threads", "GET", &json!({ "after_thread_id": after, "limit": WALK_PAGE_LIMIT }))
                .await
            {
                Ok(page) => page,
                Err(ApiError::Unsupported) => {
                    self.set_api_mode(ApiMode::Legacy);
                    return self.legacy_refresh(app, prof).await;
                }
                Err(e) => return Err(e.into_message()),
            };
            self.set_api_mode(ApiMode::Batched);
            let (s, u) = (prof.server_url.clone(), prof.user.clone());
            let SyncThreadsPage { threads, next_after, as_of_seq } = page;
            state = self
                .db_task(move |db| db.apply_walk_page(&s, &u, &after, &threads, next_after.as_deref(), as_of_seq))
                .await?;
        }
        if state.after_id.is_none() {
            self.emit_mailbox_updated(app, prof, Vec::new(), "full_sync").await;
        }
        Ok(())
    }

    /// Old-server fallback: merges the capped recent list without pruning anything it omits.
    async fn legacy_refresh<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile) -> Result<(), String> {
        let list: LegacyList = self
            .call_api(app, prof, "list_conversations", "GET", &json!({ "folder": "all", "limit": 200 }))
            .await
            .map_err(ApiError::into_message)?;
        let (s, u) = (prof.server_url.clone(), prof.user.clone());
        self.db_task(move |db| db.merge_legacy_rows(&s, &u, &list.conversations, list.latest_seq))
            .await?;
        self.emit_mailbox_updated(app, prof, Vec::new(), "full_sync").await;
        Ok(())
    }

    async fn emit_mailbox_updated<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile, touched: Vec<String>, reason: &str) {
        let (s, u) = (prof.server_url.clone(), prof.user.clone());
        let latest_seq = self.db_task(move |db| db.get_sync_cursor(&s, &u)).await.map(|c| c.latest_seq).unwrap_or(0);
        if !self.is_bound(prof) {
            return;
        }
        let _ = app.emit("mailclient://mailbox-updated", json!({
            "server_url": prof.server_url,
            "user": prof.user,
            "touched_threads": touched,
            "latest_seq": latest_seq,
            "reason": reason,
        }));
    }

    async fn refresh_meta<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile) -> Result<(), String> {
        let empty = json!({});
        let proposal_params = json!({ "status": "proposed" });
        let todo_params = json!({ "scope": "team", "include_closed": true });
        let (accounts, proposals, todos, imap) = tokio::join!(
            self.call_api::<Vec<Value>, R>(app, prof, "list_accounts", "GET", &empty),
            self.call_api::<Vec<Value>, R>(app, prof, "list_proposals", "GET", &proposal_params),
            self.call_api::<Vec<Value>, R>(app, prof, "list_todos", "GET", &todo_params),
            self.call_api::<Value, R>(app, prof, "list_imap_sync_configs", "GET", &empty),
        );
        // The account list alone decides what is readable, so it is committed even when the other
        // lists fail; those keep their stored value and the tick reports the error.
        let accounts = accounts.map_err(ApiError::into_message)?;
        let (proposals, todos) = (proposals.map_err(ApiError::into_message), todos.map_err(ApiError::into_message));
        let other_error = proposals.as_ref().err().or(todos.as_ref().err()).cloned();
        let (s, u, a) = (prof.server_url.clone(), prof.user.clone(), accounts.clone());
        self.db_task(move |db| {
            db.save_confirmed_meta(&s, &u, &a, proposals.ok().as_deref(), todos.ok().as_deref(), imap.ok().as_ref())
        })
        .await?;
        let changed = {
            let mut meta = self.meta.lock().map_err(|_| "Sync metadata lock poisoned.".to_string())?;
            let changed = meta.as_ref().is_none_or(|m| m.epoch != prof.epoch || m.accounts != accounts);
            *meta = Some(MetaStamp { epoch: prof.epoch, at: now_epoch_secs(), accounts });
            changed
        };
        if changed {
            self.emit_mailbox_updated(app, prof, Vec::new(), "accounts").await;
        }
        other_error.map_or(Ok(()), Err)
    }

    fn meta_due(&self, prof: &ActiveProfile) -> bool {
        self.meta.lock().ok().is_none_or(|m| {
            m.as_ref().is_none_or(|m| m.epoch != prof.epoch || now_epoch_secs() - m.at >= META_REFRESH_SECS)
        })
    }

    /// Pages `get_deltas`; each page queues its touched threads and advances the cursor in one
    /// transaction, so a crash either replays the page or has already queued its work.
    async fn poll_deltas<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile) -> Result<usize, String> {
        let mut accepted = 0usize;
        for _ in 0..DELTA_PAGES_PER_TICK {
            let (s, u) = (prof.server_url.clone(), prof.user.clone());
            let (initialized, cursor) = self
                .db_task(move |db| Ok((db.cursor_initialized(&s, &u)?, db.get_sync_cursor(&s, &u)?)))
                .await?;
            if !initialized {
                // No walk or legacy list has seeded the cursor yet; replaying all history is never useful.
                // A seeded watermark of 0 is valid: the server had no events when the walk started.
                return Ok(accepted);
            }
            // The query string carries the 32 most recent IDs (~1.4 KB) to stay under Gunicorn's
            // 4094-byte request line; the full local list dedups the rest of the overlap window.
            let query_seen = &cursor.seen_op_ids[cursor.seen_op_ids.len().saturating_sub(32)..];
            let page: DeltaPage = self
                .call_api(app, prof, "get_deltas", "GET", &json!({
                    "since_seq": cursor.latest_seq,
                    "seen_op_ids": query_seen,
                    "limit": DELTA_PAGE_LIMIT,
                }))
                .await
                .map_err(ApiError::into_message)?;

            // Dedup by op_id rather than seq_id so late commits inside the server's overlap window still apply.
            let mut seen: HashSet<&str> = cursor.seen_op_ids.iter().map(String::as_str).collect();
            let new_events: Vec<&DeltaEvent> = page
                .events
                .iter()
                .filter(|ev| ev.op_id.is_empty() || seen.insert(ev.op_id.as_str()))
                .collect();
            let mut touched: Vec<String> = Vec::new();
            for ev in &new_events {
                if !ev.thread_id.is_empty() && !touched.contains(&ev.thread_id) {
                    touched.push(ev.thread_id.clone());
                }
            }
            let refresh_proposals = new_events.iter().any(|ev| ev.event_type.contains("proposal"));
            let refresh_todos = new_events.iter().any(|ev| ev.event_type.contains("todo") || ev.event_type.contains("handoff"));
            let proposals = if refresh_proposals {
                Some(self.call_api::<Vec<Value>, R>(app, prof, "list_proposals", "GET", &json!({ "status": "proposed" })).await.map_err(ApiError::into_message)?)
            } else {
                None
            };
            let todos = if refresh_todos {
                Some(self.call_api::<Vec<Value>, R>(app, prof, "list_todos", "GET", &json!({ "scope": "team", "include_closed": true })).await.map_err(ApiError::into_message)?)
            } else {
                None
            };

            let mut seen_ids = cursor.seen_op_ids.clone();
            seen_ids.extend(new_events.iter().filter(|ev| !ev.op_id.is_empty()).map(|ev| ev.op_id.clone()));
            let next_seq = page.latest_seq.max(cursor.latest_seq);
            let (s, u, t) = (prof.server_url.clone(), prof.user.clone(), touched.clone());
            self.db_task(move |db| db.apply_delta_page(&s, &u, &t, next_seq, &seen_ids, proposals.as_deref(), todos.as_deref()))
                .await?;
            accepted += new_events.len();
            self.notify_external(app, prof, cursor.latest_seq, &new_events);
            if !new_events.is_empty() {
                self.emit_mailbox_updated(app, prof, touched, "delta_sync").await;
            }
            if !page.has_more || next_seq == cursor.latest_seq {
                break;
            }
        }
        self.emit_status(app);
        Ok(accepted)
    }

    /// Notifies only for unseen inbound messages or teammates' comments, never self-authored ones.
    fn notify_external<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile, prev_seq: i64, events: &[&DeltaEvent]) {
        if prev_seq <= 0 || !self.is_bound(prof) {
            return;
        }
        let Some(ev) = events.iter().find(|ev| {
            matches!(ev.event_type.as_str(), "message_inserted" | "inbound_message" | "comment_added")
                && !ev.actor_user.eq_ignore_ascii_case(&prof.user)
        }) else {
            return;
        };
        let title = if ev.event_type == "comment_added" { "New team note" } else { "New message" };
        let body = ev
            .payload
            .get("subject")
            .or_else(|| ev.payload.get("content"))
            .and_then(Value::as_str)
            .unwrap_or("You have an update in Frappe Mail.");
        let _ = app.notification().builder().title(title).body(body).show();
    }

    /// Drains the durable detail queue in bounded batches; old servers fall back to per-thread reads.
    async fn drain_details<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile) -> Result<(), String> {
        let mut saved: Vec<String> = Vec::new();
        let mut retry_later: Vec<String> = Vec::new();
        let result = async {
            for _ in 0..DETAIL_BATCHES_PER_TICK {
                let legacy = self.api_mode() == ApiMode::Legacy;
                let size = if legacy { LEGACY_DETAIL_BATCH } else { DETAIL_BATCH };
                let (s, u, skip) = (prof.server_url.clone(), prof.user.clone(), retry_later.clone());
                let claimed = self.db_task(move |db| db.next_detail_batch(&s, &u, size, &skip)).await?;
                if claimed.is_empty() {
                    break;
                }
                let ids: Vec<String> = claimed.iter().map(|(id, _)| id.clone()).collect();
                let batch = if legacy {
                    self.fetch_details_one_by_one(app, prof, &ids).await?
                } else {
                    match self
                        .call_api::<DetailBatch, R>(app, prof, "get_conversations_batch", "POST", &json!({
                            "thread_ids": ids,
                            "include_linked_context": false,
                        }))
                        .await
                    {
                        Ok(batch) => batch,
                        Err(ApiError::Unsupported) => {
                            self.set_api_mode(ApiMode::Legacy);
                            continue;
                        }
                        Err(e) => return Err(e.into_message()),
                    }
                };
                let (s, u) = (prof.server_url.clone(), prof.user.clone());
                let retained = self
                    .db_task(move |db| db.apply_detail_batch(&s, &u, &claimed, &batch.details, &batch.missing))
                    .await?;
                saved.extend(ids.into_iter().filter(|id| !retained.contains(id)));
                retry_later.extend(retained);
            }
            Ok(())
        }
        .await;
        if !saved.is_empty() {
            self.emit_mailbox_updated(app, prof, saved, "detail_sync").await;
        }
        result
    }

    /// Old servers answer per thread. Only a typed not-found or account-denied reply, received on a
    /// session revalidated by `call_api`, marks a thread missing; any other failure stops the batch.
    async fn fetch_details_one_by_one<R: Runtime>(&self, app: &AppHandle<R>, prof: &ActiveProfile, ids: &[String]) -> Result<DetailBatch, String> {
        let mut batch = DetailBatch { details: Vec::new(), missing: Vec::new() };
        for tid in ids {
            let params = json!({ "thread_id": tid, "include_linked_context": false });
            match self.call_api::<Value, R>(app, prof, "get_conversation", "GET", &params).await {
                Ok(detail) => batch.details.push(detail),
                Err(ApiError::Rejected(err)) if err.is_thread_gone() => batch.missing.push(tid.clone()),
                Err(e) => return Err(e.into_message()),
            }
        }
        Ok(batch)
    }

    /// Refreshes metadata and resumes the walk, starting a new generation only when the last one
    /// finished more than a few minutes ago.
    pub async fn sync_full_snapshot<R: Runtime>(&self, app: &AppHandle<R>) -> Result<Value, String> {
        let Some(prof) = self.current_profile() else {
            return Err("Not signed in.".to_string());
        };
        self.syncing.store(true, Ordering::SeqCst);
        self.emit_status(app);
        let result = async {
            let prof = self.bound_profile(app, &prof).await?;
            self.refresh_meta(app, &prof).await?;
            self.sync_with_rewalk(app, MANUAL_REWALK_AFTER_SECS).await?;
            let (s, u) = (prof.server_url.clone(), prof.user.clone());
            let (cursor, walk, queued) = self
                .db_task(move |db| Ok((db.get_sync_cursor(&s, &u)?, db.walk_state(&s, &u)?, db.detail_queue_len(&s, &u)?)))
                .await?;
            Ok(json!({
                "ok": true,
                "latestSeq": cursor.latest_seq,
                "walkComplete": walk.after_id.is_none() && walk.completed_at > 0,
                "queuedDetails": queued,
            }))
        }
        .await;
        self.syncing.store(false, Ordering::SeqCst);
        self.emit_status(app);
        result
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(u8)]
enum ApiMode {
    Unknown = 0,
    Batched = 1,
    Legacy = 2,
}

impl From<u8> for ApiMode {
    fn from(v: u8) -> Self {
        match v {
            1 => ApiMode::Batched,
            2 => ApiMode::Legacy,
            _ => ApiMode::Unknown,
        }
    }
}

enum ApiError {
    /// The server predates the endpoint.
    Unsupported,
    /// The server answered with a typed mail error envelope.
    Rejected(ReplyError),
    Failed(String),
}

impl ApiError {
    fn into_message(self) -> String {
        match self {
            ApiError::Unsupported => "Server does not support this sync operation.".to_string(),
            ApiError::Rejected(err) => err.message,
            ApiError::Failed(e) => e,
        }
    }
}

#[derive(Deserialize)]
struct Envelope<T> {
    message: Reply<T>,
}

#[derive(Deserialize)]
struct Reply<T> {
    #[serde(default)]
    ok: bool,
    data: Option<T>,
    error: Option<ReplyError>,
}

#[derive(Deserialize)]
struct ReplyError {
    #[serde(default)]
    code: String,
    #[serde(default)]
    message: String,
}

impl ReplyError {
    fn is_thread_gone(&self) -> bool {
        matches!(self.code.as_str(), "NOT_FOUND" | "ACCOUNT_ACCESS_DENIED")
    }
}

/// Frappe answers an expired or foreign session with 401/403, and a stale token with a 400
/// CSRFTokenError; all three warrant one session revalidation before the result is trusted.
fn needs_session_check(resp: &crate::http_client::DesktopHttpResponse) -> bool {
    resp.status == 401
        || resp.status == 403
        || (resp.status == 400
            && serde_json::from_str::<FrappeException>(&resp.body_text)
                .is_ok_and(|e| e.exc_type.as_deref() == Some("CSRFTokenError")))
}

#[derive(Deserialize)]
struct SyncThreadsPage {
    threads: Vec<Value>,
    next_after: Option<String>,
    as_of_seq: i64,
}

#[derive(Deserialize)]
struct DetailBatch {
    details: Vec<Value>,
    missing: Vec<String>,
}

#[derive(Deserialize)]
struct DeltaPage {
    #[serde(default)]
    events: Vec<DeltaEvent>,
    latest_seq: i64,
    #[serde(default)]
    has_more: bool,
}

#[derive(Deserialize)]
struct DeltaEvent {
    #[serde(default)]
    op_id: String,
    #[serde(default)]
    thread_id: String,
    #[serde(default)]
    event_type: String,
    #[serde(default)]
    actor_user: String,
    #[serde(default)]
    payload: Value,
}

#[derive(Deserialize)]
struct LegacyList {
    #[serde(default)]
    conversations: Vec<Value>,
    #[serde(default)]
    latest_seq: i64,
}

#[derive(Deserialize)]
struct FrappeException {
    exc_type: Option<String>,
}

/// An old server answers an unknown whitelisted method with 404, or with Frappe's own 417
/// ValidationError ("Failed to get method") instead of a mail envelope.
fn is_missing_endpoint(resp: &crate::http_client::DesktopHttpResponse) -> bool {
    resp.status == 404
        || (resp.status == 417
            && serde_json::from_str::<FrappeException>(&resp.body_text)
                .is_ok_and(|e| e.exc_type.as_deref() == Some("ValidationError")))
}

fn now_epoch_secs() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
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
            let _ = engine.sync_tick(&app).await;
        }
    });
}
