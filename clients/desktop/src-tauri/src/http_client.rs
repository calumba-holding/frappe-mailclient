use reqwest::cookie::CookieStore;
use reqwest::header::{HeaderMap, HeaderName, HeaderValue, SET_COOKIE};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use url::Url;

const KEYRING_SERVICE: &str = "at.cyberheld.frappe-mailclient";
const KEYRING_ACCOUNT: &str = "session-cookies-v1";

#[derive(Debug, Clone, Serialize, Deserialize)]
struct StoredCookie {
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
}

fn now_epoch_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn use_file_only_session() -> bool {
    std::env::var("FRAPPE_MAIL_FILE_SESSION")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false)
}

fn session_file_path(config_dir: &Path) -> PathBuf {
    config_dir.join("session-cookies.json")
}

fn write_secure_file(path: &Path, content: &str) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if fs::write(path, content).is_ok() {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
        }
    }
}

fn load_persisted_cookies(config_dir: &Path) -> Vec<StoredCookie> {
    if !use_file_only_session() {
        if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
            if let Ok(secret) = entry.get_password() {
                if let Ok(parsed) = serde_json::from_str::<Vec<StoredCookie>>(&secret) {
                    return parsed;
                }
            }
        }
    }
    if let Ok(raw) = fs::read_to_string(session_file_path(config_dir)) {
        if let Ok(parsed) = serde_json::from_str::<Vec<StoredCookie>>(&raw) {
            return parsed;
        }
    }
    Vec::new()
}

fn persist_cookies(config_dir: &Path, cookies: &[StoredCookie]) {
    let Ok(serialized) = serde_json::to_string(cookies) else {
        return;
    };
    if !use_file_only_session() {
        if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
            if entry.set_password(&serialized).is_ok() {
                let _ = fs::remove_file(session_file_path(config_dir));
                return;
            }
        }
    }
    write_secure_file(&session_file_path(config_dir), &serialized);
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
    // Werkzeug / Frappe format: "Wed, 16 Dec 2026 10:43:06 GMT"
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

    let mut domain = request_host;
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
                    if !clean.is_empty() {
                        domain = clean;
                        host_only = false;
                    }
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
    req_path == cookie.path || req_path.starts_with(&format!("{}/", cookie.path.trim_end_matches('/')))
}

pub struct PersistentCookieStore {
    cookies: Mutex<Vec<StoredCookie>>,
    config_dir: PathBuf,
}

impl PersistentCookieStore {
    pub fn new(config_dir: PathBuf) -> Self {
        let now = now_epoch_secs();
        let loaded = load_persisted_cookies(&config_dir)
            .into_iter()
            .filter(|c| c.expires_at.map(|e| e > now).unwrap_or(true))
            .collect();
        Self {
            cookies: Mutex::new(loaded),
            config_dir,
        }
    }

    pub fn clear(&self) {
        if let Ok(mut guard) = self.cookies.lock() {
            guard.clear();
        }
        if !use_file_only_session() {
            if let Ok(entry) = keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT) {
                let _ = entry.delete_credential();
            }
        }
        let _ = fs::remove_file(session_file_path(&self.config_dir));
    }
}

impl CookieStore for PersistentCookieStore {
    fn set_cookies(&self, cookie_headers: &mut dyn Iterator<Item = &HeaderValue>, url: &Url) {
        let now = now_epoch_secs();
        let Ok(mut guard) = self.cookies.lock() else {
            return;
        };
        let mut changed = false;
        for header in cookie_headers {
            let Ok(raw) = header.to_str() else {
                continue;
            };
            let Some(parsed) = parse_set_cookie(raw, url) else {
                continue;
            };
            guard.retain(|existing| {
                !(existing.name == parsed.name
                    && existing.domain == parsed.domain
                    && existing.path == parsed.path)
            });
            let expired = parsed.expires_at.map(|e| e <= now).unwrap_or(false);
            if !expired && !parsed.value.is_empty() {
                guard.push(parsed);
            }
            changed = true;
        }
        if changed {
            guard.retain(|c| c.expires_at.map(|e| e > now).unwrap_or(true));
            persist_cookies(&self.config_dir, &guard);
        }
    }

    fn cookies(&self, url: &Url) -> Option<HeaderValue> {
        let now = now_epoch_secs();
        let guard = self.cookies.lock().ok()?;
        let pairs: Vec<String> = guard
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

pub struct FrappeHttpClient {
    client: reqwest::Client,
    cookie_store: Arc<PersistentCookieStore>,
}

impl FrappeHttpClient {
    pub fn new(config_dir: PathBuf) -> Result<Self, String> {
        let cookie_store = Arc::new(PersistentCookieStore::new(config_dir));
        let client = reqwest::Client::builder()
            .cookie_provider(cookie_store.clone())
            .user_agent("FrappeMailDesktop/0.1.0 (macOS)")
            .build()
            .map_err(|e| format!("Failed to construct HTTP client: {e}"))?;
        Ok(Self {
            client,
            cookie_store,
        })
    }

    pub fn clear_cookies(&self) {
        self.cookie_store.clear();
    }

    pub async fn send(&self, req: DesktopHttpRequest) -> Result<DesktopHttpResponse, String> {
        let parsed_url = Url::parse(&req.url)
            .map_err(|e| format!("Invalid request URL '{}': {e}", req.url))?;
        if parsed_url.scheme() != "http" && parsed_url.scheme() != "https" {
            return Err("Only http:// and https:// requests are permitted.".to_string());
        }

        let method = reqwest::Method::from_bytes(req.method.trim().to_ascii_uppercase().as_bytes())
            .map_err(|e| format!("Unsupported HTTP method '{}': {e}", req.method))?;

        let mut headers = HeaderMap::new();
        for (key, value) in &req.headers {
            // Security invariant: desktop app is always human_ui via session cookies, never Authorization header (mcp).
            if key.eq_ignore_ascii_case("authorization") {
                continue;
            }
            if let (Ok(name), Ok(val)) = (
                HeaderName::from_bytes(key.as_bytes()),
                HeaderValue::from_str(value),
            ) {
                headers.insert(name, val);
            }
        }

        let mut builder = self.client.request(method, parsed_url).headers(headers);
        if let Some(body) = req.body {
            builder = builder.body(body);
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
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_frappe_sid_cookie_and_matches_url() {
        let url = Url::parse("http://mailclient.localhost:18000/api/method/login").unwrap();
        let raw = "sid=abc123def; Expires=Wed, 16 Dec 2026 10:43:06 GMT; Max-Age=612000; HttpOnly; Path=/; SameSite=Lax";
        let cookie = parse_set_cookie(raw, &url).unwrap();
        assert_eq!(cookie.name, "sid");
        assert_eq!(cookie.value, "abc123def");
        assert_eq!(cookie.domain, "mailclient.localhost");
        assert_eq!(cookie.path, "/");
        assert!(cookie_matches(&cookie, &url, now_epoch_secs()));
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

        reloaded.clear();
        assert!(reloaded.cookies(&url).is_none());
        let _ = fs::remove_dir_all(&tmp);
    }
}
