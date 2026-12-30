use std::fs;
use std::process::Command;

fn bin() -> Command {
    Command::new(env!("CARGO_BIN_EXE_asessions"))
}

#[test]
fn guide_and_readme_honor_docs_root() {
    let root = tempfile::tempdir().expect("docs root");
    let guide_dir = root.path().join("docs").join("guide");
    fs::create_dir_all(&guide_dir).expect("docs/guide");
    fs::write(guide_dir.join("asessions_guide.md"), "OPERATOR-GUIDE-BODY\n").expect("guide");
    fs::write(guide_dir.join("asessions_readme.md"), "MAINTAINER-README-BODY\n").expect("readme");

    let guide = bin()
        .arg("--guide")
        .env("ATOOLS_DOCS_ROOT", root.path())
        .output()
        .expect("run --guide");
    assert!(
        guide.status.success(),
        "guide stderr: {}",
        String::from_utf8_lossy(&guide.stderr)
    );
    assert_eq!(guide.stdout, b"OPERATOR-GUIDE-BODY\n");

    let readme = bin()
        .arg("readme")
        .env("ATOOLS_DOCS_ROOT", root.path())
        .output()
        .expect("run readme");
    assert!(
        readme.status.success(),
        "readme stderr: {}",
        String::from_utf8_lossy(&readme.stderr)
    );
    assert_eq!(readme.stdout, b"MAINTAINER-README-BODY\n");

    let help = bin()
        .args(["--help", "--guide"])
        .env("ATOOLS_DOCS_ROOT", root.path())
        .output()
        .expect("run --help");
    assert!(help.status.success());
    let help_out = String::from_utf8_lossy(&help.stdout);
    assert!(help_out.contains("Help & Telemetry Reference"));
    assert!(!help_out.contains("OPERATOR-GUIDE-BODY"));

    let empty = tempfile::tempdir().expect("empty docs root");
    let missing = bin()
        .arg("guide")
        .env("ATOOLS_DOCS_ROOT", empty.path())
        .output()
        .expect("run missing guide");
    assert_eq!(missing.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&missing.stderr).contains("not found"));

    let from_cwd = bin()
        .arg("--guide")
        .current_dir(root.path())
        .env_remove("ATOOLS_DOCS_ROOT")
        .output()
        .expect("run --guide from cwd");
    assert!(from_cwd.status.success(), "cwd guide stderr: {}", String::from_utf8_lossy(&from_cwd.stderr));
    assert_eq!(from_cwd.stdout, b"OPERATOR-GUIDE-BODY\n");

    let empty_env = bin()
        .arg("readme")
        .current_dir(root.path())
        .env("ATOOLS_DOCS_ROOT", "")
        .output()
        .expect("run readme with empty docs root");
    assert!(empty_env.status.success(), "empty env stderr: {}", String::from_utf8_lossy(&empty_env.stderr));
    assert_eq!(empty_env.stdout, b"MAINTAINER-README-BODY\n");
}
