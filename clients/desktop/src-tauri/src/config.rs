use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use url::Url;

const MAX_RECENT_URLS: usize = 6;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ServerConfig {
    pub server_url: String,
    pub recent_urls: Vec<String>,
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
        .map_err(|_| "Enter a valid http:// or https:// Frappe server URL.".to_string())?;
    if parsed.scheme() != "http" && parsed.scheme() != "https" {
        return Err("Only http:// and https:// Frappe servers are supported.".to_string());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "Server URL is missing a hostname.".to_string())?;

    let mut origin = format!("{}://{host}", parsed.scheme());
    if let Some(port) = parsed.port() {
        origin.push(':');
        origin.push_str(&port.to_string());
    }
    Ok(origin)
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

    fs::create_dir_all(config_dir)
        .map_err(|e| format!("Failed to create config directory: {e}"))?;
    let json = serde_json::to_string_pretty(&cfg)
        .map_err(|e| format!("Failed to serialize server config: {e}"))?;
    fs::write(config_file_path(config_dir), json)
        .map_err(|e| format!("Failed to write server config: {e}"))?;
    Ok(cfg)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_remote_and_local_urls() {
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
        assert!(normalize_server_url("ftp://erp.cyberheld.at").is_err());
        assert!(normalize_server_url("   ").is_err());
    }
}
