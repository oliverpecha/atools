//! curl child process and byte-for-byte response streaming.

use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Read, Write};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use super::super::has_substantive_sse_payload;
use tempfile::TempDir;

use super::{curl_command_args, fmt_secs, headers_complete, CURL, ERR_CAP, HOP};

pub(super) fn client_gone(err: &std::io::Error) -> bool {
    matches!(err.kind(), ErrorKind::BrokenPipe | ErrorKind::ConnectionReset | ErrorKind::ConnectionAborted)
}

enum PipeMsg {
    Bytes(Vec<u8>),
    End,
}

pub(super) struct CurlProc {
    child: Child,
    rx: Option<std::sync::mpsc::Receiver<PipeMsg>>,
    reader: Option<JoinHandle<()>>,
    err_reader: Option<JoinHandle<()>>,
    stderr: Arc<Mutex<String>>,
    scratch: TempDir,
    pub(super) dump: PathBuf,
}

impl Drop for CurlProc {
    fn drop(&mut self) {
        let _ = self.scratch.path();
        let _ = self.child.kill();
        let _ = self.child.wait();
        self.rx.take();
        if let Some(handle) = self.reader.take() {
            let _ = handle.join();
        }
        if let Some(handle) = self.err_reader.take() {
            let _ = handle.join();
        }
    }
}

fn write_private(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let mut file = OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    file.set_permissions(fs::Permissions::from_mode(0o600))?;
    Ok(())
}

fn create_scratch(body: &[u8]) -> std::io::Result<(TempDir, PathBuf, Option<PathBuf>)> {
    let dir = tempfile::Builder::new().prefix("arouter-curl-").tempdir()?;
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700))?;
    let dump = dir.path().join("headers");
    write_private(&dump, b"")?;
    let body_path = if body.is_empty() {
        None
    } else {
        let path = dir.path().join("body");
        write_private(&path, body)?;
        Some(path)
    };
    Ok((dir, dump, body_path))
}

pub(super) fn private_curl_scratch_modes(body: &[u8]) -> std::io::Result<(u32, u32)> {
    let (dir, dump, body_path) = create_scratch(body)?;
    let dir_mode = fs::metadata(dir.path())?.permissions().mode() & 0o777;
    let file = body_path.as_deref().unwrap_or(dump.as_path());
    let file_mode = fs::metadata(file)?.permissions().mode() & 0o777;
    Ok((dir_mode, file_mode))
}

pub(super) fn spawn_curl(url: &str, method: &str, headers: &[(String, String)], body: &[u8], timeout: f64) -> std::io::Result<CurlProc> {
    let (dir, dump, body_path) = create_scratch(body)?;
    let args = curl_command_args(url, method, headers, body_path.as_deref(), &dump, timeout);
    let mut cmd = Command::new(CURL);
    cmd.args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env("NO_PROXY", "*")
        .env_remove("http_proxy")
        .env_remove("https_proxy")
        .env_remove("HTTP_PROXY")
        .env_remove("HTTPS_PROXY")
        .env_remove("ALL_PROXY")
        .env_remove("all_proxy");
    let mut child = cmd.spawn()?;
    let stdout = child.stdout.take().ok_or_else(|| std::io::Error::other("curl stdout"))?;
    let stderr = child.stderr.take().ok_or_else(|| std::io::Error::other("curl stderr"))?;
    let (tx, rx) = std::sync::mpsc::sync_channel(8);
    let reader = thread::spawn(move || {
        let mut stdout = stdout;
        let mut buf = [0u8; 4096];
        loop {
            match stdout.read(&mut buf) {
                Ok(0) => {
                    let _ = tx.send(PipeMsg::End);
                    break;
                }
                Ok(n) => {
                    if tx.send(PipeMsg::Bytes(buf[..n].to_vec())).is_err() {
                        break;
                    }
                }
                Err(_) => {
                    let _ = tx.send(PipeMsg::End);
                    break;
                }
            }
        }
    });
    let err_buf = Arc::new(Mutex::new(String::new()));
    let err_clone = err_buf.clone();
    let err_reader = thread::spawn(move || {
        let mut stderr = stderr;
        let mut text = String::new();
        let mut buf = [0u8; 1024];
        loop {
            match stderr.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    if text.len() < 8192 {
                        let take = n.min(8192 - text.len());
                        text.push_str(&String::from_utf8_lossy(&buf[..take]));
                    }
                }
            }
        }
        let mut slot = err_clone.lock().unwrap_or_else(|e| e.into_inner());
        *slot = text;
    });
    Ok(CurlProc { child, rx: Some(rx), reader: Some(reader), err_reader: Some(err_reader), stderr: err_buf, scratch: dir, dump })
}

fn pull(proc: &CurlProc, wait: Duration) -> Option<Vec<u8>> {
    let rx = proc.rx.as_ref()?;
    match rx.recv_timeout(wait) {
        Ok(PipeMsg::Bytes(buf)) => Some(buf),
        Ok(PipeMsg::End) | Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => None,
        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => Some(Vec::new()),
    }
}

pub(super) fn read_dump(path: &Path) -> String {
    fs::read_to_string(path).unwrap_or_default()
}

fn stderr_text(proc: &CurlProc) -> String {
    proc.stderr.lock().map(|g| g.trim().to_string()).unwrap_or_default()
}

pub(super) enum AttemptKind {
    Retry,
    Committed { midstream: String },
    Transport { message: String },
}

pub(super) struct AttemptOut {
    pub(super) kind: AttemptKind,
    pub(super) status: i32,
    pub(super) headers: Vec<(String, String)>,
    pub(super) err_body: Vec<u8>,
    pub(super) request_id: String,
}

pub(super) fn write_fixed(client: &mut dyn Write, status: u16, reason: &str, content_type: &str, body: &[u8]) -> std::io::Result<()> {
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    client.write_all(head.as_bytes())?;
    client.write_all(body)?;
    client.flush()
}

fn write_payload(client: &mut dyn Write, data: &[u8], chunked: bool) -> std::io::Result<()> {
    if data.is_empty() {
        return Ok(());
    }
    if chunked {
        client.write_all(format!("{:x}\r\n", data.len()).as_bytes())?;
        client.write_all(data)?;
        client.write_all(b"\r\n")?;
    } else {
        client.write_all(data)?;
    }
    client.flush()
}

pub(super) fn write_head(client: &mut dyn Write, status: u16, reason: &str, headers: &[(String, String)]) -> std::io::Result<bool> {
    let mut out = format!("HTTP/1.1 {status} {reason}\r\n");
    let mut has_len = false;
    for (k, v) in headers {
        let lower = k.to_ascii_lowercase();
        if HOP.iter().any(|hop| *hop == lower) {
            continue;
        }
        if lower == "content-length" {
            has_len = true;
        }
        out.push_str(&format!("{k}: {v}\r\n"));
    }
    let chunked = !has_len;
    if chunked {
        out.push_str("Transfer-Encoding: chunked\r\n");
    }
    out.push_str("Connection: close\r\n\r\n");
    client.write_all(out.as_bytes())?;
    client.flush()?;
    Ok(chunked)
}

pub(super) fn transport_message(proc: &CurlProc, fallback: &str) -> String {
    let err = stderr_text(proc);
    if err.is_empty() {
        format!("llm_proxy upstream error: {fallback}\n")
    } else {
        format!("llm_proxy upstream error: {err}\n")
    }
}

pub(super) fn await_headers(proc: &CurlProc, pending: &mut Vec<u8>, timeout: Duration) -> bool {
    let started = Instant::now();
    let mut ended = false;
    loop {
        let dump = read_dump(&proc.dump);
        if headers_complete(&dump) {
            return true;
        }
        if ended || started.elapsed() >= timeout {
            return headers_complete(&read_dump(&proc.dump));
        }
        match pull(proc, Duration::from_millis(20)) {
            Some(buf) if buf.is_empty() => {}
            Some(buf) => pending.extend(buf),
            None => ended = true,
        }
    }
}

pub(super) fn drain_error(proc: &CurlProc, body: &mut Vec<u8>, timeout: Duration) {
    let started = Instant::now();
    while body.len() < ERR_CAP && started.elapsed() < timeout {
        match pull(proc, Duration::from_millis(50)) {
            Some(buf) if buf.is_empty() => {}
            Some(buf) => body.extend(buf),
            None => break,
        }
    }
    if body.len() > ERR_CAP {
        body.truncate(ERR_CAP);
    }
}

pub(super) fn stream_rest(client: &mut dyn Write, proc: &CurlProc, chunked: bool, is_sse: bool, idle: Duration, pending: &[u8]) -> Result<String, String> {
    let mut last_payload = Instant::now();
    let mut aborted = String::new();
    let note = |chunk: &[u8], last: &mut Instant, idle_hit: &mut String| {
        if idle.is_zero() {
            return;
        }
        if !is_sse || has_substantive_sse_payload(chunk) {
            *last = Instant::now();
        }
        if is_sse && last.elapsed() >= idle {
            *idle_hit = format!("stream_idle_timeout ({}s)", fmt_secs(idle.as_secs_f64()));
        }
    };
    if !pending.is_empty() {
        note(pending, &mut last_payload, &mut aborted);
        if let Err(err) = write_payload(client, pending, chunked) {
            return Err(if client_gone(&err) { String::new() } else { err.to_string() });
        }
        if !aborted.is_empty() {
            return Ok(aborted);
        }
    }
    loop {
        if !aborted.is_empty() {
            break;
        }
        match pull(proc, Duration::from_millis(50)) {
            Some(buf) if buf.is_empty() => {
                if !idle.is_zero() && last_payload.elapsed() >= idle {
                    aborted = format!("stream_idle_timeout ({}s)", fmt_secs(idle.as_secs_f64()));
                }
            }
            Some(buf) => {
                note(&buf, &mut last_payload, &mut aborted);
                if let Err(err) = write_payload(client, &buf, chunked) {
                    return Err(if client_gone(&err) { String::new() } else { err.to_string() });
                }
            }
            None => break,
        }
    }
    if aborted.is_empty() && chunked {
        if let Err(err) = client.write_all(b"0\r\n\r\n").and_then(|()| client.flush()) {
            if !client_gone(&err) {
                return Err(err.to_string());
            }
        }
    }
    Ok(aborted)
}

