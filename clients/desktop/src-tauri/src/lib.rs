mod config;
mod http_client;
mod menu;

use config::{load_server_config, save_server_url, ServerConfig};
use http_client::{DesktopHttpRequest, DesktopHttpResponse, FrappeHttpClient};
use std::path::PathBuf;
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WindowEvent};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;

pub struct AppState {
    config_dir: PathBuf,
    http: FrappeHttpClient,
    pending_mailto: Mutex<Option<String>>,
}

#[tauri::command]
fn get_server_config(state: State<'_, AppState>) -> ServerConfig {
    load_server_config(&state.config_dir)
}

#[tauri::command]
fn set_server_url(url: String, state: State<'_, AppState>) -> Result<ServerConfig, String> {
    save_server_url(&state.config_dir, &url)
}

#[tauri::command]
fn clear_session_cookies(state: State<'_, AppState>) {
    state.http.clear_cookies();
}

#[tauri::command]
async fn frappe_http_request(
    request: DesktopHttpRequest,
    state: State<'_, AppState>,
) -> Result<DesktopHttpResponse, String> {
    state.http.send(request).await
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
            let badge_val = if count == 0 { None } else { Some(i64::from(count)) };
            let _ = window.set_badge_count(badge_val);
        }
    }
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
fn send_native_notification(
    title: String,
    body: String,
    thread_id: Option<String>,
    app: AppHandle,
) -> Result<(), String> {
    let _ = thread_id;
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
    menu::focus_main_window(app);
    let _ = app.emit("mailclient://mailto", raw_uri);
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .setup(|app| {
            let config_dir = app
                .path()
                .app_config_dir()
                .map_err(|e| format!("Failed to resolve app config dir: {e}"))?;
            let http = FrappeHttpClient::new(config_dir.clone())?;
            let initial_mailto = std::env::args()
                .skip(1)
                .find(|arg| arg.to_ascii_lowercase().starts_with("mailto:"));

            app.manage(AppState {
                config_dir,
                http,
                pending_mailto: Mutex::new(initial_mailto),
            });

            let app_menu = menu::build_app_menu(app.handle())?;
            app.set_menu(app_menu)?;
            app.on_menu_event(|handle, event| {
                menu::handle_menu_event(handle, event.id().as_ref());
            });

            menu::setup_tray(app.handle())?;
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
        })
        .invoke_handler(tauri::generate_handler![
            get_server_config,
            set_server_url,
            clear_session_cookies,
            frappe_http_request,
            set_unread_badge,
            send_native_notification,
            open_external_url,
            take_pending_mailto,
        ])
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
        _ => {}
    });
}
