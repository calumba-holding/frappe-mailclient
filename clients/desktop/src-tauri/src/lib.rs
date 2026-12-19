#[cfg(desktop)]
mod agent_server;
mod config;
mod http_client;
#[cfg(desktop)]
mod menu;
mod offline_db;
mod realtime;
mod sync_engine;

#[cfg(desktop)]
use agent_server::{start_agent_server, AgentBridgeState, AgentRpcReply};
use config::{
    forget_last_profile, load_last_profile, load_server_config, save_last_profile, save_server_url, LastProfile,
    ServerConfig,
};
use http_client::{DesktopHttpRequest, DesktopHttpResponse, FrappeHttpClient};
use offline_db::{
    ConversationPage, ConversationQuery, OfflineDb, OfflineSnapshotInput, OfflineSnapshotOutput,
    OutboxOpInput, OutboxOpRecord, PageCursor,
};
use serde_json::Value;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use sync_engine::{start_background_sync_loop, FlushOutcome, SyncEngine, SyncStatusSnapshot};
use tauri::{
    webview::NewWindowResponse, AppHandle, Emitter, Manager, RunEvent, State,
    WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;

pub struct AppState {
    config_dir: PathBuf,
    http: Arc<FrappeHttpClient>,
    offline_db: Arc<OfflineDb>,
    sync_engine: Arc<SyncEngine>,
    pending_mailto: Mutex<Option<String>>,
    realtime: realtime::Realtime,
    #[cfg(desktop)]
    agent_bridge: Arc<AgentBridgeState>,
}

#[tauri::command]
fn get_server_config(state: State<'_, AppState>) -> ServerConfig {
    load_server_config(&state.config_dir)
}

#[tauri::command]
async fn set_server_url(url: String, state: State<'_, AppState>) -> Result<ServerConfig, String> {
    state.realtime.clear();
    let config_dir = state.config_dir.clone();
    let http = state.http.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let cfg = save_server_url(&config_dir, &url)?;
        http.set_allowed_origin(&cfg.server_url)?;
        Ok(cfg)
    })
    .await
    .map_err(|e| format!("Server config task failed: {e}"))?
}

#[tauri::command]
async fn set_active_profile(
    server_url: String,
    user: String,
    csrf_token: String,
    state: State<'_, AppState>,
) -> Result<u64, String> {
    let config_dir = state.config_dir.clone();
    state.realtime.retain_profile(&server_url, &user);
    let sync = state.sync_engine.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let normalized = config::normalize_server_url(&server_url)?;
        let saved = load_server_config(&config_dir);
        if !saved.server_url.is_empty() && !saved.server_url.eq_ignore_ascii_case(&normalized) {
            return Err(format!(
                "Profile server '{normalized}' does not match configured server '{}'.",
                saved.server_url
            ));
        }
        let epoch = sync.set_active_profile(normalized.clone(), user.clone(), csrf_token)?;
        save_last_profile(&config_dir, &LastProfile { server_url: normalized, user })?;
        Ok(epoch)
    })
    .await
    .map_err(|e| format!("Profile task failed: {e}"))?
}

#[tauri::command]
fn clear_active_profile(state: State<'_, AppState>) {
    state.realtime.clear();
    state.sync_engine.clear_active_profile();
}

#[tauri::command]
async fn clear_session_cookies(
    origin: Option<String>,
    state: State<'_, AppState>,
) -> Result<(), String> {
    state.realtime.clear();
    let http = state.http.clone();
    tauri::async_runtime::spawn_blocking(move || {
        http.clear_cookies(origin.as_deref());
    })
    .await
    .map_err(|e| format!("Cookie clear task failed: {e}"))?;
    Ok(())
}

#[tauri::command]
fn realtime_update(
    server_url: String,
    user: String,
    sitename: String,
    thread_id: Option<String>,
    typing: bool,
    session_id: String,
    state: State<'_, AppState>,
) -> Result<(), String> {
    state.realtime.update(server_url, user, sitename, thread_id, session_id, typing)
}

#[tauri::command]
async fn frappe_http_request(
    request: DesktopHttpRequest,
    state: State<'_, AppState>,
) -> Result<DesktopHttpResponse, String> {
    state.http.send_human_ui(request).await
}

#[tauri::command]
async fn get_sync_status(state: State<'_, AppState>) -> Result<SyncStatusSnapshot, String> {
    let sync = state.sync_engine.clone();
    tauri::async_runtime::spawn_blocking(move || sync.status_snapshot())
        .await
        .map_err(|e| format!("Sync status task failed: {e}"))
}

#[tauri::command]
async fn offline_retry_conflicts(
    server_url: String,
    user: String,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<usize, String> {
    let db = state.offline_db.clone();
    let count = tauri::async_runtime::spawn_blocking(move || db.retry_conflict_ops(&server_url, &user))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))??;
    state.sync_engine.emit_status(&app);
    Ok(count)
}

#[tauri::command]
async fn offline_discard_conflicts(
    server_url: String,
    user: String,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<usize, String> {
    let db = state.offline_db.clone();
    let count =
        tauri::async_runtime::spawn_blocking(move || db.discard_conflict_ops(&server_url, &user))
            .await
            .map_err(|e| format!("SQLite task failed: {e}"))??;
    state.sync_engine.emit_status(&app);
    Ok(count)
}

#[tauri::command]
async fn trigger_sync_outbox(
    ignore_backoff: Option<bool>,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<FlushOutcome, String> {
    Ok(state
        .sync_engine
        .flush_outbox(&app, ignore_backoff.unwrap_or(true))
        .await)
}

#[tauri::command]
async fn trigger_full_sync(app: AppHandle, state: State<'_, AppState>) -> Result<Value, String> {
    state.sync_engine.sync_full_snapshot(&app).await
}

#[tauri::command]
async fn offline_load_snapshot(
    server_url: String,
    user: Option<String>,
    state: State<'_, AppState>,
) -> Result<Option<OfflineSnapshotOutput>, String> {
    let db = state.offline_db.clone();
    let config_dir = state.config_dir.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let user = match user.filter(|u| !u.trim().is_empty()) {
            Some(user) => user,
            None => {
                let normalized = config::normalize_server_url(&server_url)?;
                match load_last_profile(&config_dir) {
                    Some(last) if last.server_url.eq_ignore_ascii_case(&normalized) => last.user,
                    _ => return Ok(None),
                }
            }
        };
        db.load_snapshot(&server_url, Some(&user))
    })
    .await
        .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_save_snapshot(
    server_url: String,
    user: String,
    snapshot: OfflineSnapshotInput,
    state: State<'_, AppState>,
) -> Result<(), String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || db.save_snapshot(&server_url, &user, snapshot))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_save_detail(
    server_url: String,
    user: String,
    thread_id: String,
    detail: Value,
    body_text: String,
    state: State<'_, AppState>,
) -> Result<(), String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || {
        db.save_detail(&server_url, &user, &thread_id, &detail, &body_text)
    })
    .await
    .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_merge_saved_draft(
    server_url: String,
    user: String,
    thread_id: String,
    draft: Value,
    state: State<'_, AppState>,
) -> Result<Option<Value>, String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || {
        db.merge_saved_draft(&server_url, &user, &thread_id, &draft)
    })
    .await
    .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_get_detail(
    server_url: String,
    user: String,
    thread_id: String,
    state: State<'_, AppState>,
) -> Result<Option<Value>, String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || db.get_detail(&server_url, &user, &thread_id))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_search(
    server_url: String,
    user: String,
    query: String,
    limit: Option<usize>,
    state: State<'_, AppState>,
) -> Result<Vec<String>, String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || {
        db.search_fts(&server_url, &user, &query, limit.unwrap_or(50))
    })
    .await
    .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[derive(serde::Serialize)]
struct OfflineSearchRows {
    thread_ids: Vec<String>,
    rows: Vec<Value>,
}

#[tauri::command]
async fn offline_search_rows(
    server_url: String,
    user: String,
    query: String,
    limit: Option<usize>,
    state: State<'_, AppState>,
) -> Result<OfflineSearchRows, String> {
    let db = state.offline_db.clone();
    let (thread_ids, rows) = tauri::async_runtime::spawn_blocking(move || {
        db.search_fts_rows(&server_url, &user, &query, limit.unwrap_or(50))
    })
    .await
    .map_err(|e| format!("SQLite task failed: {e}"))??;
    Ok(OfflineSearchRows { thread_ids, rows })
}

#[allow(clippy::too_many_arguments)]
#[tauri::command]
async fn offline_query_conversations(
    server_url: String,
    user: String,
    folder: Option<String>,
    email_account: Option<String>,
    query: Option<String>,
    unread_only: Option<bool>,
    before: Option<PageCursor>,
    limit: Option<usize>,
    state: State<'_, AppState>,
) -> Result<ConversationPage, String> {
    let db = state.offline_db.clone();
    let q = ConversationQuery {
        folder,
        email_account,
        query,
        unread_only: unread_only.unwrap_or(false),
        before,
        limit: limit.unwrap_or(100),
    };
    tauri::async_runtime::spawn_blocking(move || db.query_conversations(&server_url, &user, &q))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_enqueue_op(
    server_url: String,
    user: String,
    op: OutboxOpInput,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<usize, String> {
    let db = state.offline_db.clone();
    let count = tauri::async_runtime::spawn_blocking(move || db.enqueue_op(&server_url, &user, op))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))??;
    state.sync_engine.emit_status(&app);
    Ok(count)
}

#[tauri::command]
async fn offline_list_outbox(
    server_url: String,
    user: String,
    state: State<'_, AppState>,
) -> Result<Vec<OutboxOpRecord>, String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || db.list_outbox(&server_url, &user))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))?
}

#[tauri::command]
async fn offline_remove_outbox_op(
    op_id: String,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<(), String> {
    let db = state.offline_db.clone();
    tauri::async_runtime::spawn_blocking(move || db.remove_outbox_op(&op_id))
        .await
        .map_err(|e| format!("SQLite task failed: {e}"))??;
    state.sync_engine.emit_status(&app);
    Ok(())
}

#[tauri::command]
async fn offline_clear_scope(
    server_url: String,
    user: String,
    preserve_outbox: Option<bool>,
    state: State<'_, AppState>,
) -> Result<(), String> {
    let config_dir = state.config_dir.clone();
    state
        .sync_engine
        .clear_scope(&server_url, &user, preserve_outbox.unwrap_or(false))
        .await?;
    let last = load_last_profile(&config_dir);
    let normalized = config::normalize_server_url(&server_url)?;
    if last.is_some_and(|l| l.server_url.eq_ignore_ascii_case(&normalized) && l.user == user) {
        forget_last_profile(&config_dir);
    }
    Ok(())
}

#[cfg(desktop)]
#[tauri::command]
fn set_webview_ready(ready: bool, state: State<'_, AppState>) {
    state.agent_bridge.mark_webview_ready(ready);
}

#[cfg(desktop)]
#[tauri::command]
fn agent_rpc_reply(reply: AgentRpcReply, state: State<'_, AppState>) {
    state.agent_bridge.resolve_reply(reply);
}

#[tauri::command]
fn set_unread_badge(count: u32, app: AppHandle) -> Result<(), String> {
    if let Some(window) = app.get_webview_window("main") {
        let label = if count == 0 {
            None
        } else if count > 99 {
            Some("99+".to_string())
        } else {
            Some(count.to_string())
        };
        #[cfg(target_os = "macos")]
        {
            let _ = window.set_badge_label(label);
        }
        #[cfg(not(target_os = "macos"))]
        {
            let _ = label;
            let badge_val = if count == 0 {
                None
            } else {
                Some(i64::from(count))
            };
            let _ = window.set_badge_count(badge_val);
        }
    }
    #[cfg(desktop)]
    if let Some(tray) = app.tray_by_id("main-tray") {
        let tip = if count > 0 {
            format!("Frappe Mail ({count} unread)")
        } else {
            "Frappe Mail".to_string()
        };
        let _ = tray.set_tooltip(Some(tip));
    }
    Ok(())
}

#[tauri::command]
fn send_native_notification(title: String, body: String, app: AppHandle) -> Result<(), String> {
    app.notification()
        .builder()
        .title(&title)
        .body(&body)
        .show()
        .map_err(|e| format!("Failed to display notification: {e}"))
}

#[tauri::command]
fn open_external_url(url: String, app: AppHandle) -> Result<(), String> {
    let parsed = url::Url::parse(&url).map_err(|e| format!("Invalid external URL: {e}"))?;
    if parsed.scheme() != "http" && parsed.scheme() != "https" && parsed.scheme() != "mailto" {
        return Err("Blocked unsupported external URL scheme.".to_string());
    }
    app.opener()
        .open_url(parsed.as_str(), None::<&str>)
        .map_err(|e| format!("Failed to open URL: {e}"))
}

#[tauri::command]
fn take_pending_mailto(state: State<'_, AppState>) -> Option<String> {
    state.pending_mailto.lock().ok()?.take()
}

fn dispatch_mailto(app: &AppHandle, raw_uri: String) {
    if let Some(state) = app.try_state::<AppState>() {
        if let Ok(mut pending) = state.pending_mailto.lock() {
            *pending = Some(raw_uri.clone());
        }
    }
    #[cfg(desktop)]
    menu::focus_main_window(app);
    let _ = app.emit("mailclient://mailto", raw_uri);
}

fn is_allowed_webview_navigation(url: &url::Url) -> bool {
    let scheme = url.scheme();
    if scheme.eq_ignore_ascii_case("tauri")
        || scheme.eq_ignore_ascii_case("about")
        || scheme.eq_ignore_ascii_case("blob")
    {
        return true;
    }
    #[cfg(debug_assertions)]
    if scheme.eq_ignore_ascii_case("http") {
        if let Some(host) = url.host_str() {
            if host.eq_ignore_ascii_case("localhost") || host == "127.0.0.1" {
                return true;
            }
        }
    }
    false
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let nav_guard = tauri::plugin::Builder::<tauri::Wry>::new("mailclient-nav-guard")
        .on_navigation(|_webview, url| is_allowed_webview_navigation(url))
        .build();

    let builder = tauri::Builder::default()
        .plugin(nav_guard)
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .setup(|app| {
            let config_dir = app
                .path()
                .app_config_dir()
                .map_err(|e| format!("Failed to resolve app config dir: {e}"))?;
            let saved_cfg = load_server_config(&config_dir);
            let initial_origin = (!saved_cfg.server_url.is_empty()).then_some(saved_cfg.server_url);

            let http = Arc::new(FrappeHttpClient::new(config_dir.clone(), initial_origin)?);
            let offline_db = Arc::new(OfflineDb::open(&config_dir)?);
            let sync_engine = Arc::new(SyncEngine::new(http.clone(), offline_db.clone()));
            start_background_sync_loop(app.handle().clone(), sync_engine.clone());

            let initial_mailto = std::env::args()
                .skip(1)
                .find(|arg| arg.to_ascii_lowercase().starts_with("mailto:"));

            #[cfg(desktop)]
            let agent_bridge = {
                let bridge = Arc::new(AgentBridgeState::new(
                    &config_dir,
                    http.clone(),
                    offline_db.clone(),
                    sync_engine.clone(),
                ));
                start_agent_server(app.handle().clone(), bridge.clone());
                bridge
            };

            let (realtime, updates) = realtime::Realtime::new();
            let profiles = sync_engine.clone();
            let sessions = http.clone();
            let events = app.handle().clone();
            tauri::async_runtime::spawn(realtime::run(
                updates,
                move |site| {
                    let profile = profiles.current_profile()?;
                    if profile.server_url != site.server || profile.user != site.user {
                        return None;
                    }
                    sessions.realtime_cookie(&profile.server_url)
                },
                move |event| {
                    let _ = events.emit_to("main", "mailclient://realtime", event);
                },
            ));

            app.manage(AppState {
                realtime,
                config_dir,
                http,
                offline_db,
                sync_engine,
                pending_mailto: Mutex::new(initial_mailto),
                #[cfg(desktop)]
                agent_bridge,
            });

            #[cfg(desktop)]
            {
                if let Some(win_cfg) = app.config().app.windows.first().cloned() {
                    let handle_for_links = app.handle().clone();
                    let _ = WebviewWindowBuilder::from_config(app.handle(), &win_cfg)?
                        .on_new_window(move |url, _features| {
                            if url.scheme().eq_ignore_ascii_case("mailto") {
                                dispatch_mailto(&handle_for_links, url.to_string());
                            } else if url.scheme().eq_ignore_ascii_case("http")
                                || url.scheme().eq_ignore_ascii_case("https")
                            {
                                let _ = handle_for_links
                                    .opener()
                                    .open_url(url.as_str(), None::<&str>);
                            }
                            NewWindowResponse::Deny
                        })
                        .build()?;
                }
                let app_menu = menu::build_app_menu(app.handle())?;
                app.set_menu(app_menu)?;
                app.on_menu_event(|handle, event| {
                    menu::handle_menu_event(handle, event.id().as_ref());
                });
                menu::setup_tray(app.handle())?;
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                #[cfg(target_os = "macos")]
                {
                    api.prevent_close();
                    let _ = window.hide();
                }
                #[cfg(not(target_os = "macos"))]
                {
                    let _ = (api, window);
                }
            }
        });

    #[cfg(desktop)]
    let builder = builder.invoke_handler(tauri::generate_handler![
        get_server_config,
        set_server_url,
        set_active_profile,
        clear_active_profile,
        clear_session_cookies,
        frappe_http_request,
        realtime_update,
        get_sync_status,
        trigger_sync_outbox,
        trigger_full_sync,
        offline_load_snapshot,
        offline_save_snapshot,
        offline_save_detail,
        offline_get_detail,
        offline_merge_saved_draft,
        offline_search,
        offline_search_rows,
        offline_query_conversations,
        offline_enqueue_op,
        offline_list_outbox,
        offline_remove_outbox_op,
        offline_retry_conflicts,
        offline_discard_conflicts,
        offline_clear_scope,
        set_webview_ready,
        agent_rpc_reply,
        set_unread_badge,
        send_native_notification,
        open_external_url,
        take_pending_mailto,
    ]);

    #[cfg(not(desktop))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        get_server_config,
        set_server_url,
        set_active_profile,
        clear_active_profile,
        clear_session_cookies,
        frappe_http_request,
        realtime_update,
        get_sync_status,
        trigger_sync_outbox,
        trigger_full_sync,
        offline_load_snapshot,
        offline_save_snapshot,
        offline_save_detail,
        offline_get_detail,
        offline_merge_saved_draft,
        offline_search,
        offline_search_rows,
        offline_query_conversations,
        offline_enqueue_op,
        offline_list_outbox,
        offline_remove_outbox_op,
        offline_retry_conflicts,
        offline_discard_conflicts,
        offline_clear_scope,
        set_unread_badge,
        send_native_notification,
        open_external_url,
        take_pending_mailto,
    ]);

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building Frappe Mail desktop application");

    app.run(|app_handle, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen {
            has_visible_windows,
            ..
        } => {
            if !has_visible_windows {
                menu::focus_main_window(app_handle);
            }
        }
        #[cfg(any(target_os = "macos", target_os = "ios"))]
        RunEvent::Opened { urls } => {
            for url in urls {
                if url.scheme().eq_ignore_ascii_case("mailto") {
                    dispatch_mailto(app_handle, url.to_string());
                }
            }
        }
        #[cfg(desktop)]
        RunEvent::Exit => {
            if let Some(state) = app_handle.try_state::<AppState>() {
                state.agent_bridge.cleanup_discovery_file();
            }
        }
        _ => {}
    });
}
