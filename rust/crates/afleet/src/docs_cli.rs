//! `--guide` / `--readme` dispatch. Missing files fall back to a built-in operator text.

use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};

const GUIDE: &str = "\
afleet operator guide
=====================
afleet supervises fleet sessions, forum topics, and turn notifications.

Usage:
  afleet                         Start the supervision daemon
  afleet notify <session> [code] Record a finished session
  afleet notify --ledger-status  List unclosed ledger topics
  afleet guide | --guide         Print this operator guide
  afleet readme | --readme       Print the maintainer readme

Docs:
  ATOOLS_DOCS_ROOT selects the docs tree (default: the current directory).
  afleet prints docs/guide/afleet_guide.md when that file is present,
  otherwise docs/guide/arouter_guide.md, otherwise this built-in guide.

Exit status:
  0  daemon start, guide, readme, or a closed stdout pipe
  2  invalid or unrecognized arguments
";

const README: &str = "\
afleet maintainer readme
========================
afleet is the fleet supervision daemon. It watches session turns, mirrors
them to configured transports, and keeps the forum topic registry.

Operator docs live under docs/guide/. ATOOLS_DOCS_ROOT overrides the tree
(an empty value uses the current directory).

Resolution order for `afleet readme` / `afleet --readme`:
  1. docs/guide/afleet_readme.md
  2. docs/guide/arouter_readme.md
  3. this built-in readme

`afleet guide` / `afleet --guide` uses the same order with *_guide.md.
A closed stdout pipe exits 0.
";

pub fn docs_root_from(raw: Option<&OsStr>) -> PathBuf {
    match raw {
        Some(value) if !value.is_empty() => PathBuf::from(value),
        _ => std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")),
    }
}

pub fn doc_kind(args: &[OsString]) -> Option<&'static str> {
    let tail = if args.len() > 1 { &args[1..] } else { args };
    let raw = tail.first()?.to_str()?;
    let folded = raw.trim().to_ascii_lowercase();
    match folded.as_str() {
        "--guide" | "guide" => Some("guide"),
        "--readme" | "readme" => Some("readme"),
        _ => None,
    }
}

pub fn render_doc(root: &Path, kind: &str) -> String {
    let kind = if kind.eq_ignore_ascii_case("readme") { "readme" } else { "guide" };
    let primary = root.join("docs").join("guide").join(format!("afleet_{kind}.md"));
    let fallback = root.join("docs").join("guide").join(format!("arouter_{kind}.md"));
    if let Some(text) = read_present(&primary) {
        return ensure_trailing_nl(text);
    }
    if let Some(text) = read_present(&fallback) {
        return ensure_trailing_nl(text);
    }
    (if kind == "readme" { README } else { GUIDE }).to_string()
}

fn read_present(path: &Path) -> Option<String> {
    if !path.is_file() {
        return None;
    }
    std::fs::read_to_string(path).ok()
}

fn ensure_trailing_nl(text: String) -> String {
    if text.is_empty() || text.ends_with('\n') {
        text
    } else {
        format!("{text}\n")
    }
}

fn emit(text: &str) {
    crate::stdio::stdout_text(text);
}

/// Print the resolved guide or readme. A closed stdout pipe exits 0 inside [`emit`].
pub fn write_kind(kind: &str) -> i32 {
    let root = docs_root_from(std::env::var_os("ATOOLS_DOCS_ROOT").as_deref());
    emit(&render_doc(&root, kind));
    0
}

/// `Some(0)` when argv is a guide/readme request. BrokenPipe exits 0 inside [`emit`].
pub fn dispatch(args: &[OsString]) -> Option<i32> {
    let kind = doc_kind(args)?;
    Some(write_kind(kind))
}

#[cfg(test)]
mod tests {
    use std::ffi::OsString;
    use std::path::Path;

    use super::*;

    fn arg(text: &str) -> OsString {
        OsString::from(text)
    }

    fn write_doc(root: &Path, name: &str, body: &str) {
        let dir = root.join("docs").join("guide");
        std::fs::create_dir_all(&dir).expect("docs dir");
        std::fs::write(dir.join(name), body).expect("doc");
    }

    #[test]
    fn guide_and_readme_prefer_afleet_then_arouter_then_builtin() {
        let root = tempfile::tempdir().expect("temp");
        let guide_args = [arg("afleet"), arg("--guide")];
        let readme_args = [arg("afleet"), arg("--readme")];
        assert_eq!(doc_kind(&guide_args), Some("guide"));
        assert_eq!(doc_kind(&readme_args), Some("readme"));
        assert_eq!(doc_kind(&[arg("afleet"), arg("guide")]), Some("guide"));
        assert_eq!(doc_kind(&[arg("afleet"), arg("readme")]), Some("readme"));
        assert_eq!(doc_kind(&[arg("afleet"), arg("notify")]), None);
        assert_eq!(doc_kind(&[arg("--guide")]), Some("guide"));
        assert_eq!(doc_kind(&[arg("readme")]), Some("readme"));

        let builtin_guide = render_doc(root.path(), "guide");
        let builtin_readme = render_doc(root.path(), "readme");
        assert!(builtin_guide.lines().count() >= 3);
        assert!(builtin_readme.lines().count() >= 3);
        assert!(builtin_guide.contains("afleet"));
        assert!(builtin_readme.contains("afleet"));
        assert!(builtin_guide.contains("ATOOLS_DOCS_ROOT"));

        write_doc(root.path(), "arouter_guide.md", "arouter-guide-body\n");
        write_doc(root.path(), "arouter_readme.md", "arouter-readme-body\n");
        assert_eq!(render_doc(root.path(), "guide"), "arouter-guide-body\n");
        assert_eq!(render_doc(root.path(), "readme"), "arouter-readme-body\n");

        write_doc(root.path(), "afleet_guide.md", "afleet-guide-body\n");
        write_doc(root.path(), "afleet_readme.md", "afleet-readme-body");
        assert_eq!(render_doc(root.path(), "guide"), "afleet-guide-body\n");
        assert_eq!(render_doc(root.path(), "readme"), "afleet-readme-body\n");
    }

    #[test]
    fn dispatch_guide_and_readme_exit_zero() {
        let _guard = crate::test_env::lock();
        let root = tempfile::tempdir().expect("temp");
        write_doc(root.path(), "afleet_guide.md", "afleet-guide-dispatch\n");
        write_doc(root.path(), "afleet_readme.md", "afleet-readme-dispatch\n");
        let prev = std::env::var_os("ATOOLS_DOCS_ROOT");
        std::env::set_var("ATOOLS_DOCS_ROOT", root.path());
        assert_eq!(dispatch(&[arg("afleet"), arg("--guide")]), Some(0));
        assert_eq!(dispatch(&[arg("afleet"), arg("readme")]), Some(0));
        assert_eq!(dispatch(&[arg("afleet")]), None);
        match prev {
            Some(value) => std::env::set_var("ATOOLS_DOCS_ROOT", value),
            None => std::env::remove_var("ATOOLS_DOCS_ROOT"),
        }
    }

    #[test]
    fn docs_root_falls_back_when_env_missing_or_empty() {
        let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
        assert_eq!(docs_root_from(None), cwd);
        assert_eq!(docs_root_from(Some(OsStr::new(""))), cwd);
        assert_eq!(docs_root_from(Some(OsStr::new("/tmp/docs-root"))), PathBuf::from("/tmp/docs-root"));
    }
}
