//! Offline `--guide` / `--readme` checks against the afleet binary.

use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

fn bin() -> Command {
    Command::new(env!("CARGO_BIN_EXE_afleet"))
}

fn scratch(tag: &str) -> PathBuf {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let dir = std::env::temp_dir().join(format!("afleet-docs-{tag}-{nanos}-{}", std::process::id()));
    fs::create_dir_all(dir.join("docs").join("guide")).expect("docs dir");
    dir
}

#[test]
fn guide_and_readme_honor_docs_root_then_builtin() {
    let root = scratch("primary");
    let guide_dir = root.join("docs").join("guide");
    fs::write(guide_dir.join("afleet_guide.md"), "AFLEET-GUIDE-BODY\n").expect("guide");
    fs::write(guide_dir.join("afleet_readme.md"), "AFLEET-README-BODY").expect("readme");

    let guide = bin()
        .arg("--guide")
        .env("ATOOLS_DOCS_ROOT", &root)
        .output()
        .expect("run --guide");
    assert!(guide.status.success(), "guide stderr: {}", String::from_utf8_lossy(&guide.stderr));
    assert_eq!(guide.stdout, b"AFLEET-GUIDE-BODY\n");

    let readme = bin()
        .arg("readme")
        .env("ATOOLS_DOCS_ROOT", &root)
        .output()
        .expect("run readme");
    assert!(readme.status.success(), "readme stderr: {}", String::from_utf8_lossy(&readme.stderr));
    assert_eq!(readme.stdout, b"AFLEET-README-BODY\n");

    let help = bin().arg("--help").output().expect("run --help");
    assert!(help.status.success(), "help stderr: {}", String::from_utf8_lossy(&help.stderr));
    let help_out = String::from_utf8_lossy(&help.stdout);
    assert!(help_out.contains("--guide"));
    assert!(help_out.contains("--readme"));

    let fallback = scratch("fallback");
    fs::write(fallback.join("docs").join("guide").join("arouter_guide.md"), "AROUTER-GUIDE-BODY\n").expect("fallback");
    let via_arouter = bin()
        .arg("guide")
        .env("ATOOLS_DOCS_ROOT", &fallback)
        .output()
        .expect("run arouter fallback");
    assert!(via_arouter.status.success());
    assert_eq!(via_arouter.stdout, b"AROUTER-GUIDE-BODY\n");

    let empty = scratch("empty");
    let builtin = bin()
        .arg("--readme")
        .env("ATOOLS_DOCS_ROOT", &empty)
        .output()
        .expect("run builtin readme");
    assert!(builtin.status.success(), "builtin stderr: {}", String::from_utf8_lossy(&builtin.stderr));
    let text = String::from_utf8_lossy(&builtin.stdout);
    assert!(text.lines().count() >= 3);
    assert!(text.contains("afleet"));
    assert!(text.contains("ATOOLS_DOCS_ROOT"));

    let from_cwd = bin()
        .arg("--guide")
        .current_dir(&root)
        .env_remove("ATOOLS_DOCS_ROOT")
        .output()
        .expect("run --guide from cwd");
    assert!(from_cwd.status.success());
    assert_eq!(from_cwd.stdout, b"AFLEET-GUIDE-BODY\n");

    let empty_env = bin()
        .arg("readme")
        .current_dir(&root)
        .env("ATOOLS_DOCS_ROOT", "")
        .output()
        .expect("run readme with empty docs root");
    assert!(empty_env.status.success());
    assert_eq!(empty_env.stdout, b"AFLEET-README-BODY\n");

    let _ = fs::remove_dir_all(&root);
    let _ = fs::remove_dir_all(&fallback);
    let _ = fs::remove_dir_all(&empty);
}
