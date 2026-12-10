//! OpenAI-compatible SSE adapter. HTTPS streaming uses `/usr/bin/curl` (`-sS -N --no-buffer`).

use std::ffi::OsStr;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::Path;
use std::process::{ChildStderr, ChildStdout, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Map, Value};

use super::base::{
    is_known_nvidia_404, load_secret_from_env_or_dotenv, nvidia_404_result, Adapter, HeartbeatFn,
};
use super::openai_params::{build_payload, int_param, resolve_endpoint};
use super::openai_parse::{
    absorb_sse_line, http_error, is_success, push_clip, transport_error, DumpKind, DumpState,
    SseCtrl, SseFailure, SseState, MAX_ERR_BODY,
};
use crate::schema::{AdapterResult, RunSpec, SuiteConfig};
use crate::util::{elapsed_secs, monotonic_elapsed, num_i, py_float, py_json_dumps, py_tuple_strs};

pub struct DirectOpenAISSEAdapter;

impl Adapter for DirectOpenAISSEAdapter {
    fn name(&self) -> &'static str {
        "direct_openai_sse"
    }

    fn preflight(&self, spec: &RunSpec) -> (bool, String) {
        if is_known_nvidia_404(&spec.model) {
            return (
                true,
                format!(
                    "known NVIDIA NIM 404 (will emit clean 404 stub): {}",
                    spec.model
                ),
            );
        }
        let (_prov, api_url, _model, env_names) = resolve_endpoint(spec);
        if api_url.is_empty() {
            return (false, "No api_url/api_base configured for provider".into());
        }
        if !env_names.is_empty() && load_secret_from_env_or_dotenv(&env_names, None).is_none() {
            return (
                false,
                format!("Missing API key in {}", py_tuple_strs(&env_names)),
            );
        }
        let note = if env_names.is_empty() {
            "auth=none"
        } else {
            "key_present=True"
        };
        (true, format!("endpoint={api_url} {note}"))
    }

    fn run(
        &self,
        suite: &SuiteConfig,
        spec: &RunSpec,
        staged_prompt: &str,
        work_dir: &Path,
        heartbeat: Option<&HeartbeatFn<'_>>,
    ) -> AdapterResult {
        if is_known_nvidia_404(&spec.model) {
            return nvidia_404_result(&spec.model, None);
        }
        let (_prov, api_url, model_id, env_names) = resolve_endpoint(spec);
        if api_url.is_empty() {
            return simple_err(2, "No api_url/api_base configured for direct_openai_sse");
        }
        let api_key = if env_names.is_empty() {
            String::new()
        } else {
            match load_secret_from_env_or_dotenv(&env_names, None) {
                Some(k) => k,
                None => {
                    return simple_err(
                        2,
                        &format!("Missing API key ({})", py_tuple_strs(&env_names)),
                    )
                }
            }
        };
        let payload = match build_payload(suite, spec, staged_prompt, &model_id) {
            Ok(p) => py_json_dumps(&p),
            Err(err) => return simple_err(1, &err),
        };
        let sock = match int_param(spec, "sock_timeout_sec", 600) {
            Ok(v) => v,
            Err(err) => return simple_err(1, &err),
        };
        let hb_default = json!(30);
        let hb_interval = match py_float(spec.params.get("heartbeat_sec").unwrap_or(&hb_default)) {
            Ok(v) => v,
            Err(err) => return simple_err(1, &err),
        };
        match post_sse(
            &api_url,
            &payload,
            &api_key,
            sock,
            heartbeat,
            hb_interval,
            &spec.slug,
        ) {
            SseOutcome::Spawn(err) => simple_err(1, &err),
            SseOutcome::Done {
                elapsed,
                state: Ok(state),
            } => finish_ok(work_dir, spec, elapsed, state, &api_url, &model_id),
            SseOutcome::Done {
                elapsed,
                state: Err(err),
            } => httpish_err(
                err.exit_code,
                elapsed,
                &err.error,
                &err.raw,
                &api_url,
                &model_id,
                err.http_status,
            ),
        }
    }
}

enum SseOutcome {
    Spawn(String),
    Done {
        elapsed: f64,
        state: Result<SseState, SseFailure>,
    },
}

struct ReadDone {
    state: SseState,
    err_body: String,
    status: i32,
    saw_done: bool,
    io_err: Option<String>,
}

fn curl_command(url: &str, data_spec: &OsStr, api_key: &str, timeout_sec: i64) -> Command {
    let mut cmd = Command::new("/usr/bin/curl");
    cmd.arg("-sS")
        .arg("-N")
        .arg("--no-buffer")
        .arg("-L")
        .arg("--proto")
        .arg("=http,https")
        .arg("--proto-redir")
        .arg("=http,https")
        .arg("--http1.1")
        .arg("-X")
        .arg("POST")
        .arg("-D")
        .arg("-")
        .arg("-H")
        .arg("Content-Type: application/json")
        .arg("-H")
        .arg("Accept: text/event-stream")
        .arg("-H")
        .arg("Expect:");
    if !api_key.is_empty() {
        cmd.arg("-H")
            .arg(format!("Authorization: Bearer {api_key}"));
    }
    if timeout_sec > 0 {
        let timeout = timeout_sec.to_string();
        cmd.arg("--connect-timeout").arg(&timeout);
        cmd.arg("--speed-time").arg(&timeout);
        cmd.arg("--speed-limit").arg("1");
    }
    cmd.arg("--data-binary").arg(data_spec);
    // Keep a caller-supplied URL from being parsed as another curl flag.
    cmd.arg("--").arg(url);
    cmd
}

fn post_sse(
    url: &str,
    payload: &str,
    api_key: &str,
    timeout_sec: i64,
    heartbeat: Option<&HeartbeatFn<'_>>,
    hb_interval: f64,
    slug: &str,
) -> SseOutcome {
    let started = Instant::now();
    let mut body_file = match tempfile::NamedTempFile::new() {
        Ok(file) => file,
        Err(err) => return SseOutcome::Spawn(format!("payload temp: {err}")),
    };
    if let Err(err) = body_file
        .write_all(payload.as_bytes())
        .and_then(|_| body_file.flush())
    {
        return SseOutcome::Spawn(format!("payload temp: {err}"));
    }
    let mut data_spec = std::ffi::OsString::from("@");
    data_spec.push(body_file.path());
    let mut cmd = curl_command(url, &data_spec, api_key, timeout_sec);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(err) => return SseOutcome::Spawn(format!("failed to run curl: {err}")),
    };
    let stderr_pipe = child.stderr.take();
    let stdout_pipe = child.stdout.take();
    let err_thread = thread::spawn(move || slurp_stderr(stderr_pipe));
    let read = match stdout_pipe {
        Some(stdout) => {
            let lines = spawn_line_reader(stdout);
            read_stdout(lines, timeout_sec, heartbeat, hb_interval, slug, started)
        }
        None => ReadDone {
            state: SseState::default(),
            err_body: String::new(),
            status: 0,
            saw_done: false,
            io_err: Some("curl stdout missing".into()),
        },
    };
    if read.saw_done || read.io_err.is_some() {
        let _ = child.kill();
    }
    let waited = child.wait();
    let stderr = err_thread.join().unwrap_or_default();
    drop(body_file);
    conclude(started, read, waited, stderr)
}

fn slurp_stderr(pipe: Option<ChildStderr>) -> String {
    let Some(pipe) = pipe else {
        return String::new();
    };
    let mut buf = Vec::new();
    let _ = BufReader::new(pipe).read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).into_owned()
}

enum PipeMsg {
    Line(String),
    Eof,
    Err(String),
}

fn spawn_line_reader(stdout: ChildStdout) -> Receiver<PipeMsg> {
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut buf = Vec::new();
        loop {
            match read_lossy_line(&mut reader, &mut buf) {
                Ok(Some(line)) => {
                    if tx.send(PipeMsg::Line(line)).is_err() {
                        break;
                    }
                }
                Ok(None) => {
                    let _ = tx.send(PipeMsg::Eof);
                    break;
                }
                Err(err) => {
                    let _ = tx.send(PipeMsg::Err(err.to_string()));
                    break;
                }
            }
        }
    });
    rx
}

fn read_stdout(
    lines: Receiver<PipeMsg>,
    timeout_sec: i64,
    heartbeat: Option<&HeartbeatFn<'_>>,
    hb_interval: f64,
    slug: &str,
    started: Instant,
) -> ReadDone {
    let idle = if timeout_sec > 0 {
        Duration::from_secs(timeout_sec as u64)
    } else {
        Duration::from_secs(24 * 60 * 60)
    };
    let mut dump = DumpState::new();
    let mut state = SseState::default();
    let mut err_body = String::new();
    let mut saw_done = false;
    let mut last_hb = started;
    let mut io_err = None;
    loop {
        let line = match lines.recv_timeout(idle) {
            Ok(PipeMsg::Line(line)) => line,
            Ok(PipeMsg::Eof) | Err(RecvTimeoutError::Disconnected) => break,
            Ok(PipeMsg::Err(err)) => {
                io_err = Some(err);
                break;
            }
            Err(RecvTimeoutError::Timeout) => {
                io_err = Some(format!("timed out after {timeout_sec}s"));
                break;
            }
        };
        if dump.push(&line) == DumpKind::Meta {
            continue;
        }
        if dump.status == 0 || is_success(dump.status) {
            match absorb_sse_line(line.trim(), &mut state) {
                SseCtrl::Done => {
                    saw_done = true;
                    break;
                }
                SseCtrl::Data => {
                    if let Some(hb) = heartbeat {
                        let now = Instant::now();
                        if now.duration_since(last_hb).as_secs_f64() >= hb_interval {
                            last_hb = now;
                            hb(
                                slug,
                                elapsed_secs(started),
                                state.r_chars as i64,
                                state.c_chars as i64,
                            );
                        }
                    }
                }
                SseCtrl::Skip => {}
            }
        } else {
            push_clip(&mut err_body, &line, MAX_ERR_BODY);
        }
    }
    ReadDone {
        state,
        err_body,
        status: dump.status,
        saw_done,
        io_err,
    }
}

fn read_lossy_line(
    reader: &mut impl BufRead,
    buf: &mut Vec<u8>,
) -> std::io::Result<Option<String>> {
    buf.clear();
    if reader.read_until(b'\n', buf)? == 0 {
        return Ok(None);
    }
    if buf.last() == Some(&b'\n') {
        buf.pop();
    }
    if buf.last() == Some(&b'\r') {
        buf.pop();
    }
    Ok(Some(String::from_utf8_lossy(buf).into_owned()))
}

fn conclude(
    started: Instant,
    read: ReadDone,
    waited: std::io::Result<ExitStatus>,
    stderr: String,
) -> SseOutcome {
    let elapsed = monotonic_elapsed(started);
    if read.status > 0 && !is_success(read.status) {
        let err = http_error(read.status, &read.err_body);
        return SseOutcome::Done {
            elapsed,
            state: Err(err),
        };
    }
    if let Some(msg) = read.io_err {
        return SseOutcome::Done {
            elapsed,
            state: Err(transport_error(&msg, 1)),
        };
    }
    let exit = match waited {
        Ok(status) => status,
        Err(err) => {
            return SseOutcome::Done {
                elapsed,
                state: Err(transport_error(&err.to_string(), 1)),
            }
        }
    };
    if is_success(read.status) && (exit.success() || read.saw_done) {
        return SseOutcome::Done {
            elapsed,
            state: Ok(read.state),
        };
    }
    let code = exit.code().unwrap_or(1);
    SseOutcome::Done {
        elapsed,
        state: Err(transport_error(&stderr, code)),
    }
}

fn finish_ok(
    work_dir: &Path,
    spec: &RunSpec,
    elapsed: f64,
    state: SseState,
    api_url: &str,
    model_id: &str,
) -> AdapterResult {
    let content = state.content.join("");
    let reasoning = state.reasoning.join("");
    let run_dir = work_dir.join("runs").join(&spec.slug);
    let _ = fs::create_dir_all(&run_dir);
    if !reasoning.is_empty() {
        let _ = crate::util::atomic_write_str(&run_dir.join("reasoning.txt"), &reasoning);
    }
    let mut extra = Map::new();
    extra.insert("api_url".into(), Value::String(api_url.to_string()));
    extra.insert("wire_model".into(), Value::String(model_id.to_string()));
    AdapterResult {
        ok: true,
        exit_code: 0,
        elapsed_sec: elapsed,
        raw_output: content.clone(),
        content,
        reasoning,
        finish_reason: state.finish,
        usage: state.usage,
        extra_meta: extra,
        ..AdapterResult::default()
    }
}

fn simple_err(code: i32, msg: &str) -> AdapterResult {
    AdapterResult {
        ok: false,
        exit_code: code,
        error: Some(msg.to_string()),
        ..AdapterResult::default()
    }
}

fn httpish_err(
    code: i32,
    elapsed: f64,
    error: &str,
    raw: &str,
    api_url: &str,
    model: &str,
    status: Option<i32>,
) -> AdapterResult {
    let mut extra = Map::new();
    extra.insert("api_url".into(), Value::String(api_url.to_string()));
    extra.insert("wire_model".into(), Value::String(model.to_string()));
    if let Some(status) = status {
        extra.insert("http_status".into(), num_i(status as i64));
    }
    AdapterResult {
        ok: false,
        exit_code: code,
        elapsed_sec: elapsed,
        raw_output: raw.to_string(),
        extra_meta: extra,
        error: Some(error.to_string()),
        ..AdapterResult::default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn curl_command_is_unbuffered_post() {
        let mut data = std::ffi::OsString::from("@");
        data.push("/tmp/payload.json");
        let cmd = curl_command(
            "https://example.test/v1/chat/completions",
            &data,
            "sekret",
            12,
        );
        assert_eq!(cmd.get_program(), std::ffi::OsStr::new("/usr/bin/curl"));
        let args: Vec<String> = cmd
            .get_args()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        for flag in [
            "-sS",
            "-N",
            "--no-buffer",
            "--http1.1",
            "-X",
            "POST",
            "-D",
            "-",
            "--data-binary",
        ] {
            assert!(args.iter().any(|a| a == flag), "missing {flag} in {args:?}");
        }
        let end = args.iter().rposition(|a| a == "--").expect("missing --");
        assert_eq!(
            args.get(end + 1).map(String::as_str),
            Some("https://example.test/v1/chat/completions")
        );
        assert!(args
            .windows(2)
            .any(|w| w[0] == "--connect-timeout" && w[1] == "12"));
        assert!(args
            .windows(2)
            .any(|w| w[0] == "--speed-time" && w[1] == "12"));
        assert!(args.iter().any(|a| a == "Authorization: Bearer sekret"));
        assert!(args
            .iter()
            .any(|a| a == "https://example.test/v1/chat/completions"));
    }

    #[test]
    fn curl_dash_url_stays_positional() {
        let mut data = std::ffi::OsString::from("@");
        data.push("/tmp/payload.json");
        let cmd = curl_command("-o", &data, "", 0);
        let args: Vec<String> = cmd
            .get_args()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        let end = args.iter().position(|a| a == "--").expect("missing --");
        assert_eq!(args.get(end + 1).map(String::as_str), Some("-o"));
        assert_eq!(end + 2, args.len());
    }
}
