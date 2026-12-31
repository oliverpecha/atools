//! Cursor SSE stream over `runs/<rid>/events.jsonl`.

use std::fs::File;
use std::io::{BufRead, BufReader, Seek, SeekFrom, Write};
use std::net::TcpStream;
use std::path::Path;
use std::sync::atomic::Ordering;
use std::thread;
use std::time::Duration;

use serde_json::Value;

use super::static_csp::csp_value;
use super::{json_error, safe_id, state_dir, write_response, Inner, Request};

pub(crate) fn handle_stream(inner: &Inner, stream: &mut TcpStream, req: &Request, rid: &str) {
    if !safe_id(rid) {
        let _ = write_response(stream, &json_error(400, "invalid run id"));
        return;
    }
    let after_seq = match req.query.get("after_seq") {
        None => 0u64,
        Some(raw) => match raw.parse::<u64>() {
            Ok(n) => n,
            Err(_) => {
                let _ = write_response(stream, &json_error(400, "invalid after_seq"));
                return;
            }
        },
    };
    let run_dir = state_dir().join("runs").join(rid);
    let path = run_dir.join("events.jsonl");
    if !run_dir.is_dir() {
        let _ = write_response(stream, &json_error(404, "run not found"));
        return;
    }
    let headers = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nContent-Security-Policy: {}\r\nConnection: close\r\n\r\n",
        csp_value()
    );
    if stream.write_all(headers.as_bytes()).is_err() {
        return;
    }
    let _ = stream.flush();
    let mut offset = 0u64;
    let mut line_no = 0u64;
    loop {
        if inner.stop.load(Ordering::SeqCst) {
            break;
        }
        if !path.is_file() {
            thread::sleep(Duration::from_millis(80));
            continue;
        }
        match read_new_lines(&path, &mut offset, &mut line_no, after_seq, stream) {
            Ok(true) => break,
            Ok(false) => thread::sleep(Duration::from_millis(80)),
            Err(_) => break,
        }
    }
}

fn read_new_lines(
    path: &Path,
    offset: &mut u64,
    line_no: &mut u64,
    after_seq: u64,
    stream: &mut TcpStream,
) -> std::io::Result<bool> {
    let mut file = File::open(path)?;
    file.seek(SeekFrom::Start(*offset))?;
    let mut reader = BufReader::new(file);
    let mut buf = String::new();
    loop {
        buf.clear();
        let n = reader.read_line(&mut buf)?;
        if n == 0 {
            break;
        }
        if !buf.ends_with('\n') {
            break;
        }
        *offset += n as u64;
        let line = buf.trim_end_matches(['\r', '\n']);
        if line.is_empty() {
            continue;
        }
        *line_no += 1;
        let seq = event_seq(line, *line_no);
        if seq > after_seq {
            let frame = format!("id: {seq}\ndata: {line}\n\n");
            stream.write_all(frame.as_bytes())?;
            stream.flush()?;
        }
        if is_exit_event(line) {
            return Ok(true);
        }
    }
    Ok(false)
}

fn event_seq(line: &str, fallback: u64) -> u64 {
    serde_json::from_str::<Value>(line)
        .ok()
        .and_then(|v| {
            v.get("seq").and_then(Value::as_u64).or_else(|| {
                v.get("seq")
                    .and_then(Value::as_i64)
                    .and_then(|n| u64::try_from(n).ok())
            })
        })
        .unwrap_or(fallback)
}

fn is_exit_event(line: &str) -> bool {
    if let Ok(v) = serde_json::from_str::<Value>(line) {
        for key in ["kind", "event", "type"] {
            if v.get(key).and_then(Value::as_str) == Some("exit.code") {
                return true;
            }
        }
        if v.get("exit.code").is_some() {
            return true;
        }
    }
    line.contains("\"exit.code\"")
}
