use crate::menu;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, Runtime};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::oneshot;

pub const AGENT_RPC_EVENT: &str = "mailclient://agent-rpc";
const DEFAULT_AGENT_PORT: u16 = 18421;
const MCP_PROTOCOL_VERSION: &str = "2025-11-25";
const MAX_HTTP_HEADER_BYTES: usize = 32 * 1024;
const MAX_HTTP_BODY_BYTES: usize = 4 * 1024 * 1024;
const RPC_TIMEOUT_SECS: u64 = 15;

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
    pending: Mutex<HashMap<String, oneshot::Sender<AgentRpcReply>>>,
    next_id: AtomicU64,
    discovery_path: PathBuf,
    discovery: Mutex<Option<AgentBridgeDiscovery>>,
}

impl AgentBridgeState {
    pub fn new(config_dir: &Path) -> Self {
        Self {
            pending: Mutex::new(HashMap::new()),
            next_id: AtomicU64::new(1),
            discovery_path: config_dir.join("agent-bridge.json"),
            discovery: Mutex::new(None),
        }
    }

    pub fn get_discovery(&self) -> Option<AgentBridgeDiscovery> {
        self.discovery.lock().ok()?.clone()
    }

    pub fn resolve_reply(&self, reply: AgentRpcReply) {
        if let Ok(mut guard) = self.pending.lock() {
            if let Some(tx) = guard.remove(&reply.id) {
                let _ = tx.send(reply);
            }
        }
    }

    pub fn cleanup_discovery_file(&self) {
        let _ = fs::remove_file(&self.discovery_path);
    }

    fn set_discovery(&self, info: AgentBridgeDiscovery) {
        if let Some(parent) = self.discovery_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(json_str) = serde_json::to_string_pretty(&info) {
            if fs::write(&self.discovery_path, json_str).is_ok() {
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    let _ = fs::set_permissions(
                        &self.discovery_path,
                        fs::Permissions::from_mode(0o600),
                    );
                }
            }
        }
        if let Ok(mut guard) = self.discovery.lock() {
            *guard = Some(info);
        }
    }

    async fn call_webview<R: Runtime>(
        &self,
        app: &AppHandle<R>,
        method: &str,
        params: Value,
    ) -> Result<Value, String> {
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
            return Err(format!("Failed to dispatch agent RPC to UI: {err}"));
        }

        match tokio::time::timeout(Duration::from_secs(RPC_TIMEOUT_SECS), rx).await {
            Ok(Ok(reply)) => {
                if reply.ok {
                    Ok(reply.result.unwrap_or(Value::Null))
                } else {
                    Err(reply
                        .error
                        .unwrap_or_else(|| "Agent tool execution failed.".to_string()))
                }
            }
            Ok(Err(_)) => Err("Agent RPC channel closed before reply.".to_string()),
            Err(_) => {
                if let Ok(mut guard) = self.pending.lock() {
                    guard.remove(&req_id);
                }
                Err(format!(
                    "Timed out after {RPC_TIMEOUT_SECS}s waiting for Frappe Mail UI."
                ))
            }
        }
    }
}

fn generate_random_token() -> String {
    let mut bytes = [0u8; 32];
    #[cfg(unix)]
    {
        use std::io::Read;
        if let Ok(mut f) = fs::File::open("/dev/urandom") {
            let _ = f.read_exact(&mut bytes);
        }
    }
    if bytes.iter().all(|&b| b == 0) {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let pid = std::process::id() as u128;
        let mix = now ^ (pid << 64);
        let seed_bytes = mix.to_le_bytes();
        bytes[..16].copy_from_slice(&seed_bytes);
        bytes[16..].copy_from_slice(&seed_bytes);
    }
    let mut out = String::with_capacity(64);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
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

fn preferred_port() -> u16 {
    std::env::var("FRAPPE_MAIL_AGENT_PORT")
        .ok()
        .and_then(|v| v.parse::<u16>().ok())
        .unwrap_or(DEFAULT_AGENT_PORT)
}

pub fn start_agent_server<R: Runtime + 'static>(
    app: AppHandle<R>,
    state: Arc<AgentBridgeState>,
) {
    tauri::async_runtime::spawn(async move {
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
        let token = generate_random_token();
        let discovery = AgentBridgeDiscovery {
            url: format!("http://127.0.0.1:{}/mcp", local_addr.port()),
            health_url: format!("http://127.0.0.1:{}/health", local_addr.port()),
            token: token.clone(),
            pid: std::process::id(),
            protocol_version: MCP_PROTOCOL_VERSION.to_string(),
        };
        state.set_discovery(discovery);

        loop {
            let Ok((stream, _peer)) = listener.accept().await else {
                continue;
            };
            let app_clone = app.clone();
            let state_clone = state.clone();
            let token_clone = token.clone();
            tauri::async_runtime::spawn(async move {
                handle_connection(stream, app_clone, state_clone, token_clone).await;
            });
        }
    });
}

struct ParsedHttpRequest {
    method: String,
    path: String,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

fn decode_chunked_body(raw: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    let mut pos = 0;
    while pos < raw.len() {
        let Some(rel_end) = raw[pos..].windows(2).position(|w| w == b"\r\n") else {
            return Err("Incomplete chunked encoding.".to_string());
        };
        let size_str = std::str::from_utf8(&raw[pos..pos + rel_end])
            .map_err(|_| "Invalid chunk size header.".to_string())?
            .split(';')
            .next()
            .unwrap_or("")
            .trim();
        let size = usize::from_str_radix(size_str, 16)
            .map_err(|_| "Invalid hex chunk size.".to_string())?;
        pos += rel_end + 2;
        if size == 0 {
            break;
        }
        if pos + size + 2 > raw.len() {
            return Err("Truncated chunk payload.".to_string());
        }
        if &raw[pos + size..pos + size + 2] != b"\r\n" {
            return Err("Missing CRLF chunk terminator.".to_string());
        }
        out.extend_from_slice(&raw[pos..pos + size]);
        pos += size + 2;
        if out.len() > MAX_HTTP_BODY_BYTES {
            return Err("Request body too large.".to_string());
        }
    }
    Ok(out)
}

async fn read_http_request(stream: &mut TcpStream) -> Result<ParsedHttpRequest, (u16, String)> {
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];
    let header_end;
    loop {
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            header_end = pos + 4;
            break;
        }
        if buf.len() > MAX_HTTP_HEADER_BYTES {
            return Err((431, "Headers too large.".to_string()));
        }
        let n = tokio::time::timeout(Duration::from_secs(5), stream.read(&mut chunk))
            .await
            .map_err(|_| (408, "Request timeout.".to_string()))?
            .map_err(|_| (400, "Failed to read request.".to_string()))?;
        if n == 0 {
            return Err((400, "Unexpected EOF.".to_string()));
        }
        buf.extend_from_slice(&chunk[..n]);
    }

    let header_text = std::str::from_utf8(&buf[..header_end - 4])
        .map_err(|_| (400, "Invalid UTF-8 in HTTP headers.".to_string()))?;
    let mut lines = header_text.split("\r\n");
    let request_line = lines
        .next()
        .ok_or_else(|| (400, "Missing HTTP request line.".to_string()))?;
    let mut parts = request_line.split_whitespace();
    let method = parts
        .next()
        .ok_or_else(|| (400, "Missing HTTP method.".to_string()))?
        .to_string();
    let raw_path = parts
        .next()
        .ok_or_else(|| (400, "Missing HTTP path.".to_string()))?;
    let path = raw_path.split('?').next().unwrap_or(raw_path).to_string();

    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    let mut body = buf[header_end..].to_vec();
    let is_chunked = headers
        .get("transfer-encoding")
        .map(|v| v.to_ascii_lowercase().contains("chunked"))
        .unwrap_or(false);

    if is_chunked {
        while !body.windows(5).any(|w| w == b"0\r\n\r\n") {
            if body.len() > MAX_HTTP_BODY_BYTES {
                return Err((413, "Request body too large.".to_string()));
            }
            let n = tokio::time::timeout(Duration::from_secs(5), stream.read(&mut chunk))
                .await
                .map_err(|_| (408, "Body read timeout.".to_string()))?
                .map_err(|_| (400, "Failed to read body.".to_string()))?;
            if n == 0 {
                break;
            }
            body.extend_from_slice(&chunk[..n]);
        }
        body = decode_chunked_body(&body).map_err(|e| (400, e))?;
    } else if let Some(cl) = headers.get("content-length") {
        let content_length = cl
            .parse::<usize>()
            .map_err(|_| (400, "Invalid Content-Length.".to_string()))?;
        if content_length > MAX_HTTP_BODY_BYTES {
            return Err((413, "Request body too large.".to_string()));
        }
        while body.len() < content_length {
            let n = tokio::time::timeout(Duration::from_secs(5), stream.read(&mut chunk))
                .await
                .map_err(|_| (408, "Body read timeout.".to_string()))?
                .map_err(|_| (400, "Failed to read body.".to_string()))?;
            if n == 0 {
                break;
            }
            body.extend_from_slice(&chunk[..n]);
        }
        body.truncate(content_length);
    }

    Ok(ParsedHttpRequest {
        method,
        path,
        headers,
        body,
    })
}

async fn write_json_response(stream: &mut TcpStream, status: u16, reason: &str, payload: &Value) {
    let body = serde_json::to_vec(payload).unwrap_or_else(|_| b"{}".to_vec());
    let header = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        body.len()
    );
    let _ = stream.write_all(header.as_bytes()).await;
    let _ = stream.write_all(&body).await;
    let _ = stream.flush().await;
}

fn is_authorized(headers: &HashMap<String, String>, expected_token: &str) -> bool {
    // Reject requests carrying browser Origin headers to block cross-origin / DNS rebinding attempts.
    if headers.contains_key("origin") {
        return false;
    }
    if let Some(auth) = headers.get("authorization") {
        if let Some(bearer) = auth.strip_prefix("Bearer ").or_else(|| auth.strip_prefix("bearer ")) {
            return constant_time_eq(bearer.trim(), expected_token);
        }
    }
    if let Some(alt) = headers.get("x-agent-token") {
        return constant_time_eq(alt.trim(), expected_token);
    }
    false
}

async fn handle_mcp_jsonrpc<R: Runtime>(
    body: Value,
    app: &AppHandle<R>,
    state: &AgentBridgeState,
) -> (u16, Value) {
    let req_id = body.get("id").cloned().unwrap_or(Value::Null);
    let method = body
        .get("method")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let params = body.get("params").cloned().unwrap_or_else(|| json!({}));

    match method.as_str() {
        "initialize" => (
            200,
            json!({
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
        ),
        "notifications/initialized" => (202, json!({ "ok": true })),
        "ping" => (200, json!({ "jsonrpc": "2.0", "id": req_id, "result": {} })),
        "tools/list" => {
            let mut tools = match state.call_webview(app, "tools/list", json!({})).await {
                Ok(Value::Array(arr)) => arr,
                Ok(other) => other
                    .get("tools")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default(),
                Err(err) => {
                    return (
                        200,
                        json!({
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": { "code": -32000, "message": err },
                        }),
                    );
                }
            };
            tools.push(json!({
                "name": "mail.ui.focus_window",
                "description": "Show and bring the native macOS Frappe Mail window to the foreground.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": false,
                },
                "annotations": { "tier": "read_only" },
            }));
            (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": { "tools": tools },
                }),
            )
        }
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

            if tool_name == "mail.ui.focus_window" {
                menu::focus_main_window(app);
                let out = json!({ "ok": true, "focused": true });
                return (
                    200,
                    json!({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": false,
                            "structuredContent": out,
                            "content": [{ "type": "text", "text": serde_json::to_string(&out).unwrap_or_default() }],
                        },
                    }),
                );
            }

            match state
                .call_webview(
                    app,
                    "tools/call",
                    json!({ "name": tool_name, "arguments": arguments }),
                )
                .await
            {
                Ok(outcome) => {
                    let text = serde_json::to_string(&outcome).unwrap_or_else(|_| "{}".to_string());
                    (
                        200,
                        json!({
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "isError": false,
                                "structuredContent": outcome,
                                "content": [{ "type": "text", "text": text }],
                            },
                        }),
                    )
                }
                Err(err) => (
                    200,
                    json!({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": true,
                            "structuredContent": { "error": err },
                            "content": [{ "type": "text", "text": err }],
                        },
                    }),
                ),
            }
        }
        "resources/list" => match state.call_webview(app, "resources/list", json!({})).await {
            Ok(Value::Array(resources)) => (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": { "resources": resources },
                }),
            ),
            Ok(other) => (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": other,
                }),
            ),
            Err(err) => (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": { "code": -32000, "message": err },
                }),
            ),
        },
        "resources/read" => match state.call_webview(app, "resources/read", params).await {
            Ok(result) => (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": result,
                }),
            ),
            Err(err) => (
                200,
                json!({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": { "code": -32000, "message": err },
                }),
            ),
        },
        _ => (
            200,
            json!({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32601,
                    "message": format!("Method '{method}' not found."),
                },
            }),
        ),
    }
}

async fn handle_connection<R: Runtime>(
    mut stream: TcpStream,
    app: AppHandle<R>,
    state: Arc<AgentBridgeState>,
    expected_token: String,
) {
    let req = match read_http_request(&mut stream).await {
        Ok(r) => r,
        Err((status, msg)) => {
            write_json_response(&mut stream, status, "Error", &json!({ "error": msg })).await;
            return;
        }
    };

    if req.method == "GET" && req.path == "/health" {
        if !is_authorized(&req.headers, &expected_token) {
            write_json_response(
                &mut stream,
                401,
                "Unauthorized",
                &json!({ "error": "Missing or invalid local agent bearer token." }),
            )
            .await;
            return;
        }
        write_json_response(
            &mut stream,
            200,
            "OK",
            &json!({
                "ok": true,
                "app": "frappe-mail-desktop",
                "version": env!("CARGO_PKG_VERSION"),
                "pid": std::process::id(),
                "protocolVersion": MCP_PROTOCOL_VERSION,
            }),
        )
        .await;
        return;
    }

    if req.method == "POST" && req.path == "/mcp" {
        if !is_authorized(&req.headers, &expected_token) {
            write_json_response(
                &mut stream,
                401,
                "Unauthorized",
                &json!({ "error": "Missing or invalid local agent bearer token." }),
            )
            .await;
            return;
        }
        let body: Value = match serde_json::from_slice(&req.body) {
            Ok(v) => v,
            Err(_) => {
                write_json_response(
                    &mut stream,
                    400,
                    "Bad Request",
                    &json!({
                        "jsonrpc": "2.0",
                        "id": Value::Null,
                        "error": { "code": -32700, "message": "Invalid JSON payload." },
                    }),
                )
                .await;
                return;
            }
        };
        let (status, response) = handle_mcp_jsonrpc(body, &app, &state).await;
        let reason = if status == 202 { "Accepted" } else { "OK" };
        write_json_response(&mut stream, status, reason, &response).await;
        return;
    }

    write_json_response(
        &mut stream,
        404,
        "Not Found",
        &json!({ "error": "Endpoint not found. Use GET /health or POST /mcp." }),
    )
    .await;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn auth_requires_matching_token_and_blocks_browser_origins() {
        let mut headers = HashMap::new();
        headers.insert("authorization".to_string(), "Bearer secret-123".to_string());
        assert!(is_authorized(&headers, "secret-123"));
        assert!(!is_authorized(&headers, "wrong-token"));

        headers.insert("origin".to_string(), "https://evil.example".to_string());
        assert!(!is_authorized(&headers, "secret-123"));
    }

    #[test]
    fn decodes_chunked_json_payload() {
        let raw = b"d\r\n{\"hello\":\"ok\"}\r\n0\r\n\r\n";
        let err = decode_chunked_body(raw);
        assert!(err.is_err()); // 0xd is 13, payload is 14 bytes

        let valid = b"e\r\n{\"hello\":\"ok\"}\r\n0\r\n\r\n";
        let decoded = decode_chunked_body(valid).unwrap();
        assert_eq!(decoded, b"{\"hello\":\"ok\"}");
    }
}
