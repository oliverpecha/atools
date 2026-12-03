//! Print `docs/guide/<tool>_{guide,readme}.md` for `--guide` / `--readme`.

use std::fs;
use std::io::{self, ErrorKind, Write};
use std::path::{Path, PathBuf};

pub fn guide_path(root: &Path, tool: &str, kind: &str) -> PathBuf {
    let k = kind.trim().to_ascii_lowercase();
    let k = k.trim_start_matches('-').replace('-', "");
    let k = match k.as_str() {
        "hguide" | "sguide" | "helpguide" | "hsgguide" => "guide",
        "guide" | "readme" => k.as_str(),
        _ => "guide",
    };
    root.join("docs")
        .join("guide")
        .join(format!("{tool}_{k}.md"))
}

pub fn print_tool_doc(root: &Path, tool: &str, kind: &str) -> i32 {
    let path = guide_path(root, tool, kind);
    if !path.is_file() {
        let _ = writeln!(io::stderr().lock(), "{kind} not found: {}", path.display());
        return 1;
    }
    match fs::read_to_string(&path) {
        Ok(text) => {
            let mut out = io::stdout().lock();
            if let Err(err) = out.write_all(text.as_bytes()) {
                if err.kind() == ErrorKind::BrokenPipe {
                    return 0;
                }
                return 1;
            }
            if !text.is_empty() && !text.ends_with('\n') {
                if let Err(err) = out.write_all(b"\n") {
                    if err.kind() == ErrorKind::BrokenPipe {
                        return 0;
                    }
                    return 1;
                }
            }
            0
        }
        Err(err) => {
            let _ = writeln!(io::stderr().lock(), "{kind} unreadable: {err}");
            1
        }
    }
}
