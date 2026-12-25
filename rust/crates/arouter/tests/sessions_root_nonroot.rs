//! Non-root HOME fallback for sessions root, 0700 creation, and boot export.

use std::fs;
use std::os::unix::fs::PermissionsExt;

use arouter::process::script::create_runner_script;
use arouter::process::store::{ensure_sessions_root, get_sessions_root};
use arouter::test_lock::env_guard;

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

#[test]
fn isolated_home_resolves_creates_and_exports_sessions_root() {
    let _g = env_guard();
    let _restore = EnvRestore::capture(&[
        "ATOOLS_SESSIONS_ROOT",
        "ATOOLS_SESSION_DIR",
        "ATOOLS_LOG_DIR",
        "ATOOLS_CONFIG",
        "ATOOLS_ROUTER_CONFIG",
        "HOME",
        "XDG_STATE_HOME",
    ]);
    let home = std::env::temp_dir().join(format!("arouter-nonroot-home-{}", std::process::id()));
    let _ = fs::remove_dir_all(&home);
    fs::create_dir_all(&home).unwrap();

    std::env::remove_var("ATOOLS_SESSIONS_ROOT");
    std::env::remove_var("ATOOLS_SESSION_DIR");
    std::env::remove_var("ATOOLS_LOG_DIR");
    std::env::remove_var("ATOOLS_CONFIG");
    std::env::remove_var("ATOOLS_ROUTER_CONFIG");
    std::env::set_var("HOME", &home);

    let expected = home.join(".atools/sessions");
    assert_eq!(get_sessions_root(), expected);

    let created = ensure_sessions_root().expect("ensure sessions root");
    assert_eq!(created, expected);
    assert!(created.is_dir());
    let mode = fs::metadata(&created).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o700);

    let boot = create_runner_script(
        "nonroot-job",
        "/bin/echo",
        &["ok".into()],
        "30s",
        "3s",
        "cheap",
        "default",
        "goose",
        None,
        None,
    )
    .expect("boot script");
    let text = fs::read_to_string(&boot).unwrap();
    let resolved = expected.display().to_string();
    let quoted = format!("export ATOOLS_SESSIONS_ROOT='{resolved}'");
    let bare = format!("export ATOOLS_SESSIONS_ROOT={resolved}");
    assert!(
        text.contains(&quoted) || text.contains(&bare),
        "boot.sh missing resolved ATOOLS_SESSIONS_ROOT:\n{text}"
    );

    let _ = fs::remove_dir_all(&home);
}
