use tauri::image::Image;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Runtime};

pub const MENU_EVENT: &str = "mailclient://menu-action";

pub fn focus_main_window<R: Runtime>(app: &AppHandle<R>) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

pub fn emit_menu_action<R: Runtime>(app: &AppHandle<R>, action: &str) {
    focus_main_window(app);
    let _ = app.emit(MENU_EVENT, action);
}

pub fn build_app_menu<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    let settings = MenuItem::with_id(app, "settings", "Settings…", true, Some("CmdOrCtrl+,"))?;
    let switch_server = MenuItem::with_id(app, "switch_server", "Switch ERP Server…", true, None::<&str>)?;
    let logout = MenuItem::with_id(app, "logout", "Log Out", true, None::<&str>)?;

    let app_submenu = Submenu::with_items(
        app,
        "Frappe Mail",
        true,
        &[
            &PredefinedMenuItem::about(app, Some("About Frappe Mail"), None)?,
            &PredefinedMenuItem::separator(app)?,
            &settings,
            &switch_server,
            &logout,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::services(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::hide(app, None)?,
            &PredefinedMenuItem::hide_others(app, None)?,
            &PredefinedMenuItem::show_all(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::quit(app, None)?,
        ],
    )?;

    let compose = MenuItem::with_id(app, "compose", "New Message", true, Some("CmdOrCtrl+N"))?;
    let refresh = MenuItem::with_id(app, "refresh", "Check for New Mail", true, Some("CmdOrCtrl+R"))?;
    let close_win = MenuItem::with_id(app, "close_window", "Close Window", true, Some("CmdOrCtrl+W"))?;

    let mail_submenu = Submenu::with_items(
        app,
        "Mail",
        true,
        &[
            &compose,
            &refresh,
            &PredefinedMenuItem::separator(app)?,
            &close_win,
        ],
    )?;

    let edit_submenu = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;

    let cmd_palette = MenuItem::with_id(app, "command_palette", "Command Palette", true, Some("CmdOrCtrl+K"))?;
    let toggle_sidebar = MenuItem::with_id(app, "toggle_sidebar", "Toggle Sidebar", true, Some("CmdOrCtrl+B"))?;

    let view_submenu = Submenu::with_items(
        app,
        "View",
        true,
        &[
            &cmd_palette,
            &toggle_sidebar,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::fullscreen(app, None)?,
        ],
    )?;

    let go_inbox = MenuItem::with_id(app, "go_inbox", "Inbox", true, Some("CmdOrCtrl+1"))?;
    let go_proposals = MenuItem::with_id(app, "go_proposals", "Proposals", true, Some("CmdOrCtrl+2"))?;
    let go_todos = MenuItem::with_id(app, "go_todos", "Assigned ToDos", true, Some("CmdOrCtrl+3"))?;
    let go_snoozed = MenuItem::with_id(app, "go_snoozed", "Snoozed", true, Some("CmdOrCtrl+4"))?;
    let go_archived = MenuItem::with_id(app, "go_archived", "Archive", true, Some("CmdOrCtrl+5"))?;
    let go_trashed = MenuItem::with_id(app, "go_trashed", "Trash", true, Some("CmdOrCtrl+6"))?;
    let go_sent = MenuItem::with_id(app, "go_sent", "Sent", true, Some("CmdOrCtrl+7"))?;
    let go_junk = MenuItem::with_id(app, "go_junk", "Spam", true, Some("CmdOrCtrl+8"))?;

    let mailbox_submenu = Submenu::with_items(
        app,
        "Mailbox",
        true,
        &[
            &go_inbox,
            &go_proposals,
            &go_todos,
            &go_snoozed,
            &go_archived,
            &go_trashed,
            &go_sent,
            &go_junk,
        ],
    )?;

    let window_submenu = Submenu::with_items(
        app,
        "Window",
        true,
        &[
            &PredefinedMenuItem::minimize(app, None)?,
            &PredefinedMenuItem::maximize(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::close_window(app, None)?,
        ],
    )?;

    Menu::with_items(
        app,
        &[
            &app_submenu,
            &mail_submenu,
            &edit_submenu,
            &view_submenu,
            &mailbox_submenu,
            &window_submenu,
        ],
    )
}

pub fn handle_menu_event<R: Runtime>(app: &AppHandle<R>, id: &str) {
    match id {
        "close_window" => {
            if let Some(window) = app.get_webview_window("main") {
                #[cfg(target_os = "macos")]
                let _ = window.hide();
                #[cfg(not(target_os = "macos"))]
                let _ = window.close();
            }
        }
        "tray_open" => focus_main_window(app),
        "tray_compose" => emit_menu_action(app, "compose"),
        "tray_quit" => app.exit(0),
        "compose"
        | "settings"
        | "command_palette"
        | "toggle_sidebar"
        | "refresh"
        | "go_inbox"
        | "go_proposals"
        | "go_todos"
        | "go_snoozed"
        | "go_archived"
        | "go_trashed"
        | "go_sent"
        | "go_junk"
        | "switch_server"
        | "logout" => emit_menu_action(app, id),
        _ => {}
    }
}

pub fn setup_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let tray_open = MenuItem::with_id(app, "tray_open", "Open Frappe Mail", true, None::<&str>)?;
    let tray_compose = MenuItem::with_id(app, "tray_compose", "New Message", true, None::<&str>)?;
    let tray_quit = MenuItem::with_id(app, "tray_quit", "Quit Frappe Mail", true, None::<&str>)?;

    let tray_menu = Menu::with_items(
        app,
        &[
            &tray_open,
            &tray_compose,
            &PredefinedMenuItem::separator(app)?,
            &tray_quit,
        ],
    )?;

    let tray_icon = Image::from_bytes(include_bytes!("../icons/tray-template.png"))?;

    let builder = TrayIconBuilder::with_id("main-tray")
        .tooltip("Frappe Mail")
        .menu(&tray_menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| handle_menu_event(app, event.id().as_ref()))
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                focus_main_window(tray.app_handle());
            }
        });

    #[cfg(target_os = "macos")]
    let builder = builder.icon_templated(tray_icon);
    #[cfg(not(target_os = "macos"))]
    let builder = builder.icon(tray_icon);

    builder.build(app)?;
    Ok(())
}
