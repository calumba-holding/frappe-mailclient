use crate::config::{load_agent_api_auth_for_origin, normalize_server_url, url_origin, write_private_file};
use reqwest::cookie::CookieStore;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, SET_COOKIE};
use reqwest::redirect::Policy as RedirectPolicy;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::net::IpAddr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use url::Url;

const KEYRING_SERVICE: &str = "at.cyberheld.frappe-mailclient";
const KEYRING_ACCOUNT: &str = "session-cookies-v1";
const CONNECT_TIMEOUT_SECS: u64 = 8;
const REQUEST_TIMEOUT_SECS: u64 = 20;

/// Operations structurally forbidden to local desktop agents (GP-03 Human Send Seal + human-only settings).
const AGENT_FORBIDDEN_OPS: &[&str] = &[
    "seal_and_send",
    "release_send",
    "cancel_send",
    "save_user_settings",
    "set_account_enabled",
    "save_imap_sync_config",
    "decide_proposal",
];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct StoredCookie {
    #[serde(default)]
    origin_scope: String,
    name: String,
    value: String,
    domain: String,
    host_only: bool,
    path: String,
    secure: bool,
    expires_at: Option<u64>,
}

#[derive(Debug, Deserialize)]
pub struct DesktopHttpRequest {
    pub url: String,
    pub method: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    pub body: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct DesktopHttpResponse {
    pub status: u16,
    pub ok: bool,
    pub body_text: String,
    pub headers: HashMap<String, String>,
    #[serde(skip)]
    pub used_dedicated_agent_auth: bool,
}

fn now_epoch_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn allow_file_session_fallback() -> bool {
    cfg!(debug_assertions)
        || std::env::var("FRAPPE_MAIL_FILE_SESSION")
            .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
            .unwrap_or(false)
}

fn session_file_path(config_dir: &Path) -> PathBuf {
    config_dir.join("session-cookies.json")
}

fn force_file_session() -> bool {
    cfg!(test)
        || std::env::var("FRAPPE_MAIL_FILE_SESSION")
            .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
            .unwrap_or(false)
}

fn load_persisted_cookies(config_dir: &Path) -> Vec<StoredCookie> {
    if !force_file_session() {
        if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
            if let Ok(secret) = entry.get_password() {
                if let Ok(parsed) = serde_json::from_str::<Vec<StoredCookie>>(&secret) {
                    return parsed;
                }
            }
        }
    }
    if allow_file_session_fallback() {
        if let Ok(raw) = fs::read_to_string(session_file_path(config_dir)) {
            if let Ok(parsed) = serde_json::from_str::<Vec<StoredCookie>>(&raw) {
                return parsed;
            }
        }
    }
    Vec::new()
}

fn persist_cookies(config_dir: &Path, serialized: &str) {
    if !force_file_session() {
        if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
            if entry.set_password(serialized).is_ok() {
                let _ = fs::remove_file(session_file_path(config_dir));
                return;
            }
        }
    }
    if allow_file_session_fallback() {
        let _ = write_private_file(&session_file_path(config_dir), serialized.as_bytes());
    }
}

fn parse_http_date_epoch(raw: &str) -> Option<u64> {
    let trimmed = raw.trim();
    if let Ok(dt) = time::OffsetDateTime::parse(
        trimmed,
        &time::format_description::well_known::Rfc2822,
    ) {
        let ts = dt.unix_timestamp();
        return if ts > 0 { Some(ts as u64) } else { Some(0) };
    }
    let fmt = time::format_description::parse_borrowed::<2>(
        "[weekday repr:short], [day] [month repr:short] [year] [hour]:[minute]:[second] GMT",
    )
    .ok()?;
    let prim = time::PrimitiveDateTime::parse(trimmed, &fmt).ok()?;
    let ts = prim.assume_utc().unix_timestamp();
    if ts > 0 {
        Some(ts as u64)
    } else {
        Some(0)
    }
}

/// RFC 6265 section 5.3 domain-match validation preventing cross-domain / public-suffix cookie planting.
fn is_valid_cookie_domain_for_host(cookie_domain: &str, request_host: &str) -> bool {
    let cd = cookie_domain.trim_start_matches('.').to_ascii_lowercase();
    let rh = request_host.to_ascii_lowercase();
    if cd.is_empty() || rh.is_empty() {
        return false;
    }
    // IP addresses may only set host-only cookies, never Domain attributes.
    if rh.parse::<IpAddr>().is_ok() || cd.parse::<IpAddr>().is_ok() {
        return false;
    }
    // Reject single-label TLDs like "com", "at", "org" (allow "localhost" only for exact match).
    if !cd.contains('.') && cd != "localhost" {
        return false;
    }
    rh == cd || rh.ends_with(&format!(".{cd}"))
}

fn parse_set_cookie(header_val: &str, url: &Url) -> Option<StoredCookie> {
    let mut parts = header_val.split(';');
    let first = parts.next()?.trim();
    let (raw_name, raw_value) = first.split_once('=')?;
    let name = raw_name.trim().to_string();
    if name.is_empty() {
        return None;
    }
    let value = raw_value.trim().to_string();
    let request_host = url.host_str()?.to_ascii_lowercase();
    let origin_scope = url_origin(url).ok()?;

    let mut domain = request_host.clone();
    let mut host_only = true;
    let mut path = "/".to_string();
    let mut secure = false;
    let mut expires_at: Option<u64> = None;

    for attr in parts {
        let trimmed = attr.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Some((k, v)) = trimmed.split_once('=') {
            let key = k.trim().to_ascii_lowercase();
            let val = v.trim();
            match key.as_str() {
                "domain" => {
                    let clean = val.trim_start_matches('.').to_ascii_lowercase();
                    if !is_valid_cookie_domain_for_host(&clean, &request_host) {
                        // RFC 6265: reject entire cookie if Domain attribute fails domain-match.
                        return None;
                    }
                    domain = clean;
                    host_only = false;
                }
                "path" => {
                    if val.starts_with('/') {
                        path = val.to_string();
                    }
                }
                "max-age" => {
                    if let Ok(secs) = val.parse::<i64>() {
                        if secs <= 0 {
                            expires_at = Some(0);
                        } else {
                            expires_at = Some(now_epoch_secs().saturating_add(secs as u64));
                        }
                    }
                }
                "expires" => {
                    if expires_at.is_none() {
                        expires_at = parse_http_date_epoch(val);
                    }
                }
                _ => {}
            }
        } else if trimmed.eq_ignore_ascii_case("secure") {
            secure = true;
        }
    }

    Some(StoredCookie {
        origin_scope,
        name,
        value,
        domain,
        host_only,
        path,
        secure,
        expires_at,
    })
}

fn cookie_matches(cookie: &StoredCookie, url: &Url, now: u64) -> bool {
    if let Some(exp) = cookie.expires_at {
        if exp <= now {
            return false;
        }
    }
    if cookie.secure && url.scheme() != "https" {
        return false;
    }
    let Ok(req_origin) = url_origin(url) else {
        return false;
    };
    if cookie.origin_scope.is_empty() || !cookie.origin_scope.eq_ignore_ascii_case(&req_origin) {
        return false;
    }
    let Some(host) = url.host_str().map(|h| h.to_ascii_lowercase()) else {
        return false;
    };
    let domain_ok = if cookie.host_only {
        host == cookie.domain
    } else {
        host == cookie.domain || host.ends_with(&format!(".{}", cookie.domain))
    };
    if !domain_ok {
        return false;
    }
    let req_path = url.path();
    if cookie.path == "/" {
        return true;
    }
    req_path == cookie.path
        || req_path.starts_with(&format!("{}/", cookie.path.trim_end_matches('/')))
}

struct CookieJarInner {
    cookies: Vec<StoredCookie>,
    last_persisted_fingerprint: String,
}

fn cookie_persistence_fingerprint(cookies: &[StoredCookie]) -> String {
    // Ignore tiny sliding expires_at drift when name+value+origin+domain+path are unchanged,
    // so Frappe's repeated Set-Cookie headers don't trigger blocking Keychain writes on every call.
    let mut keys: Vec<String> = cookies
        .iter()
        .map(|c| format!("{}|{}|{}|{}|{}", c.origin_scope, c.domain, c.path, c.name, c.value))
        .collect();
    keys.sort();
    keys.join("\n")
}

pub struct PersistentCookieStore {
    inner: Mutex<CookieJarInner>,
    config_dir: PathBuf,
    /// Bumps whenever a cookie name or value changes, so a session verified under one generation
    /// is never trusted after a login, logout or cookie clear swaps the jar's identity.
    generation: AtomicU64,
}

impl PersistentCookieStore {
    pub fn new(config_dir: PathBuf) -> Self {
        let now = now_epoch_secs();
        let loaded: Vec<StoredCookie> = load_persisted_cookies(&config_dir)
            .into_iter()
            .filter(|c| !c.origin_scope.is_empty() && c.expires_at.map(|e| e > now).unwrap_or(true))
            .collect();
        let fp = cookie_persistence_fingerprint(&loaded);
        Self {
            inner: Mutex::new(CookieJarInner {
                cookies: loaded,
                last_persisted_fingerprint: fp,
            }),
            config_dir,
            generation: AtomicU64::new(1),
        }
    }

    pub fn generation(&self) -> u64 {
        self.generation.load(Ordering::SeqCst)
    }

    pub fn clear_origin(&self, origin: Option<&str>) {
        let to_persist = {
            let Ok(mut guard) = self.inner.lock() else {
                return;
            };
            match origin.filter(|o| !o.is_empty()) {
                Some(target) => {
                    guard
                        .cookies
                        .retain(|c| !c.origin_scope.is_empty() && !c.origin_scope.eq_ignore_ascii_case(target));
                }
                None => guard.cookies.clear(),
            }
            self.generation.fetch_add(1, Ordering::SeqCst);
            guard.last_persisted_fingerprint = cookie_persistence_fingerprint(&guard.cookies);
            if guard.cookies.is_empty() {
                None
            } else {
                serde_json::to_string(&guard.cookies).ok()
            }
        };

        match to_persist {
            Some(serialized) => persist_cookies(&self.config_dir, &serialized),
            None => {
                if !force_file_session() {
                    if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
                        let _ = entry.delete_credential();
                    }
                }
                let _ = fs::remove_file(session_file_path(&self.config_dir));
            }
        }
    }
}

impl CookieStore for PersistentCookieStore {
    fn set_cookies(&self, cookie_headers: &mut dyn Iterator<Item = &HeaderValue>, url: &Url) {
        let now = now_epoch_secs();
        let serialized_if_changed = {
            let Ok(mut guard) = self.inner.lock() else {
                return;
            };
            for header in cookie_headers {
                let Ok(raw) = header.to_str() else {
                    continue;
                };
                let Some(parsed) = parse_set_cookie(raw, url) else {
                    continue;
                };
                guard.cookies.retain(|existing| {
                    !(existing.origin_scope == parsed.origin_scope
                        && existing.name == parsed.name
                        && existing.domain == parsed.domain
                        && existing.path == parsed.path)
                });
                let expired = parsed.expires_at.map(|e| e <= now).unwrap_or(false);
                if !expired && !parsed.value.is_empty() {
                    guard.cookies.push(parsed);
                }
            }
            guard
                .cookies
                .retain(|c| c.expires_at.map(|e| e > now).unwrap_or(true));
            let next_fp = cookie_persistence_fingerprint(&guard.cookies);
            if next_fp != guard.last_persisted_fingerprint {
                self.generation.fetch_add(1, Ordering::SeqCst);
                guard.last_persisted_fingerprint = next_fp;
                serde_json::to_string(&guard.cookies).ok()
            } else {
                None
            }
        };

        // Persist outside the mutex so Keychain I/O never blocks concurrent HTTP readers.
        if let Some(serialized) = serialized_if_changed {
            persist_cookies(&self.config_dir, &serialized);
        }
    }

    fn cookies(&self, url: &Url) -> Option<HeaderValue> {
        let now = now_epoch_secs();
        let guard = self.inner.lock().ok()?;
        let pairs: Vec<String> = guard
            .cookies
            .iter()
            .filter(|c| cookie_matches(c, url, now))
            .map(|c| format!("{}={}", c.name, c.value))
            .collect();
        if pairs.is_empty() {
            return None;
        }
        HeaderValue::from_str(&pairs.join("; ")).ok()
    }
}

#[derive(Clone)]
struct OriginPinState {
    origin: String,
    agent_auth: Option<String>,
}

pub struct FrappeHttpClient {
    session_client: reqwest::Client,
    agent_api_client: reqwest::Client,
    cookie_store: Arc<PersistentCookieStore>,
    origin_state: RwLock<Option<OriginPinState>>,
}

impl FrappeHttpClient {
    pub fn new(config_dir: PathBuf, initial_server_url: Option<String>) -> Result<Self, String> {
        let cookie_store = Arc::new(PersistentCookieStore::new(config_dir));
        let session_client = reqwest::Client::builder()
            .cookie_provider(cookie_store.clone())
            .redirect(RedirectPolicy::none())
            .connect_timeout(Duration::from_secs(CONNECT_TIMEOUT_SECS))
            .timeout(Duration::from_secs(REQUEST_TIMEOUT_SECS))
            .user_agent(concat!("FrappeMailDesktop/", env!("CARGO_PKG_VERSION"), " (macOS)"))
            .build()
            .map_err(|e| format!("Failed to construct session HTTP client: {e}"))?;

        let agent_api_client = reqwest::Client::builder()
            .redirect(RedirectPolicy::none())
            .connect_timeout(Duration::from_secs(CONNECT_TIMEOUT_SECS))
            .timeout(Duration::from_secs(REQUEST_TIMEOUT_SECS))
            .user_agent(concat!("FrappeMailDesktopAgent/", env!("CARGO_PKG_VERSION"), " (macOS)"))
            .build()
            .map_err(|e| format!("Failed to construct agent HTTP client: {e}"))?;

        let initial_state = initial_server_url
            .and_then(|raw| normalize_server_url(&raw).ok())
            .and_then(|norm| Url::parse(&norm).ok())
            .and_then(|u| url_origin(&u).ok())
            .map(|origin| {
                let agent_auth = load_agent_api_auth_for_origin(&origin);
                OriginPinState { origin, agent_auth }
            });

        Ok(Self {
            session_client,
            agent_api_client,
            cookie_store,
            origin_state: RwLock::new(initial_state),
        })
    }

    pub fn set_allowed_origin(&self, server_url: &str) -> Result<String, String> {
        let normalized = normalize_server_url(server_url)?;
        let parsed = Url::parse(&normalized).map_err(|e| format!("Invalid server URL: {e}"))?;
        let origin = url_origin(&parsed)?;
        let agent_auth = load_agent_api_auth_for_origin(&origin);
        if let Ok(mut guard) = self.origin_state.write() {
            *guard = Some(OriginPinState {
                origin: origin.clone(),
                agent_auth,
            });
        }
        Ok(origin)
    }

    pub fn clear_cookies(&self, origin: Option<&str>) {
        self.cookie_store.clear_origin(origin);
    }

    pub fn cookie_generation(&self) -> u64 {
        self.cookie_store.generation()
    }

    /// Atomically verifies `parsed_url` against the pinned origin and returns that exact origin's
    /// optional dedicated agent credential under one lock acquisition (prevents cross-origin races).
    fn assert_allowed_origin(&self, parsed_url: &Url) -> Result<Option<String>, String> {
        if parsed_url.scheme() != "http" && parsed_url.scheme() != "https" {
            return Err("Only http:// and https:// requests are permitted.".to_string());
        }
        let req_origin = url_origin(parsed_url)?;
        let snapshot = self
            .origin_state
            .read()
            .ok()
            .and_then(|g| g.clone())
            .ok_or_else(|| "No Frappe server origin is configured.".to_string())?;
        if !req_origin.eq_ignore_ascii_case(&snapshot.origin) {
            return Err(format!(
                "Blocked cross-origin HTTP request to '{req_origin}' (pinned to '{}').",
                snapshot.origin
            ));
        }
        Ok(snapshot.agent_auth)
    }

    /// Reuse only the pinned human session for Socket.IO. Never send the agent credential.
    pub fn realtime_cookie(&self, server: &str) -> Option<HeaderValue> {
        let url = Url::parse(server).ok()?.join("/socket.io/").ok()?;
        self.assert_allowed_origin(&url).ok()?;
        let cookies = self.cookie_store.cookies(&url)?;
        let sid = cookies.to_str().ok()?.split("; ").find(|pair| pair.starts_with("sid="))?;
        let mut header = HeaderValue::from_str(sid).ok()?;
        header.set_sensitive(true);
        Some(header)
    }

    pub async fn send_human_ui(&self, req: DesktopHttpRequest) -> Result<DesktopHttpResponse, String> {
        let parsed_url = Url::parse(&req.url)
            .map_err(|e| format!("Invalid request URL '{}': {e}", req.url))?;
        self.assert_allowed_origin(&parsed_url)?;

        let method = reqwest::Method::from_bytes(req.method.trim().to_ascii_uppercase().as_bytes())
            .map_err(|e| format!("Unsupported HTTP method '{}': {e}", req.method))?;

        let mut headers = HeaderMap::new();
        for (key, value) in &req.headers {
            // Security invariant: desktop human UI never sends Authorization (mcp) or caller-spoofed Cookie headers.
            if key.eq_ignore_ascii_case("authorization") || key.eq_ignore_ascii_case("cookie") {
                continue;
            }
            if let (Ok(name), Ok(val)) = (
                HeaderName::from_bytes(key.as_bytes()),
                HeaderValue::from_str(value),
            ) {
                headers.insert(name, val);
            }
        }

        self.execute_request(&self.session_client, method, parsed_url, headers, req.body)
            .await
    }

    /// Execute a typed Frappe Mail RPC directly from Rust (used by SyncEngine and local MCP data-plane).
    pub async fn call_mail_op(
        &self,
        server_url: &str,
        op_name: &str,
        method: &str,
        params: &Value,
        csrf_token: &str,
        via: &str,
        enforce_agent_guard: bool,
    ) -> Result<DesktopHttpResponse, String> {
        if enforce_agent_guard && AGENT_FORBIDDEN_OPS.contains(&op_name) {
            return Err(format!(
                "Operation '{op_name}' requires human UI interaction and is blocked for agents (GP-03)."
            ));
        }

        let base = format!(
            "{}/api/method/mailclient.mail.http.routes.{op_name}",
            server_url.trim_end_matches('/')
        );
        let mut parsed_url =
            Url::parse(&base).map_err(|e| format!("Invalid Frappe API URL: {e}"))?;
        let pinned_agent_auth = self.assert_allowed_origin(&parsed_url)?;

        let mut headers = HeaderMap::new();
        headers.insert(
            HeaderName::from_static("accept"),
            HeaderValue::from_static("application/json"),
        );

        let use_dedicated_agent_auth = if enforce_agent_guard {
            pinned_agent_auth
        } else {
            None
        };
        let used_dedicated = use_dedicated_agent_auth.is_some();

        let (client, body) = if let Some(auth_val) = use_dedicated_agent_auth {
            if let Ok(hv) = HeaderValue::from_str(&auth_val) {
                headers.insert(HeaderName::from_static("authorization"), hv);
            }
            (&self.agent_api_client, self.prepare_method_and_body(&mut parsed_url, method, params, &mut headers)?)
        } else {
            let effective_via = if enforce_agent_guard { "webmcp" } else { via };
            if let Ok(hv) = HeaderValue::from_str(effective_via) {
                headers.insert(HeaderName::from_static("x-mailclient-via"), hv);
            }
            if !csrf_token.is_empty() {
                if let Ok(hv) = HeaderValue::from_str(csrf_token) {
                    headers.insert(HeaderName::from_static("x-frappe-csrf-token"), hv);
                }
            }
            (&self.session_client, self.prepare_method_and_body(&mut parsed_url, method, params, &mut headers)?)
        };

        let req_method = reqwest::Method::from_bytes(method.trim().to_ascii_uppercase().as_bytes())
            .map_err(|e| format!("Unsupported HTTP method '{method}': {e}"))?;
        let mut resp = self
            .execute_request(client, req_method, parsed_url, headers, body)
            .await?;
        resp.used_dedicated_agent_auth = used_dedicated;
        Ok(resp)
    }

    fn prepare_method_and_body(
        &self,
        parsed_url: &mut Url,
        method: &str,
        params: &Value,
        headers: &mut HeaderMap,
    ) -> Result<Option<String>, String> {
        if method.eq_ignore_ascii_case("GET") {
            if let Some(obj) = params.as_object() {
                let mut pairs = parsed_url.query_pairs_mut();
                for (k, v) in obj {
                    if v.is_null() {
                        continue;
                    }
                    if let Some(s) = v.as_str() {
                        if !s.is_empty() {
                            pairs.append_pair(k, s);
                        }
                    } else {
                        pairs.append_pair(k, &v.to_string());
                    }
                }
            }
            Ok(None)
        } else {
            headers.insert(
                HeaderName::from_static("content-type"),
                HeaderValue::from_static("application/json"),
            );
            let encoded = serde_json::to_string(params)
                .map_err(|e| format!("Failed to serialize request params: {e}"))?;
            Ok(Some(encoded))
        }
    }

    async fn execute_request(
        &self,
        client: &reqwest::Client,
        method: reqwest::Method,
        parsed_url: Url,
        headers: HeaderMap,
        body: Option<String>,
    ) -> Result<DesktopHttpResponse, String> {
        let mut builder = client.request(method, parsed_url).headers(headers);
        if let Some(b) = body {
            builder = builder.body(b);
        }

        let response = builder
            .send()
            .await
            .map_err(|e| format!("Network request failed: {e}"))?;

        let status = response.status().as_u16();
        let ok = response.status().is_success();
        let mut resp_headers = HashMap::new();
        for (name, val) in response.headers() {
            if name == SET_COOKIE {
                continue;
            }
            if let Ok(v) = val.to_str() {
                resp_headers.insert(name.as_str().to_ascii_lowercase(), v.to_string());
            }
        }

        let body_text = response
            .text()
            .await
            .map_err(|e| format!("Failed to read HTTP response body: {e}"))?;

        Ok(DesktopHttpResponse {
            status,
            ok,
            body_text,
            headers: resp_headers,
            used_dedicated_agent_auth: false,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_frappe_sid_cookie_and_validates_rfc6265_domain() {
        let url = Url::parse("http://mailclient.localhost:18000/api/method/login").unwrap();
        let raw = "sid=abc123def; Expires=Wed, 16 Dec 2026 10:43:06 GMT; Max-Age=612000; HttpOnly; Path=/; SameSite=Lax";
        let cookie = parse_set_cookie(raw, &url).unwrap();
        assert_eq!(cookie.name, "sid");
        assert_eq!(cookie.value, "abc123def");
        assert_eq!(cookie.domain, "mailclient.localhost");
        assert!(cookie_matches(&cookie, &url, now_epoch_secs()));

        // Cross-domain cookie planting must be rejected!
        let evil = "sid=stolen; Domain=other-erp.example.com; Path=/";
        assert!(parse_set_cookie(evil, &url).is_none());

        // Single-label TLD cookie must be rejected!
        let tld = "sid=stolen; Domain=localhost.invalid";
        assert!(parse_set_cookie(tld, &url).is_none());
        assert!(!is_valid_cookie_domain_for_host("com", "erp.example.com"));
        assert!(is_valid_cookie_domain_for_host("example.com", "erp.example.com"));
    }

    #[test]
    fn pins_http_requests_to_configured_server_origin() {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-origin-test-{}", now_epoch_secs()));
        let client = FrappeHttpClient::new(tmp.clone(), Some("https://erp.cyberheld.at".to_string())).unwrap();
        let allowed = Url::parse("https://erp.cyberheld.at/api/method/ping").unwrap();
        let blocked = Url::parse("https://evil.example/steal").unwrap();
        assert!(client.assert_allowed_origin(&allowed).is_ok());
        assert!(client.assert_allowed_origin(&blocked).is_err());
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn realtime_sends_only_the_pinned_origins_sid() {
        let tmp = std::env::temp_dir().join(format!("frappe-mail-realtime-{}", now_epoch_secs()));
        let origin = "https://work.example.org";
        let client = FrappeHttpClient::new(tmp.clone(), Some(origin.to_owned())).unwrap();
        let login = Url::parse("https://work.example.org/api/method/login").unwrap();
        let headers = [
            HeaderValue::from_static("sid=human; HttpOnly; Secure; Path=/"),
            HeaderValue::from_static("user_id=alice; Secure; Path=/"),
        ];
        client.cookie_store.set_cookies(&mut headers.iter(), &login);
        let sid = client.realtime_cookie(origin).unwrap();
        assert_eq!(sid, "sid=human");
        assert!(sid.is_sensitive());
        client.set_allowed_origin("https://another.example.org").unwrap();
        assert!(client.realtime_cookie(origin).is_none());
        assert!(client.realtime_cookie("https://another.example.org").is_none());
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn persists_and_clears_session_cookies_across_restarts() {
        std::env::set_var("FRAPPE_MAIL_FILE_SESSION", "1");
        let tmp = std::env::temp_dir().join(format!("frappe-mail-cookie-test-{}", now_epoch_secs()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();

        let url = Url::parse("http://mailclient.localhost:18000/api/method/login").unwrap();
        let header = HeaderValue::from_static("sid=persisted_sid_42; Max-Age=3600; HttpOnly; Path=/");

        {
            let store = PersistentCookieStore::new(tmp.clone());
            let mut iter = std::iter::once(&header);
            store.set_cookies(&mut iter, &url);
        }

        let reloaded = PersistentCookieStore::new(tmp.clone());
        let cookie_header = reloaded.cookies(&url).expect("expected persisted cookie");
        assert_eq!(cookie_header.to_str().unwrap(), "sid=persisted_sid_42");

        reloaded.clear_origin(Some("http://mailclient.localhost:18000"));
        assert!(reloaded.cookies(&url).is_none());
        let _ = fs::remove_dir_all(&tmp);
    }
}
