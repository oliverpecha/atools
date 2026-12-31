//! Hermetic 3-root FHS resolution, 0o700 fallback, and lifecycle metadata.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

use astore::meta_lifecycle::{
    load_lifecycle_records, sessions_for_artifact, sweep_expired_records,
    sweep_expired_records_in_dir, LifecycleRecord, LifecycleState,
};
use astore::multi_uid::session_meta_dirs;
use atools_core::sessions_root::{
    ensure_three_root_layout, resolve_config_dir, resolve_log_dir, resolve_sessions_root,
    resolve_state_dir, state_subdir, STATE_LAYOUT_SUBDIRS,
};
use serde_json::json;
use tempfile::TempDir;

static ENV_LOCK: Mutex<()> = Mutex::new(());

fn env_guard() -> MutexGuard<'static, ()> {
    ENV_LOCK.lock().unwrap_or_else(|err| err.into_inner())
}

struct EnvRestore {
    pairs: Vec<(&'static str, Option<String>)>,
}

impl EnvRestore {
    fn capture(keys: &[&'static str]) -> Self {
        Self {
            pairs: keys.iter().map(|k| (*k, std::env::var(k).ok())).collect(),
        }
    }
}

impl Drop for EnvRestore {
    fn drop(&mut self) {
        for (key, value) in self.pairs.drain(..) {
            match value {
                Some(v) => std::env::set_var(key, v),
                None => std::env::remove_var(key),
            }
        }
    }
}

const ENV_KEYS: &[&str] = &[
    "ATOOLS_STATE_DIR",
    "ATOOLS_LOG_DIR",
    "ATOOLS_CONFIG_DIR",
    "ATOOLS_SESSIONS_ROOT",
    "ATOOLS_SESSION_DIR",
    "ATOOLS_CONFIG",
    "ATOOLS_ROUTER_CONFIG",
    "ATOOLS_PODS_ROOT",
    "HOME",
    "XDG_STATE_HOME",
];

fn isolate_env() -> EnvRestore {
    let saved = EnvRestore::capture(ENV_KEYS);
    for key in ENV_KEYS {
        std::env::remove_var(key);
    }
    saved
}

fn mode_of(path: &Path) -> u32 {
    fs::metadata(path).unwrap().permissions().mode() & 0o777
}

fn write_meta(dir: &Path, rec: &LifecycleRecord) {
    let sdir = dir.join(&rec.id);
    fs::create_dir_all(&sdir).unwrap();
    let mut data = serde_json::Map::new();
    data.insert("id".into(), json!(rec.id));
    data.insert("session".into(), json!(rec.id));
    rec.apply_to_map(&mut data);
    fs::write(
        sdir.join("meta.json"),
        serde_json::to_string_pretty(&serde_json::Value::Object(data)).unwrap(),
    )
    .unwrap();
}

fn proc_euid() -> u32 {
    fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|text| {
            text.lines()
                .find(|l| l.starts_with("Uid:"))
                .and_then(|l| l.split_whitespace().nth(2)?.parse().ok())
        })
        .unwrap_or(0)
}

#[test]
fn three_root_resolution_honors_env_and_layout() {
    let _g = env_guard();
    let _restore = isolate_env();
    let tmp = TempDir::new().unwrap();
    let state = tmp.path().join("state");
    let log = tmp.path().join("log");
    let config = tmp.path().join("config");
    std::env::set_var("ATOOLS_STATE_DIR", &state);
    std::env::set_var("ATOOLS_LOG_DIR", &log);
    std::env::set_var("ATOOLS_CONFIG_DIR", &config);

    assert_eq!(resolve_state_dir(), state);
    assert_eq!(resolve_log_dir(), log);
    assert_eq!(resolve_config_dir(), config);
    assert_eq!(resolve_sessions_root(), state.join("sessions"));
    for sub in STATE_LAYOUT_SUBDIRS {
        assert_eq!(state_subdir(sub), state.join(sub));
    }
}

#[test]
fn hermetic_fallback_creates_0700_dirs() {
    let _g = env_guard();
    let _restore = isolate_env();
    let tmp = TempDir::new().unwrap();
    std::env::set_var("HOME", tmp.path());

    if proc_euid() != 0 {
        assert_eq!(resolve_state_dir(), tmp.path().join(".atools"));
        assert_eq!(resolve_log_dir(), tmp.path().join(".atools/log"));
        assert_eq!(resolve_config_dir(), tmp.path().join(".atools"));
    } else {
        let state = tmp.path().join("state");
        let log = tmp.path().join("log");
        let config = tmp.path().join("config");
        std::env::set_var("ATOOLS_STATE_DIR", &state);
        std::env::set_var("ATOOLS_LOG_DIR", &log);
        std::env::set_var("ATOOLS_CONFIG_DIR", &config);
    }

    let state = resolve_state_dir();
    let log = resolve_log_dir();
    let config = resolve_config_dir();
    ensure_three_root_layout().expect("ensure 3-root layout");
    for path in [
        state.clone(),
        state.join("sessions"),
        state.join("artifacts"),
        state.join("tasks"),
        state.join("runs"),
        state.join("pods"),
        state.join("retrievers"),
        log,
        config,
    ] {
        assert!(path.is_dir(), "missing {}", path.display());
        assert_eq!(mode_of(&path), 0o700, "mode for {}", path.display());
    }
}

#[test]
fn multi_uid_discovers_unified_state_sessions() {
    let _g = env_guard();
    let _restore = isolate_env();
    let tmp = TempDir::new().unwrap();
    let state = tmp.path().join("state");
    fs::create_dir_all(state.join("sessions")).unwrap();
    std::env::set_var("ATOOLS_STATE_DIR", &state);
    std::env::set_var("HOME", tmp.path());

    let dirs: Vec<PathBuf> = session_meta_dirs().into_iter().map(|(p, _)| p).collect();
    assert!(
        dirs.iter().any(|p| p == &state.join("sessions")),
        "session_meta_dirs missing unified state sessions: {dirs:?}"
    );
}

#[test]
fn artifact_id_points_n_sessions_to_one_artifact() {
    let records = vec![
        LifecycleRecord {
            id: "sess-a".into(),
            artifact_id: Some("art-1".into()),
            role: Some("worker".into()),
            ..LifecycleRecord::default()
        },
        LifecycleRecord {
            id: "sess-b".into(),
            artifact_id: Some("art-1".into()),
            role: Some("worker".into()),
            ..LifecycleRecord::default()
        },
        LifecycleRecord {
            id: "sess-c".into(),
            artifact_id: Some("art-2".into()),
            ..LifecycleRecord::default()
        },
    ];
    let grouped = sessions_for_artifact(&records, "art-1");
    assert_eq!(grouped.len(), 2);
    assert_eq!(grouped[0].id, "sess-a");
    assert_eq!(grouped[1].id, "sess-b");
}

#[test]
fn role_is_retained_across_parse_and_sweep() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    fs::create_dir_all(&root).unwrap();
    let rec = LifecycleRecord {
        id: "role-keep".into(),
        expires_at: Some(10),
        starred: false,
        role: Some("implementer".into()),
        artifact_id: Some("art-role".into()),
        schema_ver: 1,
        ..LifecycleRecord::default()
    };
    write_meta(&root, &rec);

    let loaded = load_lifecycle_records(&root).unwrap();
    assert_eq!(loaded.len(), 1);
    assert_eq!(loaded[0].role.as_deref(), Some("implementer"));

    let archived = sweep_expired_records_in_dir(&root, Some(20)).unwrap();
    assert_eq!(archived, 1);
    let after = load_lifecycle_records(&root).unwrap();
    assert_eq!(after[0].lifecycle, LifecycleState::Archived);
    assert_eq!(after[0].role.as_deref(), Some("implementer"));
    assert_eq!(after[0].artifact_id.as_deref(), Some("art-role"));
}

#[test]
fn expires_at_archives_unstarred_and_starred_is_exempt() {
    let mut records = vec![
        LifecycleRecord {
            id: "exp-plain".into(),
            expires_at: Some(100),
            starred: false,
            role: Some("worker".into()),
            ..LifecycleRecord::default()
        },
        LifecycleRecord {
            id: "exp-star".into(),
            expires_at: Some(100),
            starred: true,
            role: Some("worker".into()),
            ..LifecycleRecord::default()
        },
        LifecycleRecord {
            id: "fresh".into(),
            expires_at: Some(500),
            starred: false,
            ..LifecycleRecord::default()
        },
    ];
    assert!(!records[0].starred);
    let n = sweep_expired_records(&mut records, 200);
    assert_eq!(n, 1);
    assert_eq!(records[0].lifecycle, LifecycleState::Archived);
    assert_eq!(records[1].lifecycle, LifecycleState::Active);
    assert!(records[1].starred);
    assert_eq!(records[2].lifecycle, LifecycleState::Active);
    assert_eq!(records[0].role.as_deref(), Some("worker"));
}

#[test]
fn missing_starred_defaults_to_false() {
    let rec = LifecycleRecord::from_map(&serde_json::Map::from_iter([(
        "id".into(),
        json!("plain"),
    )]));
    assert!(!rec.starred);
    assert_eq!(rec.schema_ver, 1);
    assert_eq!(rec.lifecycle, LifecycleState::Active);
}
