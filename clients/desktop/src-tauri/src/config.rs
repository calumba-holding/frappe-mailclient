use serde::{Deserialize, Serialize};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use url::Url;

const MAX_RECENT_URLS: usize = 6;
const KEYRING_SERVICE: &str = "at.cyberheld.frappe-mailclient";
const AGENT_AUTH_ACCOUNT: &str = "agent-api-auth-v1";

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ServerConfig {
    pub server_url: String,
    pub recent_urls: Vec<String>,
}

pub fn ensure_private_dir(dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| format!("Failed to create config directory: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700));
    }
    Ok(())
}

pub fn write_private_file(path: &Path, content: &[u8]) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        ensure_private_dir(parent)?;
    }
    let tmp_path = path.with_extension(format!("tmp.{}", std::process::id()));
    let mut opts = OpenOptions::new();
    opts.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut file = opts
        .open(&tmp_path)
        .map_err(|e| format!("Failed to open private file: {e}"))?;
    file.write_all(content)
        .and_then(|_| file.sync_all())
        .map_err(|e| format!("Failed to write private file: {e}"))?;
    fs::rename(&tmp_path, path).map_err(|e| format!("Failed to commit private file: {e}"))?;
    Ok(())
}

pub fn is_loopback_host(host: &str) -> bool {
    let lower = host.trim().to_ascii_lowercase();
    lower == "localhost"
        || lower == "127.0.0.1"
        || lower == "::1"
        || lower == "[::1]"
        || lower.ends_with(".localhost")
}

pub fn url_origin(parsed: &Url) -> Result<String, String> {
    let host = parsed
        .host_str()
        .ok_or_else(|| "URL is missing a hostname.".to_string())?;
    let mut origin = format!("{}://{host}", parsed.scheme());
    if let Some(port) = parsed.port() {
        origin.push(':');
        origin.push_str(&port.to_string());
    }
    Ok(origin)
}

pub fn normalize_server_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("Server URL cannot be empty.".to_string());
    }
    let lower = trimmed.to_ascii_lowercase();
    let candidate = if trimmed.contains("://") {
        trimmed.to_string()
    } else if lower.starts_with("localhost")
        || lower.starts_with("127.0.0.1")
        || lower.contains(".localhost")
    {
        format!("http://{trimmed}")
    } else {
        format!("https://{trimmed}")
    };

    let parsed = Url::parse(&candidate)
        .map_err(|_| "Enter a valid https:// Frappe server URL.".to_string())?;
    if parsed.scheme() != "http" && parsed.scheme() != "https" {
        return Err("Only https:// (or local loopback http://) Frappe servers are supported.".to_string());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "Server URL is missing a hostname.".to_string())?;

    if parsed.scheme() == "http" && !is_loopback_host(host) {
        return Err("Remote Frappe servers must use https:// to protect session credentials.".to_string());
    }

    url_origin(&parsed)
}

fn config_file_path(config_dir: &Path) -> PathBuf {
    config_dir.join("server.json")
}

pub fn load_server_config(config_dir: &Path) -> ServerConfig {
    let path = config_file_path(config_dir);
    let Ok(raw) = fs::read_to_string(path) else {
        return ServerConfig::default();
    };
    let mut cfg: ServerConfig = serde_json::from_str(&raw).unwrap_or_default();
    if let Ok(norm) = normalize_server_url(&cfg.server_url) {
        cfg.server_url = norm;
    } else {
        cfg.server_url.clear();
    }
    cfg.recent_urls = cfg
        .recent_urls
        .into_iter()
        .filter_map(|u| normalize_server_url(&u).ok())
        .collect();
    cfg
}

pub fn save_server_url(config_dir: &Path, raw_url: &str) -> Result<ServerConfig, String> {
    let normalized = normalize_server_url(raw_url)?;
    let mut cfg = load_server_config(config_dir);
    cfg.server_url = normalized.clone();
    cfg.recent_urls.retain(|u| u != &normalized);
    cfg.recent_urls.insert(0, normalized);
    cfg.recent_urls.truncate(MAX_RECENT_URLS);

    let json = serde_json::to_string_pretty(&cfg)
        .map_err(|e| format!("Failed to serialize server config: {e}"))?;
    write_private_file(&config_file_path(config_dir), json.as_bytes())?;
    Ok(cfg)
}

/// The profile the user last signed in as. Offline startup opens only this scope, never the
/// newest snapshot of whichever user happened to sync last.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LastProfile {
    pub server_url: String,
    pub user: String,
}

fn last_profile_path(config_dir: &Path) -> PathBuf {
    config_dir.join("last-profile.json")
}

pub fn save_last_profile(config_dir: &Path, profile: &LastProfile) -> Result<(), String> {
    let json = serde_json::to_string(profile).map_err(|e| format!("Failed to serialize last profile: {e}"))?;
    write_private_file(&last_profile_path(config_dir), json.as_bytes())
}

pub fn load_last_profile(config_dir: &Path) -> Option<LastProfile> {
    let raw = fs::read_to_string(last_profile_path(config_dir)).ok()?;
    serde_json::from_str(&raw).ok()
}

pub fn forget_last_profile(config_dir: &Path) {
    let _ = fs::remove_file(last_profile_path(config_dir));
}

pub fn load_agent_api_auth_for_origin(origin: &str) -> Option<String> {
    let normalized_origin = normalize_server_url(origin).ok()?;
    if let Ok(env_val) = std::env::var("FRAPPE_MAIL_AGENT_AUTH") {
        let trimmed = env_val.trim();
        if !trimmed.is_empty() {
            // Only attach the env credential when FRAPPE_MAIL_AGENT_ORIGIN explicitly matches this server.
            if let Ok(env_origin) = std::env::var("FRAPPE_MAIL_AGENT_ORIGIN") {
                if normalize_server_url(&env_origin)
                    .map(|o| o.eq_ignore_ascii_case(&normalized_origin))
                    .unwrap_or(false)
                {
                    return Some(trimmed.to_string());
                }
            }
        }
    }
    if cfg!(test) {
        return None;
    }
    let scoped_account = format!("{AGENT_AUTH_ACCOUNT}|{normalized_origin}");
    let entry = keyring::Entry::new(KEYRING_SERVICE, &scoped_account).ok()?;
    let val = entry.get_password().ok()?;
    let trimmed = val.trim();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_remote_https_and_rejects_remote_cleartext_http() {
        assert_eq!(
            normalize_server_url("erp.cyberheld.at").unwrap(),
            "https://erp.cyberheld.at"
        );
        assert_eq!(
            normalize_server_url("https://erp.cyberheld.at/mailclient").unwrap(),
            "https://erp.cyberheld.at"
        );
        assert_eq!(
            normalize_server_url("mailclient.localhost:18000/mailclient").unwrap(),
            "http://mailclient.localhost:18000"
        );
        assert_eq!(
            normalize_server_url("http://127.0.0.1:8000/app").unwrap(),
            "http://127.0.0.1:8000"
        );
        assert!(normalize_server_url("http://erp.cyberheld.at").is_err());
        assert!(normalize_server_url("ftp://erp.cyberheld.at").is_err());
        assert!(normalize_server_url("   ").is_err());
    }
}
