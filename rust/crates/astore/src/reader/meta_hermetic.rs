#![cfg(test)]
//! Offline proof that an isolated HOME never discovers host Cursor sessions.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard};

use super::{chat_dir_list, chat_roots, chat_roots_from, invalidate_chat_dir_cache};

const HOST_CHATS: &str = "/root/.cursor/chats";

fn under_host(root: &Path) -> bool {
    root == Path::new(HOST_CHATS) || root.starts_with(HOST_CHATS)
}

#[test]
fn policy_omits_host_chats_for_isolated_home_and_cursor_override() {
    let isolated = chat_roots_from(None, Some("/tmp/hermetic-home"));
    assert!(
        isolated.iter().all(|root| !under_host(root)),
        "isolated HOME selected host chats: {isolated:?}"
    );
    assert_eq!(
        isolated,
        vec![PathBuf::from("/tmp/hermetic-home/.cursor/chats")]
    );

    let slash = chat_roots_from(None, Some("/root/"));
    assert_eq!(slash, vec![PathBuf::from(HOST_CHATS)]);

    let unset = chat_roots_from(None, None);
    assert_eq!(unset, vec![PathBuf::from(HOST_CHATS)]);

    let override_roots = chat_roots_from(Some("/tmp/cursor-home"), Some("/root"));
    assert_eq!(override_roots, vec![PathBuf::from("/tmp/cursor-home/chats")]);
    assert!(override_roots.iter().all(|root| !under_host(root)));

    let empty_override = chat_roots_from(Some("  "), Some("/var/empty-home"));
    assert!(empty_override.iter().all(|root| !under_host(root)));
}

fn env_lock() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|err| err.into_inner())
}

struct EnvRestore {
    home: Option<String>,
    cursor: Option<String>,
}

impl EnvRestore {
    fn capture() -> Self {
        Self {
            home: std::env::var("HOME").ok(),
            cursor: std::env::var("ATOOLS_CURSOR_HOME").ok(),
        }
    }
}

impl Drop for EnvRestore {
    fn drop(&mut self) {
        restore("HOME", self.home.take());
        restore("ATOOLS_CURSOR_HOME", self.cursor.take());
        invalidate_chat_dir_cache();
    }
}

fn restore(key: &str, value: Option<String>) {
    match value {
        Some(v) => std::env::set_var(key, v),
        None => std::env::remove_var(key),
    }
}

fn seed_chat(root: &Path, uuid: &str) -> PathBuf {
    let chat = root.join(".cursor").join("chats").join("proj").join(uuid);
    fs::create_dir_all(&chat).expect("seed chat dir");
    chat
}

#[test]
fn isolated_home_leaks_zero_host_sessions() {
    let _lock = env_lock();
    let _restore = EnvRestore::capture();
    let dir = tempfile::tempdir().expect("temp home");
    let uuid = "hermetic-isolated-session";
    seed_chat(dir.path(), uuid);

    std::env::remove_var("ATOOLS_CURSOR_HOME");
    std::env::set_var("HOME", dir.path());
    invalidate_chat_dir_cache();

    let roots = chat_roots();
    assert!(
        roots.iter().all(|root| !root.starts_with(HOST_CHATS)),
        "isolated HOME still scans host chats: {roots:?}"
    );
    assert!(
        roots.iter().all(|root| root.starts_with(dir.path())),
        "discovery escaped the isolated HOME: {roots:?}"
    );

    let listed = chat_dir_list();
    let leaks: Vec<_> = listed
        .iter()
        .filter(|path| path.starts_with(HOST_CHATS) || Path::new(path).starts_with("/root/.cursor"))
        .cloned()
        .collect();
    assert!(leaks.is_empty(), "isolated HOME leaked {leaks:?}");
    assert!(
        listed.iter().all(|path| Path::new(path).starts_with(dir.path())),
        "listed sessions escaped isolated HOME: {listed:?}"
    );
    assert!(
        listed.iter().any(|path| path.ends_with(uuid)),
        "fixture session missing from {listed:?}"
    );

    let other = tempfile::tempdir().expect("second isolated home");
    let other_uuid = "hermetic-second-isolated-session";
    seed_chat(other.path(), other_uuid);
    std::env::set_var("HOME", other.path());
    let relisted = chat_dir_list();
    let leaks: Vec<_> = relisted
        .iter()
        .filter(|path| path.starts_with(HOST_CHATS) || Path::new(path).starts_with("/root/.cursor"))
        .cloned()
        .collect();
    assert!(leaks.is_empty(), "changed HOME leaked host sessions: {leaks:?}");
    assert!(
        relisted.iter().all(|path| Path::new(path).starts_with(other.path())),
        "stale cache replayed sessions outside the new HOME: {relisted:?}"
    );
    assert!(
        relisted.iter().any(|path| path.ends_with(other_uuid)),
        "new isolated HOME missing its fixture: {relisted:?}"
    );
    assert!(
        relisted.iter().all(|path| !path.ends_with(uuid)),
        "stale cache kept the previous HOME session: {relisted:?}"
    );
}

#[test]
fn cursor_home_override_skips_host_chats() {
    let _lock = env_lock();
    let _restore = EnvRestore::capture();
    let dir = tempfile::tempdir().expect("temp cursor home");
    let cursor = dir.path().join(".cursor");
    let uuid = "hermetic-cursor-home-session";
    fs::create_dir_all(cursor.join("chats").join("proj").join(uuid)).expect("seed cursor home");

    std::env::set_var("HOME", "/root");
    std::env::set_var("ATOOLS_CURSOR_HOME", &cursor);
    invalidate_chat_dir_cache();

    let roots = chat_roots();
    assert_eq!(roots, vec![cursor.join("chats")]);
    assert!(roots.iter().all(|root| root != Path::new(HOST_CHATS)));

    let listed = chat_dir_list();
    assert!(
        listed.iter().all(|path| !path.starts_with(HOST_CHATS)),
        "ATOOLS_CURSOR_HOME leaked host sessions: {listed:?}"
    );
    assert!(listed.iter().any(|path| path.ends_with(uuid)));
}
