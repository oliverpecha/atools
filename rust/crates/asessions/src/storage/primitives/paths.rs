//! Low-level canonical session storage primitives, validation, timestamps, and atomic I/O.

use std::env;
use std::fmt;
use std::fs::{self, DirBuilder, File, OpenOptions, Permissions};
use std::io::{Read, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

use regex::Regex;
use serde_json::Value;
use tempfile::Builder;

pub const SCHEMA_VERSION: u32 = 1;
pub const DEFAULT_SESSIONS_ROOT: &str = "/var/log/atools/sessions";
pub const VALID_STATUSES: &[&str] = &[
    "running",
    "completed",
    "failed",
    "timed_out",
    "interrupted",
];

pub fn is_valid_status(status: &str) -> bool {
    VALID_STATUSES.contains(&status)
}

#[derive(Debug, Clone)]
pub enum StorageError {
    Contract(String),
    Ambiguous(String),
}

impl fmt::Display for StorageError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            StorageError::Contract(msg) | StorageError::Ambiguous(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for StorageError {}

fn safe_id_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$").expect("valid safe_id regex")
    })
}

pub fn goose_id_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^20\d{6}_\d+$").expect("valid goose_id regex"))
}

pub fn uuid_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
            .expect("valid uuid regex")
    })
}


pub fn is_legacy_flat_test_mode() -> bool {
    env::var_os("ATOOLS_SESSION_DIR").is_some_and(|v| !v.is_empty())
}

fn isolated_sessions_root() -> PathBuf {
    if let Ok(home) = env::var("HOME") {
        let norm = home.trim().trim_end_matches('/');
        if !norm.is_empty() && norm != "/root" {
            return PathBuf::from(norm).join(".atools/sessions");
        }
    }
    PathBuf::from(DEFAULT_SESSIONS_ROOT)
}

pub fn get_sessions_root() -> Result<PathBuf, StorageError> {
    let raw = env::var("ATOOLS_SESSIONS_ROOT").unwrap_or_default();
    let trimmed = raw.trim();
    let path = if trimmed.is_empty() {
        isolated_sessions_root()
    } else {
        PathBuf::from(trimmed)
    };
    if let Ok(meta) = fs::symlink_metadata(&path) {
        if meta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Sessions root must not be a symlink: {}",
                path.display()
            )));
        }
    }
    Ok(path)
}

pub fn ensure_sessions_root() -> Result<PathBuf, StorageError> {
    let root = get_sessions_root()?;
    if let Ok(meta) = fs::symlink_metadata(&root) {
        if meta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Sessions root symlink rejected: {}",
                root.display()
            )));
        }
        if !meta.is_dir() {
            return Err(StorageError::Contract(format!(
                "Sessions root is not a directory: {}",
                root.display()
            )));
        }
    } else {
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)
            .map_err(|e| {
                StorageError::Contract(format!(
                    "Failed to secure sessions root {} with mode 0700: {e}",
                    root.display()
                ))
            })?;
    }

    fs::set_permissions(&root, Permissions::from_mode(0o700)).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to secure sessions root {} with mode 0700: {e}",
            root.display()
        ))
    })?;

    let meta = fs::symlink_metadata(&root).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to stat sessions root {}: {e}",
            root.display()
        ))
    })?;
    let mode = meta.permissions().mode() & 0o777;
    if mode != 0o700 {
        return Err(StorageError::Contract(format!(
            "Sessions root {} mode is {mode:#o}, expected 0o700",
            root.display()
        )));
    }
    fs::canonicalize(&root).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to canonicalize sessions root {}: {e}",
            root.display()
        ))
    })
}

pub fn validate_identifier(raw_id: &str, kind: &str) -> Result<String, StorageError> {
    let val = raw_id.trim();
    if val.is_empty() {
        return Err(StorageError::Contract(format!(
            "Empty session {kind} rejected"
        )));
    }
    if val.contains('/') || val.contains('\\') || val.contains("..") || val == "." {
        return Err(StorageError::Contract(format!(
            "Path traversal or separator in {kind} rejected: {val:?}"
        )));
    }
    if !safe_id_re().is_match(val) {
        return Err(StorageError::Contract(format!(
            "Invalid characters in {kind}: {val:?}"
        )));
    }
    Ok(val.to_string())
}

pub fn validate_label(raw_label: &str) -> Result<String, StorageError> {
    validate_identifier(raw_label, "label")
}

pub fn generate_canonical_id() -> String {
    let mut bytes = [0u8; 16];
    let mut ok = false;
    if let Ok(mut f) = File::open("/dev/urandom") {
        if f.read_exact(&mut bytes).is_ok() {
            ok = true;
        }
    }
    if !ok {
        if let Ok(raw) = fs::read_to_string("/proc/sys/kernel/random/uuid") {
            let hex: String = raw.trim().chars().filter(|c| c.is_ascii_hexdigit()).collect();
            if hex.len() == 32 {
                return hex.to_lowercase();
            }
        }
        // Deterministic-free fallback mixing time + pid
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let pid = std::process::id() as u128;
        let mixed = nanos ^ (pid << 64) ^ 0x9e37_79b9_7f4a_7c15_u128;
        bytes = mixed.to_le_bytes();
    }
    // UUID v4 bits
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    let mut out = String::with_capacity(32);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

fn normalize_lexical(path: &Path) -> PathBuf {
    let base = if path.is_absolute() {
        path.to_path_buf()
    } else {
        env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("/"))
            .join(path)
    };
    let mut out = PathBuf::new();
    for comp in base.components() {
        match comp {
            Component::Prefix(p) => out.push(p.as_os_str()),
            Component::RootDir => out.push(comp.as_os_str()),
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            Component::Normal(s) => out.push(s),
        }
    }
    out
}

pub fn resolve_canonical_dir(canonical_id: &str, create: bool) -> Result<PathBuf, StorageError> {
    let cid = validate_identifier(canonical_id, "canonical_id")?;
    let root = if create {
        ensure_sessions_root()?
    } else {
        get_sessions_root()?
    };

    let root_resolved = if let Ok(meta) = fs::symlink_metadata(&root) {
        if meta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Sessions root is a symlink: {}",
                root.display()
            )));
        }
        fs::canonicalize(&root).map_err(|e| {
            StorageError::Contract(format!(
                "Failed to resolve sessions root {}: {e}",
                root.display()
            ))
        })?
    } else {
        normalize_lexical(&root)
    };

    let candidate = root.join(&cid);
    if let Ok(st) = fs::symlink_metadata(&candidate) {
        if st.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Symlink session directory rejected: {}",
                candidate.display()
            )));
        }
        if !st.is_dir() {
            return Err(StorageError::Contract(format!(
                "Session path is not a directory: {}",
                candidate.display()
            )));
        }
        let resolved = fs::canonicalize(&candidate).map_err(|e| {
            StorageError::Contract(format!(
                "Failed to resolve session directory {}: {e}",
                candidate.display()
            ))
        })?;
        if resolved.parent() != Some(root_resolved.as_path()) {
            return Err(StorageError::Contract(format!(
                "Session directory escaped sessions root: {}",
                resolved.display()
            )));
        }
        return Ok(resolved);
    }

    if create {
        match DirBuilder::new()
            .recursive(false)
            .mode(0o700)
            .create(&candidate)
        {
            Ok(()) => {}
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => {
                return Err(StorageError::Contract(format!(
                    "Failed to create session directory {}: {e}",
                    candidate.display()
                )));
            }
        }
        fs::set_permissions(&candidate, Permissions::from_mode(0o700)).map_err(|e| {
            StorageError::Contract(format!(
                "Failed to chmod session directory {}: {e}",
                candidate.display()
            ))
        })?;
        if let Ok(dir_f) = OpenOptions::new().read(true).custom_flags(0).open(&root_resolved) {
            let _ = dir_f.sync_all();
        }
        let resolved = fs::canonicalize(&candidate).map_err(|e| {
            StorageError::Contract(format!(
                "Failed to resolve created session directory {}: {e}",
                candidate.display()
            ))
        })?;
        if resolved.parent() != Some(root_resolved.as_path()) {
            return Err(StorageError::Contract(format!(
                "Created session directory escaped root: {}",
                resolved.display()
            )));
        }
        return Ok(resolved);
    }

    Ok(candidate)
}

pub fn scrub_sensitive_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    static RE_AIZA: OnceLock<Regex> = OnceLock::new();
    static RE_SK: OnceLock<Regex> = OnceLock::new();
    static RE_KV: OnceLock<Regex> = OnceLock::new();
    static RE_BEARER: OnceLock<Regex> = OnceLock::new();

    let re_aiza = RE_AIZA
        .get_or_init(|| Regex::new(r"AIza[0-9A-Za-z_-]{20,}").expect("valid aiza regex"));
    let re_sk =
        RE_SK.get_or_init(|| Regex::new(r"sk-[0-9A-Za-z_-]{20,}").expect("valid sk regex"));
    let re_kv = RE_KV.get_or_init(|| {
        Regex::new(r"(?i)(GOOGLE_API_KEY|GEMINI_API_KEY|TOKEN|SECRET|PASSWORD)(\s*=\s*)[^\s]+")
            .expect("valid kv regex")
    });
    let re_bearer = RE_BEARER.get_or_init(|| {
        Regex::new(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._~+/-]+=*")
            .expect("valid bearer regex")
    });

    let s = re_aiza.replace_all(text, "[REDACTED_SECRET]");
    let s = re_sk.replace_all(&s, "[REDACTED_SECRET]");
    let s = re_kv.replace_all(&s, "${1}${2}[REDACTED_SECRET]");
    let s = re_bearer.replace_all(&s, "${1}[REDACTED_SECRET]");
    s.into_owned()
}

pub fn is_regular_non_symlink_file(path: &Path) -> Option<u64> {
    let meta = fs::symlink_metadata(path).ok()?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return None;
    }
    Some(meta.len())
}

pub fn atomic_write_text(path: &Path, content: &str, mode: u32) -> Result<(), StorageError> {
    let parent = path.parent().ok_or_else(|| {
        StorageError::Contract(format!("Path has no parent directory: {}", path.display()))
    })?;
    if let Ok(pmeta) = fs::symlink_metadata(parent) {
        if pmeta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Refusing atomic write into symlink parent: {}",
                parent.display()
            )));
        }
    }
    fs::create_dir_all(parent).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to create parent directory {}: {e}",
            parent.display()
        ))
    })?;

    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            return Err(StorageError::Contract(format!(
                "Refusing to overwrite symlink file: {}",
                path.display()
            )));
        }
    }

    let fname = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("tmp");
    let prefix = format!(".{fname}.");
    let mut tmp = Builder::new()
        .prefix(&prefix)
        .suffix(".tmp")
        .permissions(Permissions::from_mode(mode))
        .tempfile_in(parent)
        .map_err(|e| {
            StorageError::Contract(format!(
                "Failed to create temp file in {}: {e}",
                parent.display()
            ))
        })?;

    tmp.as_file()
        .set_permissions(Permissions::from_mode(mode))
        .map_err(|e| {
            StorageError::Contract(format!("Failed to chmod temp file: {e}"))
        })?;
    tmp.as_file_mut()
        .write_all(content.as_bytes())
        .map_err(|e| StorageError::Contract(format!("Failed to write temp file: {e}")))?;
    tmp.as_file()
        .sync_all()
        .map_err(|e| StorageError::Contract(format!("Failed to fsync temp file: {e}")))?;

    tmp.persist(path).map_err(|e| {
        StorageError::Contract(format!(
            "Failed to persist atomic file {}: {}",
            path.display(),
            e.error
        ))
    })?;

    if let Ok(dir_f) = File::open(parent) {
        let _ = dir_f.sync_all();
    }
    Ok(())
}

pub fn atomic_write_json(path: &Path, payload: &Value, mode: u32) -> Result<(), StorageError> {
    let mut serialized = serde_json::to_string_pretty(payload).map_err(|e| {
        StorageError::Contract(format!("Failed to serialize JSON for {}: {e}", path.display()))
    })?;
    serialized.push('\n');
    atomic_write_text(path, &serialized, mode)
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::time::{epoch_secs_to_iso, parse_utc_to_epoch};
    use serde_json::json;
    use tempfile::TempDir;

    #[test]
    fn test_validate_identifier() {
        assert_eq!(validate_identifier("abc_123-def.0", "id").unwrap(), "abc_123-def.0");
        assert!(validate_identifier("", "id").is_err());
        assert!(validate_identifier("a/b", "id").is_err());
        assert!(validate_identifier("a..b", "id").is_err());
        assert!(validate_identifier(".hidden", "id").is_err());
        assert!(validate_identifier("bad space", "id").is_err());
    }

    #[test]
    fn test_timestamps_and_epochs() {
        assert_eq!(epoch_secs_to_iso(1764835800), "2025-12-04T08:10:00Z");
        assert_eq!(
            parse_utc_to_epoch(Some(&json!("2025-12-04T08:10:00Z"))),
            Some(1764835800.0)
        );
        assert_eq!(
            parse_utc_to_epoch(Some(&json!("2026-12-04T08:10:00Z"))),
            Some(1796371800.0)
        );
        assert_eq!(
            parse_utc_to_epoch(Some(&json!("2025-12-04 08:10:00"))),
            Some(1764835800.0)
        );
        assert_eq!(
            parse_utc_to_epoch(Some(&json!("2025-12-04T03:10:00-05:00"))),
            Some(1764835800.0)
        );
        assert_eq!(
            parse_utc_to_epoch(Some(&json!(1764835800000_i64))),
            Some(1764835800.0)
        );
        assert_eq!(parse_utc_to_epoch(Some(&json!(""))), None);
    }

    #[test]
    fn test_scrub_sensitive_text() {
        let s = "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234 sk-1234567890abcdefghij1234 GOOGLE_API_KEY=secret123 Authorization: Bearer tok_abc.123==";
        let out = scrub_sensitive_text(s);
        assert!(!out.contains("AIzaSy"));
        assert!(!out.contains("sk-123456"));
        assert!(!out.contains("secret123"));
        assert!(!out.contains("tok_abc"));
        assert!(out.contains("GOOGLE_API_KEY=[REDACTED_SECRET]"));
        assert!(out.contains("Authorization: Bearer [REDACTED_SECRET]"));
    }

    #[test]
    fn test_atomic_write_and_uuid() {
        let cid = generate_canonical_id();
        assert_eq!(cid.len(), 32);
        assert!(cid.chars().all(|c| c.is_ascii_hexdigit()));

        let dir = TempDir::new().unwrap();
        let target = dir.path().join("meta.json");
        atomic_write_json(&target, &json!({"id": cid, "status": "running"}), 0o600).unwrap();
        let mode = fs::symlink_metadata(&target).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }
}
