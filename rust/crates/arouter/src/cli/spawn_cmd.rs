//! `arouter spawn-detached` seam around `spawn_detached_session`.

use crate::io_util::writeln_stderr;
use crate::process::{spawn_detached_session, SpawnRequest};

const USAGE: &str = "Usage: arouter spawn-detached --session-name <s_name> --tier <tier> --model <model> --engine <eng> --engine-script <path> --watchdog <dur> --kill-grace <dur> [--auto-stream] -- <dispatch_args...>";

struct SpawnArgs {
    session_name: String,
    tier: String,
    model: String,
    engine: String,
    engine_script: String,
    watchdog: String,
    kill_grace: String,
    auto_stream: bool,
    dispatch: Vec<String>,
}

fn assign(slot: &mut Option<String>, value: &str) {
    *slot = Some(value.to_string());
}

fn parse_spawn(args: &[String]) -> Result<SpawnArgs, i32> {
    let mut session_name = None;
    let mut tier = None;
    let mut model = None;
    let mut engine = None;
    let mut engine_script = None;
    let mut watchdog = None;
    let mut kill_grace = None;
    let mut auto_stream = false;
    let mut dispatch = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let tok = args[i].as_str();
        if tok == "--" {
            dispatch.extend(args[i + 1..].iter().cloned());
            break;
        }
        let inline = tok.split_once('=').filter(|(k, _)| k.starts_with("--") && *k != "--");
        let (key, inline_val) = match inline {
            Some((key, val)) => (key, Some(val)),
            None => (tok, None),
        };
        let mut take = || -> Result<String, i32> {
            if let Some(val) = inline_val {
                i += 1;
                return Ok(val.to_string());
            }
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr(USAGE);
                return Err(2);
            };
            if val == "--" {
                let _ = writeln_stderr(USAGE);
                return Err(2);
            }
            i += 2;
            Ok(val.clone())
        };
        match key {
            "--session-name" => assign(&mut session_name, &take()?),
            "--tier" => assign(&mut tier, &take()?),
            "--model" => assign(&mut model, &take()?),
            "--engine" => assign(&mut engine, &take()?),
            "--engine-script" => assign(&mut engine_script, &take()?),
            "--watchdog" => assign(&mut watchdog, &take()?),
            "--kill-grace" => assign(&mut kill_grace, &take()?),
            "--auto-stream" => {
                auto_stream = true;
                i += 1;
            }
            _ => {
                let _ = writeln_stderr(&format!("🚨 [ERROR] Unrecognized argument '{tok}'."));
                return Err(2);
            }
        }
    }
    match (session_name, tier, model, engine, engine_script, watchdog, kill_grace) {
        (Some(session_name), Some(tier), Some(model), Some(engine), Some(engine_script), Some(watchdog), Some(kill_grace)) => {
            Ok(SpawnArgs { session_name, tier, model, engine, engine_script, watchdog, kill_grace, auto_stream, dispatch })
        }
        _ => {
            let _ = writeln_stderr(USAGE);
            Err(2)
        }
    }
}

pub fn cmd_spawn_detached(args: &[String]) -> i32 {
    let parsed = match parse_spawn(args) {
        Ok(parsed) => parsed,
        Err(code) => return code,
    };
    super::wire_optional_fleet_hooks();
    spawn_detached_session(SpawnRequest {
        session_name: &parsed.session_name,
        tier: &parsed.tier,
        model: &parsed.model,
        engine: &parsed.engine,
        engine_script: &parsed.engine_script,
        dispatch_args: &parsed.dispatch,
        watchdog_timeout: &parsed.watchdog,
        kill_grace: &parsed.kill_grace,
        cwd: None,
        auto_stream: parsed.auto_stream,
        keep_log: false,
        extra: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_spawn_flags_exit_2_and_parse_dispatch() {
        assert_eq!(cmd_spawn_detached(&["--session-name".into(), "s".into()]), 2);
        assert_eq!(cmd_spawn_detached(&["--nope".into()]), 2);
        let parsed = parse_spawn(&[
            "--session-name".into(),
            "job".into(),
            "--tier".into(),
            "cheap".into(),
            "--model".into(),
            "gemini-3".into(),
            "--engine".into(),
            "goose".into(),
            "--engine-script".into(),
            "/tmp/goose.sh".into(),
            "--watchdog".into(),
            "30m".into(),
            "--kill-grace".into(),
            "10s".into(),
            "--auto-stream".into(),
            "--".into(),
            "gemini-3".into(),
            "hello".into(),
        ])
        .unwrap();
        assert_eq!(parsed.session_name, "job");
        assert!(parsed.auto_stream);
        assert_eq!(parsed.dispatch, vec!["gemini-3".to_string(), "hello".to_string()]);
        assert_eq!(parsed.kill_grace, "10s");
    }
}
