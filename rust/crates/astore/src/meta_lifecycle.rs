//! Session pointer, lifecycle, starred, and expiry metadata.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Map, Value};

/// Session retention class: ephemeral, active, or archived.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LifecycleState {
    Ephemeral,
    Active,
    Archived,
}

impl LifecycleState {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ephemeral => "ephemeral",
            Self::Active => "active",
            Self::Archived => "archived",
        }
    }

    pub fn parse(raw: &str) -> Self {
        match raw.trim().to_ascii_lowercase().as_str() {
            "ephemeral" => Self::Ephemeral,
            "archived" => Self::Archived,
            _ => Self::Active,
        }
    }
}

/// Pointer/lifecycle fields stored alongside session metadata.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LifecycleRecord {
    pub id: String,
    pub lifecycle: LifecycleState,
    pub expires_at: Option<i64>,
    pub starred: bool,
    pub artifact_id: Option<String>,
    pub role: Option<String>,
    pub schema_ver: u64,
}

impl Default for LifecycleRecord {
    fn default() -> Self {
        Self {
            id: String::new(),
            lifecycle: LifecycleState::Active,
            expires_at: None,
            starred: false,
            artifact_id: None,
            role: None,
            schema_ver: 1,
        }
    }
}

fn opt_string(value: Option<&Value>) -> Option<String> {
    value
        .and_then(|v| v.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

fn opt_i64(value: Option<&Value>) -> Option<i64> {
    match value {
        Some(Value::Number(n)) => n.as_i64().or_else(|| n.as_u64().map(|u| u as i64)),
        Some(Value::String(s)) => s.trim().parse().ok(),
        _ => None,
    }
}

fn starred_flag(value: Option<&Value>) -> bool {
    match value {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_i64().is_some_and(|v| v != 0),
        Some(Value::String(s)) => matches!(s.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"),
        _ => false,
    }
}

impl LifecycleRecord {
    /// Parse lifecycle fields from a metadata object. Missing `starred` defaults to false.
    pub fn from_map(data: &Map<String, Value>) -> Self {
        let id = opt_string(data.get("id"))
            .or_else(|| opt_string(data.get("session")))
            .or_else(|| opt_string(data.get("label")))
            .unwrap_or_default();
        let lifecycle = data
            .get("lifecycle")
            .or_else(|| data.get("state"))
            .and_then(|v| v.as_str())
            .map(LifecycleState::parse)
            .unwrap_or(LifecycleState::Active);
        let schema_ver = data
            .get("schema_ver")
            .or_else(|| data.get("schema_version"))
            .and_then(|v| v.as_u64())
            .unwrap_or(1);
        Self {
            id,
            lifecycle,
            expires_at: opt_i64(data.get("expires_at")),
            starred: starred_flag(data.get("starred")),
            artifact_id: opt_string(data.get("artifact_id")),
            role: opt_string(data.get("role")),
            schema_ver,
        }
    }

    pub fn from_value(value: &Value) -> Option<Self> {
        value.as_object().map(Self::from_map)
    }

    /// Write lifecycle fields into `data` without dropping unrelated keys such as `role`.
    pub fn apply_to_map(&self, data: &mut Map<String, Value>) {
        data.insert("lifecycle".into(), json!(self.lifecycle.as_str()));
        match self.expires_at {
            Some(ts) => {
                data.insert("expires_at".into(), json!(ts));
            }
            None => {
                data.remove("expires_at");
            }
        }
        data.insert("starred".into(), json!(self.starred));
        match &self.artifact_id {
            Some(id) => {
                data.insert("artifact_id".into(), json!(id));
            }
            None => {
                data.remove("artifact_id");
            }
        }
        if let Some(role) = &self.role {
            data.insert("role".into(), json!(role));
        }
        data.insert("schema_ver".into(), json!(self.schema_ver));
    }

    pub fn is_expired(&self, now: i64) -> bool {
        !self.starred && self.expires_at.is_some_and(|ts| ts <= now)
    }
}

/// Sessions that share one `artifact_id` (`N` sessions -> `1` artifact).
pub fn sessions_for_artifact<'a>(
    records: &'a [LifecycleRecord],
    artifact_id: &str,
) -> Vec<&'a LifecycleRecord> {
    records
        .iter()
        .filter(|rec| rec.artifact_id.as_deref() == Some(artifact_id))
        .collect()
}

/// Archive expired unstarred records. `starred: true` is exempt from `expires_at`.
pub fn sweep_expired_records(records: &mut [LifecycleRecord], now: i64) -> usize {
    let mut archived = 0;
    for rec in records.iter_mut() {
        if rec.lifecycle != LifecycleState::Archived && rec.is_expired(now) {
            rec.lifecycle = LifecycleState::Archived;
            archived += 1;
        }
    }
    archived
}

fn now_epoch() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn meta_paths(dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let Ok(rd) = fs::read_dir(dir) else {
        return out;
    };
    for ent in rd.flatten() {
        let path = ent.path();
        let meta = if path.is_dir() {
            path.join("meta.json")
        } else {
            path
        };
        if meta.is_file() && meta.extension().and_then(|s| s.to_str()) == Some("json") {
            out.push(meta);
        }
    }
    out
}

/// Load lifecycle records from a sessions directory of `meta.json` files.
pub fn load_lifecycle_records(dir: &Path) -> io::Result<Vec<LifecycleRecord>> {
    let mut out = Vec::new();
    for path in meta_paths(dir) {
        let text = fs::read_to_string(&path)?;
        let Ok(value) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        if let Some(rec) = LifecycleRecord::from_value(&value) {
            out.push(rec);
        }
    }
    Ok(out)
}

/// Sweep expired records on disk, preserving `role` and other metadata keys.
pub fn sweep_expired_records_in_dir(dir: &Path, now: Option<i64>) -> io::Result<usize> {
    let now = now.unwrap_or_else(now_epoch);
    let mut archived = 0;
    for path in meta_paths(dir) {
        let text = fs::read_to_string(&path)?;
        let Ok(Value::Object(mut data)) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        let mut rec = LifecycleRecord::from_map(&data);
        if rec.lifecycle != LifecycleState::Archived && rec.is_expired(now) {
            rec.lifecycle = LifecycleState::Archived;
            rec.apply_to_map(&mut data);
            let mut serialized = serde_json::to_string_pretty(&Value::Object(data))
                .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
            serialized.push('\n');
            fs::write(&path, serialized)?;
            archived += 1;
        }
    }
    Ok(archived)
}
