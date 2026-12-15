use crate::config::write_private_file;
use crate::http_client::FrappeHttpClient;
use crate::menu;
use crate::offline_db::{decode_html_to_plain_text, ConversationQuery, OfflineDb, OutboxOpInput};
use crate::sync_engine::SyncEngine;
use bytes::Bytes;
use http_body_util::{BodyExt, Full, Limited};
use hyper::body::Incoming;
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{HeaderMap, Method, Request, Response, StatusCode};
use hyper_util::rt::{TokioIo, TokioTimer};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::convert::Infallible;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, Runtime};
use tokio::net::TcpListener;
use tokio::sync::oneshot;

pub const AGENT_RPC_EVENT: &str = "mailclient://agent-rpc";
const DEFAULT_AGENT_PORT: u16 = 18421;
const MCP_PROTOCOL_VERSION: &str = "2025-11-25";
const MAX_HTTP_BODY_BYTES: usize = 2 * 1024 * 1024;
const UI_RPC_TIMEOUT_SECS: u64 = 10;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentBridgeDiscovery {
    pub url: String,
    pub health_url: String,
    pub token: String,
    pub pid: u32,
    pub protocol_version: String,
}

#[derive(Debug, Clone, Serialize)]
struct WebviewRpcEnvelope {
    id: String,
    method: String,
    params: Value,
}

#[derive(Debug, Clone, Deserialize)]
pub struct AgentRpcReply {
    pub id: String,
    pub ok: bool,
    pub result: Option<Value>,
    pub error: Option<String>,
}

pub struct AgentBridgeState {
    http: Arc<FrappeHttpClient>,
    db: Arc<OfflineDb>,
    sync: Arc<SyncEngine>,
    pending: Mutex<HashMap<String, oneshot::Sender<AgentRpcReply>>>,
    next_id: AtomicU64,
    webview_ready: AtomicBool,
    discovery_path: PathBuf,
    bound_port: Mutex<Option<u16>>,
}

impl AgentBridgeState {
    pub fn new(
        config_dir: &Path,
        http: Arc<FrappeHttpClient>,
        db: Arc<OfflineDb>,
        sync: Arc<SyncEngine>,
    ) -> Self {
        Self {
            http,
            db,
            sync,
            pending: Mutex::new(HashMap::new()),
            next_id: AtomicU64::new(1),
            webview_ready: AtomicBool::new(false),
            discovery_path: config_dir.join("agent-bridge.json"),
            bound_port: Mutex::new(None),
        }
    }

    pub fn mark_webview_ready(&self, ready: bool) {
        self.webview_ready.store(ready, Ordering::SeqCst);
    }

    pub fn is_webview_ready(&self) -> bool {
        self.webview_ready.load(Ordering::SeqCst)
    }

    pub fn resolve_reply(&self, reply: AgentRpcReply) {
        if let Ok(mut guard) = self.pending.lock() {
            if let Some(tx) = guard.remove(&reply.id) {
                let _ = tx.send(reply);
            }
        }
    }

    pub fn cleanup_discovery_file(&self) {
        // Only remove agent-bridge.json if it still belongs to this process (avoid clobbering another instance).
        if let Ok(raw) = fs::read_to_string(&self.discovery_path) {
            if let Ok(info) = serde_json::from_str::<AgentBridgeDiscovery>(&raw) {
                if info.pid != std::process::id() {
                    return;
                }
            }
        }
        let _ = fs::remove_file(&self.discovery_path);
    }

    fn write_discovery(&self, info: &AgentBridgeDiscovery) {
        if let Ok(json_str) = serde_json::to_string_pretty(info) {
            let _ = write_private_file(&self.discovery_path, json_str.as_bytes());
        }
    }

    async fn call_webview<R: Runtime>(
        &self,
        app: &AppHandle<R>,
        method: &str,
        params: Value,
    ) -> Result<Value, String> {
        if !self.is_webview_ready() {
            return Err("Frappe Mail UI webview is not ready yet.".to_string());
        }
        let window = app
            .get_webview_window("main")
            .ok_or_else(|| "Main Frappe Mail window is not available.".to_string())?;

        let req_id = format!("rpc_{}", self.next_id.fetch_add(1, Ordering::Relaxed));
        let (tx, rx) = oneshot::channel::<AgentRpcReply>();
        {
            let mut guard = self
                .pending
                .lock()
                .map_err(|_| "Agent bridge lock poisoned.".to_string())?;
            guard.insert(req_id.clone(), tx);
        }

        let envelope = WebviewRpcEnvelope {
            id: req_id.clone(),
            method: method.to_string(),
            params,
        };
        if let Err(err) = window.emit(AGENT_RPC_EVENT, envelope) {
            if let Ok(mut guard) = self.pending.lock() {
                guard.remove(&req_id);
            }
            return Err(format!("Failed to dispatch UI RPC: {err}"));
        }

        match tokio::time::timeout(Duration::from_secs(UI_RPC_TIMEOUT_SECS), rx).await {
            Ok(Ok(reply)) => {
                if reply.ok {
                    Ok(reply.result.unwrap_or(Value::Null))
                } else {
                    Err(reply
                        .error
                        .unwrap_or_else(|| "UI tool execution failed.".to_string()))
                }
            }
            Ok(Err(_)) => Err("UI RPC channel closed before reply.".to_string()),
            Err(_) => {
                if let Ok(mut guard) = self.pending.lock() {
                    guard.remove(&req_id);
                }
                Err(format!(
                    "Timed out after {UI_RPC_TIMEOUT_SECS}s waiting for Frappe Mail UI."
                ))
            }
        }
    }
}

/// Fail-closed OS CSPRNG token generator (never falls back to weak timestamps or PIDs).
fn generate_secure_token() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::getrandom(&mut bytes)
        .map_err(|e| format!("OS CSPRNG unavailable for MCP token generation: {e}"))?;
    let mut out = String::with_capacity(64);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    Ok(out)
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for (&x, &y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn is_valid_loopback_host_header(headers: &HeaderMap, port: u16) -> bool {
    let Some(host_val) = headers.get("host").and_then(|v| v.to_str().ok()) else {
        return false;
    };
    let lower = host_val.trim().to_ascii_lowercase();
    lower == format!("127.0.0.1:{port}")
        || lower == format!("localhost:{port}")
        || lower == "127.0.0.1"
        || lower == "localhost"
}

#[derive(Debug, PartialEq, Eq)]
enum AuthCheck {
    Ok,
    ForbiddenHostOrOrigin,
    UnauthorizedToken,
}

fn check_request_auth(headers: &HeaderMap, expected_token: &str, port: u16) -> AuthCheck {
    // Reject requests carrying browser Origin headers or non-loopback Host headers (DNS rebinding defense).
    if headers.contains_key("origin") || !is_valid_loopback_host_header(headers, port) {
        return AuthCheck::ForbiddenHostOrOrigin;
    }
    if let Some(auth) = headers.get("authorization").and_then(|v| v.to_str().ok()) {
        if let Some(bearer) = auth
            .strip_prefix("Bearer ")
            .or_else(|| auth.strip_prefix("bearer "))
        {
            return if constant_time_eq(bearer.trim(), expected_token) {
                AuthCheck::Ok
            } else {
                AuthCheck::UnauthorizedToken
            };
        }
    }
    if let Some(alt) = headers.get("x-agent-token").and_then(|v| v.to_str().ok()) {
        return if constant_time_eq(alt.trim(), expected_token) {
            AuthCheck::Ok
        } else {
            AuthCheck::UnauthorizedToken
        };
    }
    AuthCheck::UnauthorizedToken
}

fn is_supported_protocol_version(headers: &HeaderMap) -> bool {
    let Some(raw) = headers
        .get("mcp-protocol-version")
        .and_then(|v| v.to_str().ok())
    else {
        return true;
    };
    matches!(
        raw.trim(),
        "2025-11-25" | "2025-06-18" | "2025-03-26" | "2024-11-05"
    )
}

fn preferred_port() -> u16 {
    std::env::var("FRAPPE_MAIL_AGENT_PORT")
        .ok()
        .and_then(|v| v.parse::<u16>().ok())
        .unwrap_or(DEFAULT_AGENT_PORT)
}

fn is_agent_bridge_disabled() -> bool {
    std::env::var("FRAPPE_MAIL_DISABLE_AGENT_BRIDGE")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false)
}

pub fn start_agent_server<R: Runtime + 'static>(
    app: AppHandle<R>,
    state: Arc<AgentBridgeState>,
) {
    if is_agent_bridge_disabled() {
        return;
    }
    tauri::async_runtime::spawn(async move {
        let Ok(token) = generate_secure_token() else {
            return;
        };
        let port = preferred_port();
        let listener = match TcpListener::bind(("127.0.0.1", port)).await {
            Ok(l) => l,
            Err(_) => match TcpListener::bind(("127.0.0.1", 0)).await {
                Ok(l) => l,
                Err(_) => return,
            },
        };
        let Ok(local_addr) = listener.local_addr() else {
            return;
        };
        let actual_port = local_addr.port();
        if let Ok(mut guard) = state.bound_port.lock() {
            *guard = Some(actual_port);
        }
        let discovery = AgentBridgeDiscovery {
            url: format!("http://127.0.0.1:{actual_port}/mcp"),
            health_url: format!("http://127.0.0.1:{actual_port}/health"),
            token: token.clone(),
            pid: std::process::id(),
            protocol_version: MCP_PROTOCOL_VERSION.to_string(),
        };
        state.write_discovery(&discovery);

        loop {
            let Ok((stream, _peer)) = listener.accept().await else {
                continue;
            };
            let io = TokioIo::new(stream);
            let app_clone = app.clone();
            let state_clone = state.clone();
            let token_clone = token.clone();
            tauri::async_runtime::spawn(async move {
                let svc = service_fn(move |req: Request<Incoming>| {
                    let app_inner = app_clone.clone();
                    let state_inner = state_clone.clone();
                    let token_inner = token_clone.clone();
                    async move {
                        Ok::<_, Infallible>(
                            handle_http_request(req, app_inner, state_inner, token_inner, actual_port)
                                .await,
                        )
                    }
                });
                let _ = build_http1_server()
                    .serve_connection(io, svc)
                    .await;
            });
        }
    });
}

fn build_http1_server() -> http1::Builder {
    let mut builder = http1::Builder::new();
    builder
        .timer(TokioTimer::new())
        .header_read_timeout(Duration::from_secs(5));
    builder
}

fn json_response(status: StatusCode, payload: &Value) -> Response<Full<Bytes>> {
    let body = serde_json::to_vec(payload).unwrap_or_else(|_| b"{}".to_vec());
    Response::builder()
        .status(status)
        .header("content-type", "application/json")
        .header("cache-control", "no-store")
        .body(Full::new(Bytes::from(body)))
        .unwrap_or_else(|_| Response::new(Full::new(Bytes::new())))
}

fn empty_response(status: StatusCode) -> Response<Full<Bytes>> {
    Response::builder()
        .status(status)
        .header("cache-control", "no-store")
        .body(Full::new(Bytes::new()))
        .unwrap_or_else(|_| Response::new(Full::new(Bytes::new())))
}

async fn handle_http_request<R: Runtime>(
    req: Request<Incoming>,
    app: AppHandle<R>,
    state: Arc<AgentBridgeState>,
    expected_token: String,
    port: u16,
) -> Response<Full<Bytes>> {
    let method = req.method().clone();
    let path = req.uri().path().to_string();

    match check_request_auth(req.headers(), &expected_token, port) {
        AuthCheck::ForbiddenHostOrOrigin => {
            return json_response(
                StatusCode::FORBIDDEN,
                &json!({ "error": "Forbidden Origin or non-loopback Host header." }),
            );
        }
        AuthCheck::UnauthorizedToken => {
            return json_response(
                StatusCode::UNAUTHORIZED,
                &json!({ "error": "Missing or invalid local agent bearer token." }),
            );
        }
        AuthCheck::Ok => {}
    }

    if !is_supported_protocol_version(req.headers()) {
        return json_response(
            StatusCode::BAD_REQUEST,
            &json!({ "error": "Unsupported MCP-Protocol-Version header." }),
        );
    }

    if method == Method::GET && path == "/health" {
        let sync = state.sync.status_snapshot();
        return json_response(
            StatusCode::OK,
            &json!({
                "ok": true,
                "app": "frappe-mail-desktop",
                "version": env!("CARGO_PKG_VERSION"),
                "pid": std::process::id(),
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "webviewReady": state.is_webview_ready(),
                "authenticated": sync.authenticated,
                "isOffline": sync.is_offline,
                "pendingSyncCount": sync.pending_outbox_count,
                "conflictCount": sync.conflict_outbox_count,
            }),
        );
    }

    if method == Method::GET && path == "/mcp" {
        // MCP Streamable HTTP 2025-11-25: return 405 when SSE stream is not offered.
        return Response::builder()
            .status(StatusCode::METHOD_NOT_ALLOWED)
            .header("allow", "POST")
            .body(Full::new(Bytes::new()))
            .unwrap_or_else(|_| empty_response(StatusCode::METHOD_NOT_ALLOWED));
    }

    if method == Method::POST && path == "/mcp" {
        let collected = match Limited::new(req.into_body(), MAX_HTTP_BODY_BYTES).collect().await {
            Ok(c) => c.to_bytes(),
            Err(_) => {
                return json_response(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    &json!({
                        "jsonrpc": "2.0",
                        "id": Value::Null,
                        "error": { "code": -32600, "message": "Request body exceeds 2 MiB limit." },
                    }),
                );
            }
        };

        let body: Value = match serde_json::from_slice(&collected) {
            Ok(v) => v,
            Err(_) => {
                return json_response(
                    StatusCode::BAD_REQUEST,
                    &json!({
                        "jsonrpc": "2.0",
                        "id": Value::Null,
                        "error": { "code": -32700, "message": "Invalid JSON payload." },
                    }),
                );
            }
        };

        if !body.is_object() {
            return json_response(
                StatusCode::BAD_REQUEST,
                &json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32600, "message": "Invalid Request: expected a JSON-RPC object." },
                }),
            );
        }

        // MCP JSON-RPC 2.0 notifications (messages without an `id`) must return HTTP 202 with an empty body.
        if body.get("id").is_none() {
            return empty_response(StatusCode::ACCEPTED);
        }

        let response = handle_mcp_jsonrpc(body, &app, &state).await;
        return json_response(StatusCode::OK, &response);
    }

    json_response(
        StatusCode::NOT_FOUND,
        &json!({ "error": "Endpoint not found. Use GET /health or POST /mcp." }),
    )
}

fn tool_catalog() -> Vec<Value> {
    vec![
        json!({
            "name": "mail.ui.get_server_status",
            "description": "Return authentication status, connected Frappe server URL, user, offline/sync/conflict counts, and webview readiness (works headlessly even when window is hidden).",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.get_active_context",
            "description": "Return the live macOS window context (active folder, account, selected thread, composer state).",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.list_conversations",
            "description": "Query conversations directly from local SQLite cache (works offline and when window is hidden).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "folder": { "type": "string", "enum": ["inbox", "archived", "snoozed", "trashed", "all", "starred", "pinned"] },
                    "email_account": { "type": "string" },
                    "query": { "type": "string" },
                    "unread_only": { "type": "boolean" },
                    "limit": { "type": "integer", "minimum": 1, "maximum": 200 }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.get_conversation",
            "description": "Read full messages (plain text), internal team notes, drafts, proposals, ToDos, and linked ERP DocTypes for a thread without changing the user's open conversation.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id"],
                "properties": { "thread_id": { "type": "string" } },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.search_offline_fts",
            "description": "Run local SQLite FTS5 full-text search across subjects, snippets, participants, and cached email bodies (works offline and headlessly).",
            "inputSchema": {
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": { "type": "string" },
                    "limit": { "type": "integer", "minimum": 1, "maximum": 200 }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.list_teammates",
            "description": "List active Frappe System Users available for @mentions and ToDo assignment.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.list_todos",
            "description": "List collaborative native Frappe ToDos from the local SQLite mirror.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": { "type": "string" },
                    "include_closed": { "type": "boolean" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.list_proposals",
            "description": "List pending Agent Proposal Lane items awaiting human approval.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.list_outbox",
            "description": "Inspect pending and conflicted offline SQLite outbox mutations.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.search_doctypes",
            "description": "Search linkable Frappe ERP DocTypes permitted for the user.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": { "type": "string" },
                    "doctype": { "type": "string" },
                    "limit": { "type": "integer", "minimum": 1, "maximum": 20 }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.refresh",
            "description": "Trigger a Rust background mailbox sync from Frappe into SQLite.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.sync_outbox",
            "description": "Flush pending offline SQLite mutations to Frappe immediately.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.triage",
            "description": "Apply a shared triage action (archive, move_to_inbox, snooze, trash, set_reply_reminder, clear_reply_reminder, set_split) under strict webmcp/mcp agent policy.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "action"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "action": { "type": "string", "enum": ["archive", "move_to_inbox", "snooze", "trash", "set_reply_reminder", "clear_reply_reminder", "set_split"] },
                    "snooze_until": { "type": "string" },
                    "reply_reminder_at": { "type": "string" },
                    "split_category": { "type": "string", "enum": ["primary", "updates", "forums", "promotions"] },
                    "expected_thread_rev": { "type": "integer" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": true, "idempotentHint": false }
        }),
        json!({
            "name": "mail.ui.undo_triage",
            "description": "Undo a triage action by target_op_id if not superseded.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "target_op_id"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "target_op_id": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.toggle_flag",
            "description": "Update per-user read, star, or pin flag under agent policy.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "action"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "action": { "type": "string", "enum": ["mark_read", "mark_unread", "star", "unstar", "pin", "unpin"] }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.add_comment",
            "description": "Post an internal team comment (optionally with @mentions) under agent policy. Never sent externally.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "content"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "content": { "type": "string" },
                    "mentions": { "type": "array", "items": { "type": "string" } }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false }
        }),
        json!({
            "name": "mail.ui.assign_todo",
            "description": "Create a native Frappe ToDo and Mail Handoff for a teammate or agent under agent policy.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "allocated_to", "description"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "allocated_to": { "type": "string" },
                    "description": { "type": "string" },
                    "priority": { "type": "string", "enum": ["High", "Medium", "Low"] },
                    "due_date": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false }
        }),
        json!({
            "name": "mail.ui.update_todo",
            "description": "Update status (Open, Closed, Cancelled) of a collaborative Mail ToDo under agent policy.",
            "inputSchema": {
                "type": "object",
                "required": ["todo_name", "status"],
                "properties": {
                    "todo_name": { "type": "string" },
                    "status": { "type": "string", "enum": ["Open", "Closed", "Cancelled"] }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.link_doctype",
            "description": "Link a conversation to a Frappe ERP DocType Activity Log under agent policy.",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "link_doctype", "link_name"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "link_doctype": { "type": "string" },
                    "link_name": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.execute_doctype_verb",
            "description": "Execute a permitted Frappe ERP DocType verb or Workflow action (may be non-reversible; enforced by agent policy).",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id", "doctype", "docname", "verb"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "doctype": { "type": "string" },
                    "docname": { "type": "string" },
                    "verb": { "type": "string" },
                    "expected_modified": { "type": "string" },
                    "params": { "type": "object" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": true, "idempotentHint": false }
        }),
        json!({
            "name": "mail.ui.propose_draft",
            "description": "Create or update an unsealed collaborative draft under agent policy. Never sends without a human Send Seal (GP-03).",
            "inputSchema": {
                "type": "object",
                "required": ["email_account", "recipients", "subject", "body_html"],
                "properties": {
                    "thread_id": { "type": "string" },
                    "draft_id": { "type": "string" },
                    "email_account": { "type": "string" },
                    "recipients": { "type": "array", "items": { "type": "string" } },
                    "cc": { "type": "array", "items": { "type": "string" } },
                    "bcc": { "type": "array", "items": { "type": "string" } },
                    "subject": { "type": "string" },
                    "body_html": { "type": "string" },
                    "rationale": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false }
        }),
        json!({
            "name": "mail.ui.focus_window",
            "description": "Show and focus the native macOS Frappe Mail window.",
            "inputSchema": { "type": "object", "properties": {}, "additionalProperties": false },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.select_conversation",
            "description": "Select and display a conversation in the live macOS window without altering server read state (use mail.ui.toggle_flag to mark read/unread).",
            "inputSchema": {
                "type": "object",
                "required": ["thread_id"],
                "properties": {
                    "thread_id": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.navigate",
            "description": "Control visible UI navigation in the macOS window (folder, account filter, search query, layout, sidebar collapse).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "folder": { "type": "string", "enum": ["inbox", "proposals", "todos", "snoozed", "pinned", "starred", "archived", "trashed", "all"] },
                    "email_account": { "type": ["string", "null"] },
                    "search_query": { "type": "string" },
                    "reader_layout": { "type": "string", "enum": ["bottom", "modal", "right"] },
                    "sidebar_collapsed": { "type": "boolean" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.open_dialog",
            "description": "Open or close an overlay dialog in the macOS window (settings, command_palette, snooze, link, todo, close_all).",
            "inputSchema": {
                "type": "object",
                "required": ["dialog"],
                "properties": { "dialog": { "type": "string", "enum": ["settings", "command_palette", "snooze", "link", "todo", "close_all"] } },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
        json!({
            "name": "mail.ui.open_composer",
            "description": "Open the composer sheet in the macOS window with optional prefill (does not send or acquire human claims).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": { "type": "string" },
                    "to": { "type": "string" },
                    "subject": { "type": "string" },
                    "body": { "type": "string" }
                },
                "additionalProperties": false
            },
            "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true }
        }),
    ]
}

fn make_op_id() -> String {
    let ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let mut rnd = [0u8; 4];
    let _ = getrandom::getrandom(&mut rnd);
    format!(
        "op_{ms:x}_{:02x}{:02x}{:02x}{:02x}",
        rnd[0], rnd[1], rnd[2], rnd[3]
    )
}

async fn execute_agent_api_mutation<R: Runtime>(
    app: &AppHandle<R>,
    state: &AgentBridgeState,
    op_name: &str,
    mut params: Value,
    allow_offline_queue: bool,
) -> Result<Value, String> {
    let Some(mut prof) = state.sync.current_profile() else {
        return Err("Frappe Mail desktop is not signed in.".to_string());
    };
    // Mutations run as the cookie jar's user, so confirm it is the profile user (and get a live
    // CSRF token) whenever the profile or the jar changed since the last confirmation.
    let mut unverified: Option<String> = None;
    if !state.sync.is_bound(&prof) {
        match state.sync.refresh_profile_csrf(&prof).await {
            Ok(Some(fresh_csrf)) => {
                prof.csrf_token = fresh_csrf;
            }
            Ok(None) => {
                let _ = app.emit("mailclient://session-expired", json!({}));
                return Err("Frappe session expired; please sign in again.".to_string());
            }
            Err(e) => unverified = Some(e),
        }
    }
    let op_id = make_op_id();
    if matches!(op_name, "triage" | "undo_triage" | "toggle_flag") {
        if let Some(obj) = params.as_object_mut() {
            obj.entry("op_id".to_string())
                .or_insert_with(|| Value::String(op_id.clone()));
        }
    }

    let sent = match unverified {
        Some(e) => Err(e),
        None => {
            state
                .http
                .call_mail_op(&prof.server_url, op_name, "POST", &params, &prof.csrf_token, "webmcp", true)
                .await
        }
    };
    match sent {
        Ok(resp) => {
            state.sync.set_offline(false);
            let parsed: Value = serde_json::from_str(&resp.body_text)
                .unwrap_or_else(|_| json!({ "raw": resp.body_text }));
            let inner = parsed.get("message");
            if resp.ok && inner.and_then(|m| m.get("ok")).and_then(Value::as_bool) == Some(true) {
                let data = inner.and_then(|m| m.get("data")).cloned().unwrap_or(Value::Null);
                let status = if data.get("status").and_then(Value::as_str) == Some("proposed") {
                    "proposed"
                } else {
                    "applied"
                };
                // Queue the affected detail for refetch and sync in the background.
                if let Some(tid) = params.get("thread_id").and_then(Value::as_str) {
                    if !tid.is_empty() {
                        let db = state.db.clone();
                        let s = prof.server_url.clone();
                        let u = prof.user.clone();
                        let t = tid.to_string();
                        let _ = tauri::async_runtime::spawn_blocking(move || {
                            db.queue_detail_refresh(&s, &u, &t)
                        })
                        .await;
                    }
                }
                let sync_bg = state.sync.clone();
                let app_bg = app.clone();
                tauri::async_runtime::spawn(async move {
                    let _ = sync_bg.sync_tick(&app_bg).await;
                });
                Ok(json!({ "ok": true, "status": status, "data": data }))
            } else {
                let err_msg = inner
                    .and_then(|m| m.get("error"))
                    .and_then(|e| e.get("message"))
                    .and_then(Value::as_str)
                    .unwrap_or("Frappe rejected the operation.")
                    .to_string();
                Err(err_msg)
            }
        }
        Err(net_err) => {
            state.sync.set_offline(true);
            state.sync.emit_status(app);
            if allow_offline_queue {
                let db = state.db.clone();
                let s = prof.server_url.clone();
                let u = prof.user.clone();
                let op_input = OutboxOpInput {
                    op_id: op_id.clone(),
                    op_name: op_name.to_string(),
                    method: "POST".to_string(),
                    params,
                    via: "webmcp".to_string(),
                };
                let queued_count = tauri::async_runtime::spawn_blocking(move || {
                    db.enqueue_op(&s, &u, op_input)
                })
                .await
                .map_err(|e| format!("Outbox join error: {e}"))??;
                state.sync.emit_status(app);
                Ok(json!({
                    "ok": true,
                    "status": "queued_offline",
                    "op_id": op_id,
                    "pendingSyncCount": queued_count,
                }))
            } else {
                Err(format!("Offline — cannot run '{op_name}' while server is unreachable: {net_err}"))
            }
        }
    }
}

async fn dispatch_tool_call<R: Runtime>(
    app: &AppHandle<R>,
    state: &AgentBridgeState,
    name: &str,
    args: Value,
) -> Result<Value, String> {
    match name {
        "mail.ui.focus_window" => {
            menu::focus_main_window(app);
            Ok(json!({ "ok": true, "focused": true }))
        }
        "mail.ui.get_server_status" => {
            let sync = state.sync.status_snapshot();
            let accounts = if sync.authenticated {
                let db = state.db.clone();
                let s = sync.server_url.clone();
                let u = sync.user.clone();
                tauri::async_runtime::spawn_blocking(move || db.load_snapshot(&s, Some(&u)))
                    .await
                    .ok()
                    .and_then(Result::ok)
                    .flatten()
                    .map(|snap| snap.accounts)
                    .unwrap_or_default()
            } else {
                Vec::new()
            };
            Ok(json!({
                "authState": if sync.authenticated { "authenticated" } else { "login_required" },
                "isAuthenticated": sync.authenticated,
                "serverUrl": sync.server_url,
                "currentUser": sync.user,
                "webviewReady": state.is_webview_ready(),
                "isOffline": sync.is_offline,
                "syncing": sync.syncing,
                "pendingSyncCount": sync.pending_outbox_count,
                "conflictCount": sync.conflict_outbox_count,
                "latestSeq": sync.latest_seq,
                "accounts": accounts,
            }))
        }
        "mail.ui.list_conversations" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let folder = args.get("folder").and_then(Value::as_str).map(String::from);
            let acct = args.get("email_account").and_then(Value::as_str).map(String::from);
            let query = args.get("query").and_then(Value::as_str).map(String::from);
            let unread_only = args.get("unread_only").and_then(Value::as_bool).unwrap_or(false);
            let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(50) as usize;
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let rows = tauri::async_runtime::spawn_blocking(move || {
                db.query_conversations(
                    &s,
                    &u,
                    &ConversationQuery { folder, email_account: acct, query, unread_only, before: None, limit },
                )
            })
            .await
            .map_err(|e| format!("SQLite query join error: {e}"))??
            .rows;
            Ok(json!({ "total": rows.len(), "conversations": rows }))
        }
        "mail.ui.get_conversation" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let thread_id = args
                .get("thread_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            if thread_id.is_empty() {
                return Err("thread_id is required.".to_string());
            }
            let force_refresh = args.get("refresh").and_then(Value::as_bool).unwrap_or(false);
            // Check local SQLite first (unless refresh requested); fetch via Rust HTTP on miss.
            let cached = if force_refresh {
                None
            } else {
                let db = state.db.clone();
                let s = prof.server_url.clone();
                let u = prof.user.clone();
                let t = thread_id.clone();
                tauri::async_runtime::spawn_blocking(move || db.get_detail(&s, &u, &t))
                    .await
                    .map_err(|e| format!("SQLite join error: {e}"))??
            };
            // A cached detail synced without linked context is refetched with it. Only a transport failure
            // falls back to the cache; a server answer such as a denial never does.
            let detail = match cached {
                Some(d) if d.get("context_complete") == Some(&Value::Bool(true)) => d,
                cached => {
                    let fetched: Result<Result<Value, String>, String> = async {
                        let resp = state
                            .http
                            .call_mail_op(
                                &prof.server_url,
                                "get_conversation",
                                "GET",
                                &json!({ "thread_id": thread_id, "include_linked_context": true }),
                                &prof.csrf_token,
                                "webmcp",
                                true,
                            )
                            .await?;
                        if resp.status >= 500 || resp.status == 429 || resp.status == 408 {
                            return Err(format!("Transient HTTP {}", resp.status));
                        }
                        let parsed: Value = serde_json::from_str(&resp.body_text)
                            .map_err(|e| format!("Invalid conversation JSON: {e}"))?;
                        let Some(d) = parsed.get("message").and_then(|m| m.get("data")).cloned() else {
                            return Ok(Err(format!("Conversation '{thread_id}' not found.")));
                        };
                        // Never store a dedicated Agent User's fetched thread inside the human user's SQLite scope.
                        if !resp.used_dedicated_agent_auth {
                            let db = state.db.clone();
                            let s = prof.server_url.clone();
                            let u = prof.user.clone();
                            let t = thread_id.clone();
                            let d_clone = d.clone();
                            let _ = tauri::async_runtime::spawn_blocking(move || {
                                db.save_detail(&s, &u, &t, &d_clone, "")
                            })
                            .await;
                        }
                        Ok(Ok(d))
                    }
                    .await;
                    match (fetched, cached) {
                        (Ok(Ok(d)), _) | (Err(_), Some(d)) => d,
                        (Ok(Err(e)), _) | (Err(e), None) => return Err(e),
                    }
                }
            };
            let plain_messages: Vec<Value> = detail
                .get("messages")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .map(|m| {
                            let html = m.get("body_html").and_then(Value::as_str).unwrap_or("");
                            json!({
                                "name": m.get("name"),
                                "subject": m.get("subject"),
                                "sender": m.get("sender"),
                                "sender_full_name": m.get("sender_full_name"),
                                "recipients": m.get("recipients"),
                                "cc": m.get("cc"),
                                "sent_or_received": m.get("sent_or_received"),
                                "communication_date": m.get("communication_date"),
                                "body_text": decode_html_to_plain_text(html),
                                "has_attachment": m.get("has_attachment"),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            Ok(json!({
                "ok": true,
                "thread": detail.get("thread"),
                "messages": plain_messages,
                "comments": detail.get("comments"),
                "drafts": detail.get("drafts"),
                "proposals": detail.get("proposals"),
                "todos": detail.get("todos"),
                "context_lens": detail.get("context_lens"),
                "context_complete": detail.get("context_complete"),
            }))
        }
        "mail.ui.search_offline_fts" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let query = args
                .get("query")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
            let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(50) as usize;
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let q = query.clone();
            let (ids, rows) = tauri::async_runtime::spawn_blocking(move || {
                db.search_fts_rows(&s, &u, &q, limit)
            })
            .await
            .map_err(|e| format!("FTS join error: {e}"))??;
            Ok(json!({
                "query": query,
                "total": rows.len(),
                "threadIds": ids,
                "conversations": rows,
            }))
        }
        "mail.ui.list_teammates" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let teammates = tauri::async_runtime::spawn_blocking(move || db.load_snapshot(&s, Some(&u)))
                .await
                .map_err(|e| format!("SQLite join error: {e}"))??
                .and_then(|snap| snap.boot)
                .and_then(|b| b.get("teammates").cloned())
                .unwrap_or_else(|| json!([]));
            Ok(json!({ "teammates": teammates }))
        }
        "mail.ui.list_todos" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let thread_filter = args.get("thread_id").and_then(Value::as_str).map(String::from);
            let include_closed = args.get("include_closed").and_then(Value::as_bool).unwrap_or(false);
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let todos = tauri::async_runtime::spawn_blocking(move || db.load_snapshot(&s, Some(&u)))
                .await
                .map_err(|e| format!("SQLite join error: {e}"))??
                .map(|snap| snap.todos)
                .unwrap_or_default();
            let filtered: Vec<Value> = todos
                .into_iter()
                .filter(|t| {
                    if let Some(tf) = thread_filter.as_deref() {
                        if t.get("thread_id").and_then(Value::as_str) != Some(tf) {
                            return false;
                        }
                    }
                    if !include_closed && t.get("status").and_then(Value::as_str) != Some("Open") {
                        return false;
                    }
                    true
                })
                .collect();
            Ok(json!({ "total": filtered.len(), "todos": filtered }))
        }
        "mail.ui.list_proposals" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let proposals = tauri::async_runtime::spawn_blocking(move || db.load_snapshot(&s, Some(&u)))
                .await
                .map_err(|e| format!("SQLite join error: {e}"))??
                .map(|snap| snap.proposals)
                .unwrap_or_default();
            Ok(json!({ "pendingCount": proposals.len(), "proposals": proposals }))
        }
        "mail.ui.list_outbox" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let db = state.db.clone();
            let s = prof.server_url;
            let u = prof.user;
            let ops = tauri::async_runtime::spawn_blocking(move || db.list_outbox(&s, &u))
                .await
                .map_err(|e| format!("Outbox join error: {e}"))??;
            Ok(json!({ "total": ops.len(), "ops": ops }))
        }
        "mail.ui.search_doctypes" => {
            let Some(prof) = state.sync.current_profile() else {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            };
            let resp = state
                .http
                .call_mail_op(
                    &prof.server_url,
                    "search_doctypes",
                    "GET",
                    &args,
                    &prof.csrf_token,
                    "webmcp",
                    true,
                )
                .await?;
            let parsed: Value = serde_json::from_str(&resp.body_text)
                .map_err(|e| format!("Invalid search_doctypes JSON: {e}"))?;
            let results = parsed
                .get("message")
                .and_then(|m| m.get("data"))
                .cloned()
                .unwrap_or_else(|| json!([]));
            Ok(json!({ "results": results }))
        }
        "mail.ui.refresh" => state.sync.sync_full_snapshot(app).await,
        "mail.ui.sync_outbox" => {
            let outcome = state.sync.flush_outbox(app, true).await;
            Ok(json!({
                "ok": true,
                "synced": outcome.synced,
                "pending": outcome.pending,
                "conflicts": outcome.conflicts,
                "isOffline": outcome.is_offline,
            }))
        }
        "mail.ui.triage" => execute_agent_api_mutation(app, state, "triage", args, true).await,
        "mail.ui.undo_triage" => execute_agent_api_mutation(app, state, "undo_triage", args, true).await,
        "mail.ui.toggle_flag" => execute_agent_api_mutation(app, state, "toggle_flag", args, true).await,
        "mail.ui.add_comment" => execute_agent_api_mutation(app, state, "add_comment", args, true).await,
        "mail.ui.assign_todo" => execute_agent_api_mutation(app, state, "create_todo", args, true).await,
        "mail.ui.update_todo" => execute_agent_api_mutation(app, state, "update_todo", args, true).await,
        "mail.ui.link_doctype" => execute_agent_api_mutation(app, state, "link_doctype", args, true).await,
        "mail.ui.execute_doctype_verb" => {
            execute_agent_api_mutation(app, state, "execute_doctype_verb", args, false).await
        }
        "mail.ui.propose_draft" => execute_agent_api_mutation(app, state, "upsert_draft", args, true).await,
        "mail.ui.get_active_context" => {
            if state.is_webview_ready() {
                state
                    .call_webview(
                        app,
                        "tools/call",
                        json!({ "name": "mail.ui.get_active_context", "arguments": {} }),
                    )
                    .await
            } else {
                let sync = state.sync.status_snapshot();
                Ok(json!({
                    "authState": if sync.authenticated { "authenticated" } else { "login_required" },
                    "serverUrl": sync.server_url,
                    "user": sync.user,
                    "webviewReady": false,
                    "isOffline": sync.is_offline,
                }))
            }
        }
        "mail.ui.select_conversation"
        | "mail.ui.navigate"
        | "mail.ui.open_dialog"
        | "mail.ui.open_composer" => {
            if state.sync.current_profile().is_none() {
                return Err("Frappe Mail desktop is not signed in.".to_string());
            }
            state
                .call_webview(app, "tools/call", json!({ "name": name, "arguments": args }))
                .await
        }
        _ => Err(format!("Unknown desktop agent tool '{name}'.")),
    }
}

async fn handle_mcp_jsonrpc<R: Runtime>(
    body: Value,
    app: &AppHandle<R>,
    state: &AgentBridgeState,
) -> Value {
    let req_id = body.get("id").cloned().unwrap_or(Value::Null);
    let method = body
        .get("method")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let params = body.get("params").cloned().unwrap_or_else(|| json!({}));

    match method.as_str() {
        "initialize" => json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": {
                    "name": "frappe-mail-desktop",
                    "version": env!("CARGO_PKG_VERSION"),
                },
                "capabilities": {
                    "tools": { "listChanged": false },
                    "resources": { "listChanged": false },
                },
            },
        }),
        "ping" => json!({ "jsonrpc": "2.0", "id": req_id, "result": {} }),
        "tools/list" => json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": { "tools": tool_catalog() },
        }),
        "tools/call" => {
            let tool_name = params
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let arguments = params
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));

            match dispatch_tool_call(app, state, &tool_name, arguments).await {
                Ok(outcome) => {
                    let is_err = outcome.get("ok").and_then(Value::as_bool) == Some(false);
                    let text = serde_json::to_string(&outcome).unwrap_or_else(|_| "{}".to_string());
                    json!({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": is_err,
                            "structuredContent": outcome,
                            "content": [{ "type": "text", "text": text }],
                        },
                    })
                }
                Err(err) => json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": true,
                        "structuredContent": { "ok": false, "error": err },
                        "content": [{ "type": "text", "text": err }],
                    },
                }),
            }
        }
        "resources/list" => json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": "mailclient://ui/state",
                        "name": "Live Frappe Mail Desktop State",
                        "mimeType": "application/json"
                    },
                    {
                        "uri": "mailclient://ui/conversations",
                        "name": "Local SQLite Conversations",
                        "mimeType": "application/json"
                    },
                    {
                        "uri": "mailclient://ui/outbox",
                        "name": "Offline Sync Outbox & Conflicts",
                        "mimeType": "application/json"
                    }
                ]
            },
        }),
        "resources/read" => {
            let uri = params.get("uri").and_then(Value::as_str).unwrap_or("");
            let res = match uri {
                "mailclient://ui/state" => {
                    dispatch_tool_call(app, state, "mail.ui.get_active_context", json!({})).await
                }
                "mailclient://ui/conversations" => {
                    dispatch_tool_call(
                        app,
                        state,
                        "mail.ui.list_conversations",
                        json!({ "folder": "all", "limit": 100 }),
                    )
                    .await
                }
                "mailclient://ui/outbox" => {
                    dispatch_tool_call(app, state, "mail.ui.list_outbox", json!({})).await
                }
                _ => Err(format!("Unknown resource URI '{uri}'.")),
            };
            match res {
                Ok(payload) => json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [{
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": serde_json::to_string(&payload).unwrap_or_else(|_| "null".to_string()),
                        }]
                    }
                }),
                Err(err) => json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": { "code": -32000, "message": err },
                }),
            }
        }
        _ => json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": { "code": -32601, "message": format!("Method '{method}' not found.") },
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hyper::header::{HeaderName, HeaderValue};

    #[test]
    fn auth_requires_matching_token_loopback_host_and_no_origin() {
        let mut headers = HeaderMap::new();
        headers.insert(
            HeaderName::from_static("host"),
            HeaderValue::from_static("127.0.0.1:18421"),
        );
        headers.insert(
            HeaderName::from_static("authorization"),
            HeaderValue::from_static("Bearer secret-123"),
        );
        assert_eq!(check_request_auth(&headers, "secret-123", 18421), AuthCheck::Ok);
        assert_eq!(
            check_request_auth(&headers, "wrong-token", 18421),
            AuthCheck::UnauthorizedToken
        );

        // Cross-origin browser request must be blocked with Forbidden.
        let mut with_origin = headers.clone();
        with_origin.insert(
            HeaderName::from_static("origin"),
            HeaderValue::from_static("https://evil.example"),
        );
        assert_eq!(
            check_request_auth(&with_origin, "secret-123", 18421),
            AuthCheck::ForbiddenHostOrOrigin
        );

        // Non-loopback Host header (DNS rebinding) must be blocked with Forbidden.
        let mut bad_host = headers;
        bad_host.insert(
            HeaderName::from_static("host"),
            HeaderValue::from_static("rebind.attacker.example:18421"),
        );
        assert_eq!(
            check_request_auth(&bad_host, "secret-123", 18421),
            AuthCheck::ForbiddenHostOrOrigin
        );
    }

    #[test]
    fn generates_unique_256bit_tokens() {
        let a = generate_secure_token().unwrap();
        let b = generate_secure_token().unwrap();
        assert_eq!(a.len(), 64);
        assert_ne!(a, b);
    }

    #[tokio::test]
    async fn http1_builder_serves_connection_with_timer_configured() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let io = TokioIo::new(stream);
            let svc = service_fn(|_req: Request<Incoming>| async move {
                Ok::<_, Infallible>(json_response(StatusCode::OK, &json!({ "ok": true })))
            });
            let _ = build_http1_server().serve_connection(io, svc).await;
        });

        let client = reqwest::Client::new();
        let resp = client
            .get(format!("http://127.0.0.1:{}/health", addr.port()))
            .send()
            .await
            .unwrap();
        assert_eq!(resp.status(), reqwest::StatusCode::OK);
        let body_text = resp.text().await.unwrap();
        let body: Value = serde_json::from_str(&body_text).unwrap();
        assert_eq!(body.get("ok"), Some(&Value::Bool(true)));
        let _ = server.await;
    }
}
