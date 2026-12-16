//! Fleet daemon lifecycle, user systemd unit, and the fleet log.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

use crate::core::proc::run_cmd;
use crate::notify::{self, delete_forum_topic, load_topics_registry, purge_unclosed_ledger_topics, session_meta};

pub const FLEET_SESSION_NAME: &str = crate::core::FLEET_SESSION_NAME;
pub const FLEET_UNIT: &str = "arouter-fleet.service";

pub fn fleet_log_path() -> PathBuf {
    let env = std::env::var("ATOOLS_LOG_DIR").unwrap_or_default();
    if !env.trim().is_empty() {
        PathBuf::from(env.trim()).join("arouter-fleet.log")
    } else if let Some(home) = std::env::var_os("HOME") {
        PathBuf::from(home).join(".atools/logs/arouter-fleet.log")
    } else {
        PathBuf::from(".atools/logs/arouter-fleet.log")
    }
}

pub fn fleet_log(msg: &str) {
    if notify::is_pytest_running() && std::env::var("ATOOLS_LOG_DIR").unwrap_or_default().trim().is_empty() {
        return;
    }
    let path = fleet_log_path();
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let line = format!("{} {msg}\n", utc_stamp());
    if let Ok(mut fp) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        use std::io::Write;
        let _ = fp.write_all(line.as_bytes());
    }
}

fn utc_stamp() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let tod = secs.rem_euclid(86_400) as u32;
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let year = (y + if month <= 2 { 1 } else { 0 }) as i32;
    format!("{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z", tod / 3600, (tod % 3600) / 60, tod % 60)
}

pub fn atools_root() -> PathBuf {
    if let Ok(root) = std::env::var("ATOOLS_ROOT") {
        if !root.trim().is_empty() {
            return PathBuf::from(root.trim());
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn fleet_unit_path() -> PathBuf {
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.join(".config/systemd/user").join(FLEET_UNIT)
}

pub fn systemctl_user(args: &[&str]) -> Result<(i32, String, String), String> {
    let mut argv = vec!["systemctl".into(), "--user".into()];
    argv.extend(args.iter().map(|s| (*s).to_string()));
    let mut cmd_env = std::env::vars().collect::<Vec<_>>();
    if !cmd_env.iter().any(|(k, _)| k == "XDG_RUNTIME_DIR") {
        let uid = uzers_uid();
        cmd_env.push(("XDG_RUNTIME_DIR".into(), format!("/run/user/{uid}")));
    }
    run_cmd_env(&argv, Duration::from_secs(20), &cmd_env)
}

fn uzers_uid() -> u32 {
    // libc getuid without an extra crate: read /proc/self.
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|text| {
            text.lines().find_map(|ln| {
                let rest = ln.strip_prefix("Uid:")?;
                rest.split_whitespace().next()?.parse().ok()
            })
        })
        .unwrap_or(0)
}

fn run_cmd_env(argv: &[String], timeout: Duration, env: &[(String, String)]) -> Result<(i32, String, String), String> {
    if argv.is_empty() {
        return Err("empty argv".into());
    }
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]).envs(env.iter().map(|(k, v)| (k.as_str(), v.as_str())));
    cmd.stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| e.to_string())?;
    let start = std::time::Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if start.elapsed() >= timeout => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("timeout after {}s", timeout.as_secs()));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(30)),
            Err(err) => return Err(err.to_string()),
        }
    };
    let mut stdout = String::new();
    let mut stderr = String::new();
    if let Some(mut out) = child.stdout.take() {
        use std::io::Read;
        let _ = out.read_to_string(&mut stdout);
    }
    if let Some(mut err) = child.stderr.take() {
        use std::io::Read;
        let _ = err.read_to_string(&mut stderr);
    }
    Ok((status.code().unwrap_or(1), stdout, stderr))
}

pub fn daemon_running() -> bool {
    let Ok(rd) = std::fs::read_dir("/proc") else { return false };
    let self_pid = std::process::id().to_string();
    for ent in rd.flatten() {
        let name = ent.file_name();
        let Some(pid) = name.to_str() else { continue };
        if !pid.chars().all(|c| c.is_ascii_digit()) || pid == self_pid {
            continue;
        }
        let Ok(raw) = std::fs::read(ent.path().join("cmdline")) else { continue };
        let decoded: Vec<String> = raw
            .split(|b| *b == 0)
            .filter(|p| !p.is_empty())
            .map(|p| String::from_utf8_lossy(p).into_owned())
            .collect();
        let py = decoded.first().is_some_and(|p| p.ends_with("python") || p.ends_with("python3"));
        let fleet_mod = decoded.iter().any(|p| p.contains("fleet.daemon"))
            || (decoded.get(1).map(String::as_str) == Some("-m") && decoded.get(2).map(String::as_str) == Some("fleet"));
        if decoded.len() >= 3 && py && fleet_mod {
            return true;
        }
        if decoded.first().is_some_and(|p| Path::new(p).file_name().and_then(|s| s.to_str()) == Some("afleet")) {
            return true;
        }
    }
    false
}

pub fn fleet_status() -> bool {
    if systemctl_user(&["is-active", "--quiet", FLEET_UNIT]).map(|(c, _, _)| c == 0).unwrap_or(false) {
        return true;
    }
    if daemon_running() {
        return true;
    }
    crate::core::proc::list_active_names().iter().any(|n| n == FLEET_SESSION_NAME)
}

pub fn fleet_path_env() -> String {
    let home_bin = std::env::var_os("HOME")
        .map(|h| PathBuf::from(h).join(".local/bin").display().to_string())
        .unwrap_or_default();
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/bin:/bin".into());
    let mut seen = std::collections::BTreeSet::new();
    let mut parts = Vec::new();
    for p in std::iter::once(home_bin.as_str()).chain(path.split(':')) {
        if p.is_empty() || !seen.insert(p.to_string()) {
            continue;
        }
        parts.push(p.to_string());
    }
    parts.join(":")
}

pub fn write_fleet_unit() -> PathBuf {
    let log = fleet_log_path();
    if let Some(parent) = log.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let unit = fleet_unit_path();
    if let Some(parent) = unit.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let root = atools_root();
    let exe = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("afleet"));
    let path_env = fleet_path_env();
    let body = format!(
        "[Unit]\nDescription=arouter Telegram fleet daemon\nAfter=default.target\n\n[Service]\nType=simple\nWorkingDirectory={root}\nEnvironment=PYTHONUNBUFFERED=1\nEnvironment=PYTHONPATH=src\nEnvironment=ATOOLS_TELEGRAM_AUDIT_LOG=/var/log/atools/telegram_wiretap.jsonl\nUnsetEnvironment=ATOOLS_TOPIC_TTL_HOURS\nEnvironment=PATH={path_env}\nExecStart={exe}\nRestart=always\nRestartSec=2\nStandardOutput=append:{log}\nStandardError=append:{log}\n\n[Install]\nWantedBy=default.target\n",
        root = root.display(),
        exe = exe.display(),
        log = log.display(),
    );
    let _ = crate::atomic_file::atomic_write_text(&unit, &body);
    unit
}

fn sh_quote(text: &str) -> String {
    format!("'{}'", text.replace('\'', "'\\''"))
}

pub fn start_fleet_tmux() -> bool {
    if crate::core::proc::which("tmux").is_none() {
        return false;
    }
    let log = fleet_log_path();
    if let Some(parent) = log.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let log_q = sh_quote(&log.display().to_string());
    let path_q = sh_quote(&fleet_path_env());
    let exe = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("afleet"));
    let exe_q = sh_quote(&exe.display().to_string());
    let cmd = format!(
        "while true; do echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet start\" >> {log_q}; PATH={path_q} PYTHONUNBUFFERED=1 PYTHONPATH=src ATOOLS_TELEGRAM_AUDIT_LOG=/var/log/atools/telegram_wiretap.jsonl {exe_q} >> {log_q} 2>&1; ec=$?; echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet exit $ec\" >> {log_q}; sleep 2; done"
    );
    let argv = vec![
        "tmux".into(),
        "new-session".into(),
        "-d".into(),
        "-s".into(),
        FLEET_SESSION_NAME.into(),
        "-c".into(),
        atools_root().display().to_string(),
        cmd,
    ];
    matches!(run_cmd(&argv, Duration::from_secs(15), None), Ok((0, _, _)))
}

pub fn start_fleet() -> bool {
    if fleet_status() {
        return true;
    }
    let _ = run_cmd(&["tmux".into(), "kill-session".into(), "-t".into(), FLEET_SESSION_NAME.into()], Duration::from_secs(10), None);
    let _ = write_fleet_unit();
    let _ = systemctl_user(&["daemon-reload"]);
    if let Ok((code, _, err)) = systemctl_user(&["enable", "--now", FLEET_UNIT]) {
        if code == 0 && fleet_status() {
            fleet_log("supervisor=systemd unit=arouter-fleet.service");
            return true;
        }
        fleet_log(&format!("systemd start failed rc={code} {}", err.trim()));
    }
    if start_fleet_tmux() {
        fleet_log("supervisor=tmux-loop (systemd unavailable)");
        return true;
    }
    fleet_status()
}

pub fn stop_fleet() -> bool {
    let reg = load_topics_registry();
    let topics = reg.get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    let mut keep = Vec::new();
    let mut candidates: std::collections::BTreeSet<String> = topics.keys().cloned().collect();
    let meta = session_meta();
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(&meta) {
            for ent in rd.flatten() {
                let name = ent.file_name().to_string_lossy().into_owned();
                if let Some(stem) = name.strip_suffix(".tg_topic") {
                    candidates.insert(stem.to_string());
                }
            }
        }
    }
    for sess in candidates {
        let rec = topics.get(&sess).and_then(|v| v.as_object());
        if rec.and_then(|r| r.get("keep")).and_then(|v| v.as_bool()).unwrap_or(false) {
            keep.push(sess);
            continue;
        }
        if rec.and_then(|r| r.get("state")).and_then(|v| v.as_str()) == Some("purged") {
            continue;
        }
        let _ = delete_forum_topic(&sess, None);
    }
    let _ = purge_unclosed_ledger_topics(&keep, 0.4);
    let _ = systemctl_user(&["disable", "--now", FLEET_UNIT]);
    let _ = run_cmd(&["tmux".into(), "kill-session".into(), "-t".into(), FLEET_SESSION_NAME.into()], Duration::from_secs(10), None);
    !fleet_status()
}
