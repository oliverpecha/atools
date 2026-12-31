//! Shared sessions-root, 3-root FHS, and Telegram wiretap path resolution.

use std::env;
use std::fs;
use std::io;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::path::{Path, PathBuf};

use serde_json::Value;

pub const DEFAULT_SESSIONS_ROOT: &str = "/var/log/atools/sessions";
pub const DEFAULT_TELEGRAM_AUDIT_LOG: &str = "/var/log/atools/telegram_wiretap.jsonl";
pub const DEFAULT_ENV_FILE: &str = "/root/.env";
pub const DEFAULT_STATE_DIR: &str = "/var/lib/atools";
pub const DEFAULT_LOG_DIR: &str = "/var/log/atools";
pub const DEFAULT_CONFIG_DIR: &str = "/etc/atools";
pub const STATE_LAYOUT_SUBDIRS: &[&str] =
    &["sessions", "artifacts", "tasks", "runs", "pods", "retrievers"];

/// Parse the effective UID from a `/proc/*/status` dump.
///
/// The `Uid:` line is `Uid: <real> <effective> <saved> <fs>`. The effective UID
/// is the second numeric field.
pub fn parse_euid_from_proc_status(status: &str) -> Option<u32> {
    for line in status.lines() {
        let mut fields = line.split_whitespace();
        if fields.next() != Some("Uid:") {
            continue;
        }
        let nums: Vec<&str> = fields.collect();
        if nums.len() >= 2 {
            return nums[1].parse().ok();
        }
        return nums.first()?.parse().ok();
    }
    None
}

fn nonempty_trimmed(raw: &str) -> Option<&str> {
    let trimmed = raw.trim();
    if trimmed.is_empty() { None } else { Some(trimmed) }
}

fn env_nonempty(key: &str) -> Option<String> {
    env::var(key).ok().and_then(|v| nonempty_trimmed(&v).map(str::to_string))
}

fn normalized_home(home: Option<&str>) -> Option<String> {
    let raw = home?;
    let norm = raw.trim().trim_end_matches('/');
    if norm.is_empty() { None } else { Some(norm.to_string()) }
}

fn expand_leading_tilde(raw: &str, home: Option<&str>) -> PathBuf {
    let Some(home) = normalized_home(home) else {
        return PathBuf::from(raw);
    };
    if raw == "~" {
        return PathBuf::from(home);
    }
    if let Some(rest) = raw.strip_prefix("~/") {
        return PathBuf::from(home).join(rest);
    }
    PathBuf::from(raw)
}

fn active_config_path(home: Option<&str>) -> Option<PathBuf> {
    for key in ["ATOOLS_CONFIG", "ATOOLS_ROUTER_CONFIG"] {
        if let Some(raw) = env_nonempty(key) {
            return Some(expand_leading_tilde(&raw, home));
        }
    }
    let home = normalized_home(home)?;
    Some(PathBuf::from(home).join(".atools/arouter/config.json"))
}

fn configured_sessions_root(home: Option<&str>) -> Option<PathBuf> {
    let path = active_config_path(home)?;
    let text = fs::read_to_string(path).ok()?;
    let value: Value = serde_json::from_str(&text).ok()?;
    let raw = value.get("sessions_root")?.as_str()?;
    let trimmed = nonempty_trimmed(raw)?;
    Some(expand_leading_tilde(trimmed, home))
}

fn read_euid() -> Option<u32> {
    let text = fs::read_to_string("/proc/self/status").ok()?;
    parse_euid_from_proc_status(&text)
}

fn resolve_fallback(home: Option<&str>, xdg_state_home: Option<&str>, euid: Option<u32>) -> PathBuf {
    if let Some(norm) = normalized_home(home) {
        if norm != "/root" {
            return PathBuf::from(norm).join(".atools/sessions");
        }
    }
    if let Some(uid) = euid {
        if uid != 0 {
            if let Some(xdg) = xdg_state_home.and_then(nonempty_trimmed) {
                return PathBuf::from(xdg).join("atools/sessions");
            }
            return PathBuf::from(format!("/tmp/atools-sessions-{uid}"));
        }
    }
    PathBuf::from(DEFAULT_SESSIONS_ROOT)
}

/// Resolve the sessions root with env, config, HOME, then effective-UID fallbacks.
pub fn resolve_sessions_root() -> PathBuf {
    if let Some(explicit) = env_nonempty("ATOOLS_SESSIONS_ROOT") {
        return PathBuf::from(explicit);
    }
    if env_nonempty("ATOOLS_STATE_DIR").is_some() {
        return state_sessions_dir();
    }
    let home = env::var("HOME").ok();
    if let Some(configured) = configured_sessions_root(home.as_deref()) {
        return configured;
    }
    let xdg = env::var("XDG_STATE_HOME").ok();
    resolve_fallback(home.as_deref(), xdg.as_deref(), read_euid())
}

fn euid_is_root() -> bool {
    read_euid() == Some(0)
}

fn home_atools_dir() -> Option<PathBuf> {
    normalized_home(env::var("HOME").ok().as_deref())
        .filter(|n| n != "/root")
        .map(|n| PathBuf::from(n).join(".atools"))
}

fn nonroot_state_fallback() -> PathBuf {
    if let Some(base) = home_atools_dir() {
        return base;
    }
    if let Some(xdg) = env_nonempty("XDG_STATE_HOME") {
        return PathBuf::from(xdg).join("atools");
    }
    PathBuf::from(format!("/tmp/atools-state-{}", read_euid().unwrap_or(0)))
}

fn resolve_fhs_dir(env_key: &str, default: &str, nonroot: PathBuf) -> PathBuf {
    if let Some(explicit) = env_nonempty(env_key) {
        return expand_leading_tilde(&explicit, env::var("HOME").ok().as_deref());
    }
    if euid_is_root() { PathBuf::from(default) } else { nonroot }
}

/// Resolve `ATOOLS_STATE_DIR` (default `/var/lib/atools`).
pub fn resolve_state_dir() -> PathBuf {
    resolve_fhs_dir("ATOOLS_STATE_DIR", DEFAULT_STATE_DIR, nonroot_state_fallback())
}

/// Resolve `ATOOLS_LOG_DIR` (default `/var/log/atools`).
pub fn resolve_log_dir() -> PathBuf {
    resolve_fhs_dir("ATOOLS_LOG_DIR", DEFAULT_LOG_DIR, nonroot_state_fallback().join("log"))
}

/// Resolve `ATOOLS_CONFIG_DIR` (default `/etc/atools`, else `~/.atools`).
pub fn resolve_config_dir() -> PathBuf {
    if let Some(explicit) = env_nonempty("ATOOLS_CONFIG_DIR") {
        return expand_leading_tilde(&explicit, env::var("HOME").ok().as_deref());
    }
    if euid_is_root() {
        return PathBuf::from(DEFAULT_CONFIG_DIR);
    }
    home_atools_dir().unwrap_or_else(nonroot_state_fallback)
}

pub fn state_subdir(name: &str) -> PathBuf {
    resolve_state_dir().join(name)
}

pub fn state_sessions_dir() -> PathBuf { state_subdir("sessions") }
pub fn state_pods_dir() -> PathBuf { state_subdir("pods") }

/// Create `path` (and parents) with mode `0o700`.
pub fn ensure_dir_0700(path: &Path) -> io::Result<()> {
    if !path.is_dir() {
        fs::DirBuilder::new().recursive(true).mode(0o700).create(path)?;
    }
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

/// Create the 3-root layout, using `0o700` for hermetic dirs.
pub fn ensure_three_root_layout() -> io::Result<()> {
    let state = resolve_state_dir();
    ensure_dir_0700(&state)?;
    for sub in STATE_LAYOUT_SUBDIRS {
        ensure_dir_0700(&state.join(sub))?;
    }
    ensure_dir_0700(&resolve_log_dir())?;
    ensure_dir_0700(&resolve_config_dir())?;
    Ok(())
}

/// Resolve the global Telegram audit log path.
pub fn resolve_telegram_audit_log() -> PathBuf {
    if let Some(explicit) = env_nonempty("ATOOLS_TELEGRAM_AUDIT_LOG") {
        return PathBuf::from(explicit);
    }
    let root = resolve_sessions_root();
    if root == Path::new(DEFAULT_SESSIONS_ROOT) {
        PathBuf::from(DEFAULT_TELEGRAM_AUDIT_LOG)
    } else {
        root.join("telegram_wiretap.jsonl")
    }
}

fn is_readable_file(path: &Path) -> bool {
    path.is_file() && fs::File::open(path).is_ok()
}

fn resolve_env_file_with(
    explicit: Option<&str>,
    etc_dir: Option<&str>,
    home: Option<&str>,
    euid: Option<u32>,
) -> PathBuf {
    if let Some(raw) = explicit.and_then(nonempty_trimmed) {
        return expand_leading_tilde(raw, home);
    }
    if let Some(uid) = euid {
        let dir = etc_dir.and_then(nonempty_trimmed).unwrap_or("/etc/atools");
        let uid_env = PathBuf::from(dir).join(format!("uid-{uid}.env"));
        if is_readable_file(&uid_env) {
            return uid_env;
        }
    }
    if let Some(norm) = normalized_home(home) {
        let home_env = PathBuf::from(norm).join(".env");
        if is_readable_file(&home_env) {
            return home_env;
        }
    }
    PathBuf::from(DEFAULT_ENV_FILE)
}

/// Resolve adapter env file: ATOOLS_ENV_FILE -> /etc/atools/uid-$EUID.env -> $HOME/.env -> /root/.env.
pub fn resolve_env_file() -> PathBuf {
    let explicit = env::var("ATOOLS_ENV_FILE").ok();
    let etc_dir = env::var("ATOOLS_ETC_ENV_DIR").ok();
    let home = env::var("HOME").ok();
    resolve_env_file_with(
        explicit.as_deref(),
        etc_dir.as_deref(),
        home.as_deref(),
        read_euid(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Mutex, MutexGuard};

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
                pairs: keys.iter().map(|k| (*k, env::var(k).ok())).collect(),
            }
        }
    }

    impl Drop for EnvRestore {
        fn drop(&mut self) {
            for (key, value) in self.pairs.drain(..) {
                match value {
                    Some(v) => env::set_var(key, v),
                    None => env::remove_var(key),
                }
            }
        }
    }

    const ENV_KEYS: &[&str] = &[
        "ATOOLS_SESSIONS_ROOT", "ATOOLS_TELEGRAM_AUDIT_LOG", "ATOOLS_ENV_FILE",
        "ATOOLS_ETC_ENV_DIR", "ATOOLS_CONFIG", "ATOOLS_ROUTER_CONFIG",
        "ATOOLS_STATE_DIR", "ATOOLS_LOG_DIR", "ATOOLS_CONFIG_DIR", "HOME", "XDG_STATE_HOME",
    ];

    fn isolate_env() -> EnvRestore {
        let saved = EnvRestore::capture(ENV_KEYS);
        for key in ENV_KEYS {
            env::remove_var(key);
        }
        saved
    }

    #[test]
    fn parse_euid_uid0_uid1001_and_malformed() {
        assert_eq!(parse_euid_from_proc_status("Name:\tinit\nUid:\t0\t0\t0\t0\nGid:\t0\t0\t0\t0\n"), Some(0));
        assert_eq!(parse_euid_from_proc_status("Uid:\t1001\t1001\t1001\t1001\n"), Some(1001));
        assert_eq!(parse_euid_from_proc_status("Uid:\t1000\t1001\t1001\t1001\n"), Some(1001));
        assert_eq!(parse_euid_from_proc_status("Uid:\tnot-a-uid\n"), None);
        assert_eq!(parse_euid_from_proc_status("Gid:\t0\t0\t0\t0\n"), None);
        assert_eq!(parse_euid_from_proc_status(""), None);
        assert_eq!(parse_euid_from_proc_status("Uid:\n"), None);
    }

    #[test]
    fn fallback_covers_home_euid_and_root_default() {
        assert_eq!(resolve_fallback(Some("/tmp/iso-home/"), None, Some(1001)), PathBuf::from("/tmp/iso-home/.atools/sessions"));
        assert_eq!(resolve_fallback(Some("/root"), Some("/tmp/xdg-state"), Some(1001)), PathBuf::from("/tmp/xdg-state/atools/sessions"));
        assert_eq!(resolve_fallback(None, None, Some(1001)), PathBuf::from("/tmp/atools-sessions-1001"));
        assert_eq!(resolve_fallback(Some("/root/"), Some("  "), Some(0)), PathBuf::from(DEFAULT_SESSIONS_ROOT));
        assert_eq!(resolve_fallback(None, None, Some(0)), PathBuf::from(DEFAULT_SESSIONS_ROOT));
    }

    #[test]
    fn explicit_env_beats_config_and_home() {
        let _g = env_guard();
        let _restore = isolate_env();
        let dir = env::temp_dir().join(format!("atools-sr-explicit-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        env::set_var("HOME", &dir);
        env::set_var("ATOOLS_SESSIONS_ROOT", "  /tmp/explicit-sessions  ");
        let cfg = dir.join("config.json");
        fs::write(&cfg, r#"{"sessions_root":"/tmp/from-config"}"#).unwrap();
        env::set_var("ATOOLS_CONFIG", &cfg);
        assert_eq!(resolve_sessions_root(), PathBuf::from("/tmp/explicit-sessions"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn config_sessions_root_and_tilde_expansion() {
        let _g = env_guard();
        let _restore = isolate_env();
        let dir = env::temp_dir().join(format!("atools-sr-config-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join(".atools/arouter")).unwrap();
        env::set_var("HOME", &dir);
        fs::write(dir.join(".atools/arouter/config.json"), r#"{"sessions_root":"~/custom-sessions"}"#).unwrap();
        assert_eq!(resolve_sessions_root(), dir.join("custom-sessions"));

        let cfg = dir.join("router.json");
        fs::write(&cfg, r#"{"sessions_root":"/tmp/router-cfg-sessions"}"#).unwrap();
        env::set_var("ATOOLS_ROUTER_CONFIG", &cfg);
        assert_eq!(resolve_sessions_root(), PathBuf::from("/tmp/router-cfg-sessions"));

        fs::write(&cfg, "not-json").unwrap();
        env::remove_var("ATOOLS_ROUTER_CONFIG");
        env::set_var("ATOOLS_CONFIG", &cfg);
        assert_eq!(resolve_sessions_root(), dir.join(".atools/sessions"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn home_fallback_when_config_absent() {
        let _g = env_guard();
        let _restore = isolate_env();
        env::set_var("HOME", "/tmp/nonroot-home");
        assert_eq!(resolve_sessions_root(), PathBuf::from("/tmp/nonroot-home/.atools/sessions"));
    }

    #[test]
    fn euid_fallback_when_home_is_root_or_unset() {
        let _g = env_guard();
        let _restore = isolate_env();
        let euid = read_euid().expect("proc euid");
        env::set_var("HOME", "/root");
        env::set_var("XDG_STATE_HOME", "/tmp/xdg-sessions-test");
        if euid == 0 {
            assert_eq!(resolve_sessions_root(), PathBuf::from(DEFAULT_SESSIONS_ROOT));
        } else {
            assert_eq!(resolve_sessions_root(), PathBuf::from("/tmp/xdg-sessions-test/atools/sessions"));
            env::remove_var("XDG_STATE_HOME");
            env::remove_var("HOME");
            assert_eq!(resolve_sessions_root(), PathBuf::from(format!("/tmp/atools-sessions-{euid}")));
        }
    }

    #[test]
    fn telegram_audit_log_precedence() {
        let _g = env_guard();
        let _restore = isolate_env();
        env::set_var("ATOOLS_TELEGRAM_AUDIT_LOG", "  /tmp/explicit-wire.jsonl  ");
        env::set_var("ATOOLS_SESSIONS_ROOT", "/tmp/explicit-sessions");
        assert_eq!(resolve_telegram_audit_log(), PathBuf::from("/tmp/explicit-wire.jsonl"));

        env::remove_var("ATOOLS_TELEGRAM_AUDIT_LOG");
        env::set_var("ATOOLS_SESSIONS_ROOT", DEFAULT_SESSIONS_ROOT);
        assert_eq!(resolve_telegram_audit_log(), PathBuf::from(DEFAULT_TELEGRAM_AUDIT_LOG));

        env::set_var("ATOOLS_SESSIONS_ROOT", "/tmp/other-sessions");
        assert_eq!(resolve_telegram_audit_log(), PathBuf::from("/tmp/other-sessions/telegram_wiretap.jsonl"));
    }

    #[test]
    fn env_file_precedence_explicit_uid_home_root() {
        let _g = env_guard();
        let _restore = isolate_env();
        let dir = env::temp_dir().join(format!("atools-envfile-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let etc = dir.join("etc");
        let home = dir.join("home");
        fs::create_dir_all(&etc).unwrap();
        fs::create_dir_all(&home).unwrap();
        let euid = read_euid().expect("proc euid");
        let uid_env = etc.join(format!("uid-{euid}.env"));
        let home_env = home.join(".env");
        let explicit = dir.join("explicit.env");
        fs::write(&uid_env, "XAI_API_KEY=uid
").unwrap();
        fs::write(&home_env, "XAI_API_KEY=home
").unwrap();
        fs::write(&explicit, "XAI_API_KEY=explicit
").unwrap();

        env::set_var("HOME", &home);
        env::set_var("ATOOLS_ETC_ENV_DIR", &etc);
        env::set_var("ATOOLS_ENV_FILE", &explicit);
        assert_eq!(resolve_env_file(), explicit);

        env::remove_var("ATOOLS_ENV_FILE");
        assert_eq!(resolve_env_file(), uid_env);

        fs::remove_file(&uid_env).unwrap();
        assert_eq!(resolve_env_file(), home_env);

        fs::remove_file(&home_env).unwrap();
        assert_eq!(resolve_env_file(), PathBuf::from(DEFAULT_ENV_FILE));
        let _ = fs::remove_dir_all(&dir);
    }
}
