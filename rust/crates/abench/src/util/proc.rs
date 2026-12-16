//! Subprocess, filesystem copy, and Python bridge helpers. No `unsafe`.

use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::thread;
use std::time::{Duration, Instant};

pub(crate) fn which(bin: &str) -> Option<PathBuf> {
    if bin.contains('/') {
        let path = PathBuf::from(bin);
        return if is_exec(&path) { Some(path) } else { None };
    }
    let path = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path) {
        let cand = dir.join(bin);
        if is_exec(&cand) {
            return Some(cand);
        }
    }
    None
}

fn is_exec(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    meta.is_file() && meta.permissions().mode() & 0o111 != 0
}

pub(crate) fn shlex_quote(s: &str) -> String {
    if s.is_empty() {
        return "''".into();
    }
    let safe = s.chars().all(|c| {
        matches!(
            c,
            'a'..='z' | 'A'..='Z' | '0'..='9' | '_' | '@' | '%' | '+' | '=' | ':' | ',' | '.' | '/' | '-'
        )
    });
    if safe {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "'\"'\"'"))
    }
}

pub(crate) fn exit_code_py(status: ExitStatus) -> i32 {
    if let Some(code) = status.code() {
        return code;
    }
    if let Some(sig) = status.signal() {
        return -sig;
    }
    1
}

pub(crate) fn wait_child(child: &mut Child, timeout: Duration) -> io::Result<Option<ExitStatus>> {
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        if start.elapsed() >= timeout {
            return Ok(None);
        }
        thread::sleep(Duration::from_millis(50));
    }
}

pub(crate) fn kill_process_group(child: &mut Child) {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return;
    }
    let pid = child.id();
    let _ = Command::new("kill")
        .args(["-TERM", &format!("-{pid}")])
        .status();
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) if start.elapsed() < Duration::from_secs(3) => {
                thread::sleep(Duration::from_millis(50))
            }
            _ => break,
        }
    }
    let _ = Command::new("kill")
        .args(["-KILL", &format!("-{pid}")])
        .status();
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) if start.elapsed() < Duration::from_secs(2) => {
                thread::sleep(Duration::from_millis(50))
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return;
            }
        }
    }
}

pub(crate) fn signal_pid(pid: i32, sig: &str) {
    let _ = Command::new("kill").args([sig, &pid.to_string()]).status();
}

pub(crate) fn copy_tree(src: &Path, dst: &Path) -> io::Result<()> {
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let to = dst.join(entry.file_name());
        let ft = entry.file_type()?;
        let path = entry.path();
        let follow_dir = if ft.is_symlink() {
            fs::metadata(&path).map(|m| m.is_dir()).unwrap_or(false)
        } else {
            ft.is_dir()
        };
        if follow_dir {
            fs::create_dir_all(&to)?;
            copy_tree(&path, &to)?;
        } else {
            if let Some(parent) = to.parent() {
                fs::create_dir_all(parent)?;
            }
            fs::copy(&path, &to)?;
        }
    }
    Ok(())
}

pub(crate) fn capture_git_diff_stat(ws_dir: &Path) -> String {
    if !ws_dir.join(".git").exists() {
        return String::new();
    }
    let mut child = match Command::new("git")
        .args(["diff", "--stat"])
        .current_dir(ws_dir)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    {
        Ok(child) => child,
        Err(_) => return String::new(),
    };
    match wait_child(&mut child, Duration::from_secs(10)) {
        Ok(Some(_)) => {
            let mut stdout = child.stdout.take();
            let mut buf = String::new();
            if let Some(out) = stdout.as_mut() {
                let _ = out.read_to_string(&mut buf);
            }
            buf.trim().to_string()
        }
        Ok(None) => {
            kill_process_group(&mut child);
            String::new()
        }
        Err(_) => String::new(),
    }
}

pub(crate) struct PyStream {
    pub child: Child,
    pub lines: BufReader<std::process::ChildStdout>,
    err_path: PathBuf,
}

fn repo_python_src() -> Option<PathBuf> {
    if let Some(root) = std::env::var_os("ATOOLS_DOCS_ROOT") {
        let src = PathBuf::from(root).join("src");
        if src.is_dir() {
            return Some(src);
        }
    }
    let src = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../src");
    if src.is_dir() {
        Some(src)
    } else {
        None
    }
}

fn pythonpath_value() -> Option<std::ffi::OsString> {
    let src = repo_python_src()?;
    let mut pp = src.into_os_string();
    if let Some(existing) = std::env::var_os("PYTHONPATH") {
        if !existing.is_empty() {
            pp.push(":");
            pp.push(existing);
        }
    }
    Some(pp)
}

pub(crate) fn spawn_python(script: &str, stdin_data: &[u8]) -> Result<PyStream, String> {
    let err_file = tempfile::NamedTempFile::new().map_err(|e| format!("temp stderr: {e}"))?;
    let err_path = err_file.path().to_path_buf();
    let err_handle = err_file
        .reopen()
        .map_err(|e| format!("reopen stderr: {e}"))?;
    // Keep the NamedTempFile alive until the child has the fd, then persist the path.
    let mut cmd = Command::new("/usr/bin/python3");
    cmd.arg("-u")
        .arg("-c")
        .arg(script)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::from(err_handle));
    if let Some(pp) = pythonpath_value() {
        cmd.env("PYTHONPATH", pp);
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to run python3: {e}"))?;
    if let Some(mut sin) = child.stdin.take() {
        sin.write_all(stdin_data)
            .map_err(|e| format!("python stdin: {e}"))?;
    }
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "python stdout missing".to_string())?;
    // Leak the tempfile delete-on-drop by persisting into the same path via keep().
    let _ = err_file.keep().map_err(|e| e.error);
    Ok(PyStream {
        child,
        lines: BufReader::new(stdout),
        err_path,
    })
}

impl PyStream {
    pub(crate) fn read_stderr(&self) -> String {
        fs::read_to_string(&self.err_path).unwrap_or_default()
    }

    pub(crate) fn close(&mut self) -> Result<ExitStatus, String> {
        let status = self.child.wait().map_err(|e| e.to_string())?;
        let _ = fs::remove_file(&self.err_path);
        Ok(status)
    }
}

pub(crate) fn python_run(
    script: &str,
    stdin_data: &[u8],
) -> Result<(ExitStatus, String, String), String> {
    let mut stream = spawn_python(script, stdin_data)?;
    let mut stdout = String::new();
    let mut line = String::new();
    while stream
        .lines
        .read_line(&mut line)
        .map_err(|e| e.to_string())?
        > 0
    {
        stdout.push_str(&line);
        line.clear();
    }
    let stderr = stream.read_stderr();
    let status = stream.close()?;
    Ok((status, stdout, stderr))
}

/// Apply `process_group(0)` so the child can be signalled as a group.
pub(crate) fn new_session(cmd: &mut Command) {
    cmd.process_group(0);
}

pub(crate) fn elapsed_secs(start: Instant) -> i64 {
    start.elapsed().as_secs() as i64
}

pub(crate) fn monotonic_elapsed(start: Instant) -> f64 {
    super::pyfmt::round_digits(start.elapsed().as_secs_f64(), 1)
}
