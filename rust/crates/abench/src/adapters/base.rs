//! Adapter trait, credential loader, and NVIDIA 404 catalog.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde_json::{Map, Value};

use crate::schema::{AdapterResult, RunSpec, SuiteConfig};
use crate::util::{num_i, py_float, py_splitlines, py_str, python_run};

pub type HeartbeatFn<'a> = dyn Fn(&str, i64, i64, i64) + Send + Sync + 'a;

/// Heartbeat interval in seconds. Missing values default to 30.
/// Non-finite and non-positive values are rejected so `Duration` construction cannot abort.
pub fn finite_heartbeat_secs(raw: Option<&Value>) -> Result<f64, String> {
    let v = match raw {
        None => 30.0,
        Some(v) => py_float(v)?,
    };
    if !v.is_finite() || v <= 0.0 {
        Err(format!(
            "heartbeat_sec must be a finite number > 0 (got {v})"
        ))
    } else {
        Ok(v)
    }
}

pub trait Adapter: Send + Sync {
    fn name(&self) -> &'static str;
    fn preflight(&self, _spec: &RunSpec) -> (bool, String) {
        (true, "ok".into())
    }
    fn run(
        &self,
        suite: &SuiteConfig,
        spec: &RunSpec,
        staged_prompt: &str,
        work_dir: &Path,
        heartbeat: Option<&HeartbeatFn<'_>>,
    ) -> AdapterResult;
}

const FALLBACK_404: &[&str] = &["google/gemma-3-12b-it", "google/gemma-3-4b-it"];

const NVIDIA_SCRIPT: &str = r#"
import sys
try:
    from router.model_resolver import _NVIDIA_ENDPOINT_404_MODELS
except Exception:
    sys.exit(1)
sys.stdout.write("\n".join(str(m).strip().lower() for m in _NVIDIA_ENDPOINT_404_MODELS))
"#;

pub fn get_nvidia_404_models() -> &'static HashSet<String> {
    static CACHE: OnceLock<HashSet<String>> = OnceLock::new();
    CACHE.get_or_init(|| match python_run(NVIDIA_SCRIPT, b"") {
        Ok((status, stdout, _)) if status.success() => stdout
            .lines()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect(),
        _ => FALLBACK_404.iter().map(|s| (*s).to_string()).collect(),
    })
}

pub fn is_known_nvidia_404(model: &str) -> bool {
    let m = model.trim();
    let bare = if let Some(rest) = m.strip_prefix("nvidia:") {
        rest.trim().to_ascii_lowercase()
    } else if let Some(rest) = m.strip_prefix("nvidia_nim/") {
        rest.trim().to_ascii_lowercase()
    } else {
        return false;
    };
    get_nvidia_404_models().contains(&bare)
}

pub fn load_secret_from_env_or_dotenv(
    names: &[String],
    dotenv_path: Option<&Path>,
) -> Option<String> {
    for name in names {
        if let Ok(val) = std::env::var(name) {
            let val = val.trim();
            if !val.is_empty() {
                return Some(val.to_string());
            }
        }
    }
    let owned = match dotenv_path {
        Some(p) => p.to_path_buf(),
        None => {
            PathBuf::from(std::env::var("ATOOLS_ENV_FILE").unwrap_or_else(|_| "/root/.env".into()))
        }
    };
    if !owned.is_file() {
        return None;
    }
    let text = fs::read(&owned).ok()?;
    let text = String::from_utf8_lossy(&text);
    for raw in py_splitlines(&text) {
        let mut s = raw.trim();
        if let Some(rest) = s.strip_prefix("export ") {
            s = rest.trim_start();
        }
        if !s.contains('=') || s.starts_with('#') {
            continue;
        }
        let (k, v) = s.split_once('=')?;
        if !names.iter().any(|n| n == k.trim()) {
            continue;
        }
        let mut v = v.trim().to_string();
        let bytes = v.as_bytes();
        if bytes.len() >= 2
            && (bytes[0] == b'\'' || bytes[0] == b'"')
            && bytes[0] == bytes[bytes.len() - 1]
        {
            v = v[1..v.len() - 1].to_string();
        }
        if !v.is_empty() {
            return Some(v);
        }
    }
    None
}

pub(crate) fn nvidia_404_result(model: &str, include_mode: Option<&str>) -> AdapterResult {
    let mut extra = Map::new();
    extra.insert("pre_filtered_404".into(), Value::Bool(true));
    extra.insert("http_status".into(), num_i(404));
    if let Some(mode) = include_mode {
        extra.insert("mode".into(), Value::String(mode.to_string()));
    }
    AdapterResult {
        ok: false,
        exit_code: 404,
        error: Some(format!(
            "NVIDIA NIM endpoint HTTP 404 (pre-filtered via model_resolver): {model}"
        )),
        extra_meta: extra,
        ..AdapterResult::default()
    }
}

pub(crate) fn workspace_source(suite: &SuiteConfig, spec: &RunSpec) -> Option<String> {
    if let Some(v) = spec.params.get("workspace") {
        if crate::util::py_truthy(v) {
            return Some(py_str(v));
        }
    }
    suite.artifact.as_ref().and_then(|art| {
        if art.attach_mode == "workspace_copy" {
            Some(art.path.clone())
        } else {
            None
        }
    })
}

pub(crate) fn copy_workspace_src(src_raw: &str, ws_dir: &Path) -> Result<(), String> {
    let src = PathBuf::from(src_raw);
    if src.is_dir() {
        crate::util::copy_tree(&src, ws_dir).map_err(|e| e.to_string())
    } else if src.is_file() {
        let name = src
            .file_name()
            .ok_or_else(|| format!("bad workspace file: {src_raw}"))?;
        fs::copy(&src, ws_dir.join(name))
            .map(|_| ())
            .map_err(|e| e.to_string())
    } else {
        Ok(())
    }
}
