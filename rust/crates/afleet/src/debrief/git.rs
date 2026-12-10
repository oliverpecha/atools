use std::path::Path;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

fn git_stdout(cwd: &Path, args: &[&str]) -> Option<String> {
    if !cwd.is_dir() {
        return None;
    }
    let mut child = Command::new("git")
        .arg("-C")
        .arg(cwd)
        .args(args)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() {
                    return None;
                }
                let mut out = String::new();
                if let Some(mut stdout) = child.stdout.take() {
                    use std::io::Read;
                    let _ = stdout.read_to_string(&mut out);
                }
                return Some(out);
            }
            Ok(None) => {
                if start.elapsed() >= Duration::from_secs(3) {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                thread::sleep(Duration::from_millis(30));
            }
            Err(_) => return None,
        }
    }
}

pub(crate) fn git_dirty_count(cwd: Option<&str>) -> i64 {
    let fallback = Path::new("/root/atools");
    let work = cwd.filter(|p| Path::new(p).is_dir()).unwrap_or("/root/atools");
    let path = Path::new(work);
    if !path.is_dir() && !fallback.is_dir() {
        return 0;
    }
    let dir = if path.is_dir() { path } else { fallback };
    match git_stdout(dir, &["status", "--porcelain"]) {
        Some(text) => text.lines().filter(|ln| !ln.trim().is_empty()).count() as i64,
        None => 0,
    }
}

pub(crate) fn git_status_short(cwd: &str) -> Vec<String> {
    let path = Path::new(cwd);
    if !path.is_dir() {
        return Vec::new();
    }
    match git_stdout(path, &["status", "-s"]) {
        Some(text) => text
            .lines()
            .map(str::trim)
            .filter(|ln| !ln.is_empty())
            .take(8)
            .map(|s| s.to_string())
            .collect(),
        None => Vec::new(),
    }
}
