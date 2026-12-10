//! Stdout/stderr helpers that treat a closed pipe as a clean exit.

use std::io::{self, ErrorKind, Write};
use std::process;

/// Write `text` to stdout. A broken pipe exits the process with status 0.
pub fn write_stdout(text: &str) -> i32 {
    let mut out = io::stdout().lock();
    match out.write_all(text.as_bytes()) {
        Ok(()) => 0,
        Err(err) if err.kind() == ErrorKind::BrokenPipe => process::exit(0),
        Err(_) => 1,
    }
}

pub fn writeln_stdout(line: &str) -> i32 {
    write_stdout(&format!("{line}\n"))
}

pub fn writeln_stderr(line: &str) -> i32 {
    let mut err = io::stderr().lock();
    match writeln!(err, "{line}") {
        Ok(()) => 0,
        Err(e) if e.kind() == ErrorKind::BrokenPipe => process::exit(0),
        Err(_) => 1,
    }
}

/// Quote a string the way Python `shlex.quote` does.
pub fn shell_quote(s: &str) -> String {
    if s.is_empty() {
        return "''".to_string();
    }
    if s.chars()
        .all(|c| c.is_ascii_alphanumeric() || "@%+=:,./_-".contains(c))
    {
        return s.to_string();
    }
    format!("'{}'", s.replace('\'', r#"'"'"'"#))
}

pub fn now_epoch() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shell_quote_matches_python() {
        assert_eq!(shell_quote("ok"), "ok");
        assert_eq!(shell_quote(""), "''");
        assert_eq!(shell_quote("a b"), "'a b'");
        assert_eq!(shell_quote("it's"), r#"'it'"'"'s'"#);
    }
}
