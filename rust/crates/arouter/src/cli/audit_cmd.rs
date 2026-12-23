//! Foreground `run_supervised` seam: write D-61 `<session>.json` fields.

use crate::io_util::writeln_stderr;
use crate::process::write_foreground_session_audit;

const USAGE: &str = "Usage: arouter write-session-meta --session-name <s> --tier <tier> --model <model> --engine <eng>";

pub fn cmd_write_session_meta(args: &[String]) -> i32 {
    let mut session_name = String::new();
    let mut tier = String::new();
    let mut model = String::new();
    let mut engine = String::new();
    let mut i = 0;
    while i < args.len() {
        let tok = args[i].as_str();
        let (key, inline) = match tok.split_once('=') {
            Some((k, v)) if k.starts_with("--") => (k, Some(v)),
            _ => (tok, None),
        };
        let mut take = || -> Result<String, i32> {
            if let Some(val) = inline {
                i += 1;
                return Ok(val.to_string());
            }
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr(USAGE);
                return Err(2);
            };
            i += 2;
            Ok(val.clone())
        };
        match key {
            "--session-name" | "--session" | "--label" => match take() {
                Ok(v) => session_name = v,
                Err(c) => return c,
            },
            "--tier" => match take() {
                Ok(v) => tier = v,
                Err(c) => return c,
            },
            "--model" => match take() {
                Ok(v) => model = v,
                Err(c) => return c,
            },
            "--engine" => match take() {
                Ok(v) => engine = v,
                Err(c) => return c,
            },
            _ => {
                let _ = writeln_stderr(&format!("🚨 [ERROR] Unrecognized argument '{tok}'."));
                return 2;
            }
        }
    }
    if session_name.is_empty() || engine.is_empty() {
        let _ = writeln_stderr(USAGE);
        return 2;
    }
    match write_foreground_session_audit(&session_name, &tier, &model, &engine) {
        Ok(_) => 0,
        Err(e) => {
            let _ = writeln_stderr(&format!("🚨 [ERROR] Failed to write session metadata: {e}"));
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn write_session_meta_requires_session_and_engine() {
        assert_eq!(cmd_write_session_meta(&[]), 2);
        assert_eq!(cmd_write_session_meta(&["--nope".into()]), 2);
    }
}
