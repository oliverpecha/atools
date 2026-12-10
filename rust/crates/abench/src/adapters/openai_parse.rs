//! SSE delta parsing and HTTP status classification for the curl transport.

use serde_json::{Map, Value};

use crate::util::{py_str, py_truthy};

pub(super) const MAX_ERR_BODY: usize = 600;

pub(super) struct SseFailure {
    pub exit_code: i32,
    pub error: String,
    pub raw: String,
    pub http_status: Option<i32>,
}

#[derive(Default)]
pub(super) struct SseState {
    pub content: Vec<String>,
    pub reasoning: Vec<String>,
    pub r_chars: usize,
    pub c_chars: usize,
    pub finish: Option<String>,
    pub usage: Map<String, Value>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum SseCtrl {
    Skip,
    Data,
    Done,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Head,
    Gap,
    Body,
}

pub(super) struct DumpState {
    phase: Phase,
    pub status: i32,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum DumpKind {
    Meta,
    Body,
}

impl DumpState {
    pub(super) fn new() -> Self {
        Self {
            phase: Phase::Head,
            status: 0,
        }
    }

    pub(super) fn push(&mut self, line: &str) -> DumpKind {
        match self.phase {
            Phase::Body => DumpKind::Body,
            Phase::Head => {
                if line.is_empty() {
                    self.phase = Phase::Gap;
                } else if let Some(code) = http_status_code(line) {
                    self.status = code;
                }
                DumpKind::Meta
            }
            Phase::Gap => {
                if let Some(code) = http_status_code(line) {
                    self.status = code;
                    self.phase = Phase::Head;
                    DumpKind::Meta
                } else {
                    self.phase = Phase::Body;
                    DumpKind::Body
                }
            }
        }
    }
}

fn http_status_code(line: &str) -> Option<i32> {
    let mut parts = line.split_whitespace();
    let version = parts.next()?;
    if !version.starts_with("HTTP/") {
        return None;
    }
    parts.next()?.parse().ok()
}

pub(super) fn is_success(status: i32) -> bool {
    (200..300).contains(&status)
}

pub(super) fn http_error(status: i32, body: &str) -> SseFailure {
    let raw: String = body.chars().take(MAX_ERR_BODY).collect();
    SseFailure {
        exit_code: if status == 404 { 404 } else { 1 },
        error: format!("HTTP {status}: {raw}"),
        raw,
        http_status: Some(status),
    }
}

pub(super) fn transport_error(stderr: &str, exit_code: i32) -> SseFailure {
    let trimmed = stderr.trim();
    let msg = if trimmed.is_empty() {
        format!("curl exited {exit_code}")
    } else {
        trimmed.to_string()
    };
    SseFailure {
        exit_code: 1,
        error: format!("CurlError: {msg}"),
        raw: msg,
        http_status: None,
    }
}

pub(super) fn push_clip(buf: &mut String, line: &str, max: usize) {
    if buf.chars().count() >= max {
        return;
    }
    let mut addition = String::new();
    if !buf.is_empty() {
        addition.push('\n');
    }
    addition.push_str(line);
    let room = max - buf.chars().count();
    buf.extend(addition.chars().take(room));
}

pub(super) fn absorb_sse_line(line: &str, state: &mut SseState) -> SseCtrl {
    let line = line.trim();
    if line.is_empty() || !line.starts_with("data:") {
        return SseCtrl::Skip;
    }
    let data = line[5..].trim();
    if data == "[DONE]" {
        return SseCtrl::Done;
    }
    if let Ok(obj) = serde_json::from_str::<Value>(data) {
        absorb(&obj, state);
        return SseCtrl::Data;
    }
    SseCtrl::Skip
}

fn absorb(obj: &Value, state: &mut SseState) {
    if let Some(Value::Object(usage)) = obj.get("usage") {
        state.usage = usage.clone();
    }
    let Some(choices) = obj.get("choices").and_then(|v| v.as_array()) else {
        return;
    };
    let Some(c0) = choices.first() else {
        return;
    };
    if let Some(fr) = c0.get("finish_reason").filter(|v| py_truthy(v)) {
        state.finish = Some(py_str(fr));
    }
    let Some(delta) = c0.get("delta") else {
        return;
    };
    let rc = delta
        .get("reasoning_content")
        .filter(|v| py_truthy(v))
        .or_else(|| delta.get("reasoning").filter(|v| py_truthy(v)));
    if let Some(rc) = rc {
        let text = py_str(rc);
        state.r_chars += text.chars().count();
        state.reasoning.push(text);
    }
    if let Some(ct) = delta.get("content").filter(|v| py_truthy(v)) {
        let text = py_str(ct);
        state.c_chars += text.chars().count();
        state.content.push(text);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sse_chunks_join_deltas_and_stop_at_done() {
        let mut state = SseState::default();
        let lines = [
            "data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"ab\",\"content\":\"X\"},\"finish_reason\":null}]}",
            "data: not-json",
            "",
            "event: ping",
            "data: {\"choices\":[{\"delta\":{\"reasoning\":\"c\",\"content\":\"Y\"},\"finish_reason\":\"stop\"}],\"usage\":{\"total_tokens\":9}}",
            "data: [DONE]",
            "data: {\"choices\":[{\"delta\":{\"content\":\"Z\"}}]}",
        ];
        for line in lines {
            if absorb_sse_line(line, &mut state) == SseCtrl::Done {
                break;
            }
        }
        assert_eq!(state.content.join(""), "XY");
        assert_eq!(state.reasoning.join(""), "abc");
        assert_eq!(state.c_chars, 2);
        assert_eq!(state.r_chars, 3);
        assert_eq!(state.finish.as_deref(), Some("stop"));
        assert_eq!(
            state.usage.get("total_tokens").and_then(|v| v.as_i64()),
            Some(9)
        );
    }

    #[test]
    fn http_status_404_429_and_truncation() {
        let missing = http_error(404, &"n".repeat(601));
        assert_eq!(missing.exit_code, 404);
        assert_eq!(missing.http_status, Some(404));
        assert_eq!(missing.raw.chars().count(), 600);
        assert!(missing.error.starts_with("HTTP 404: "));
        assert_eq!(
            missing.error.chars().count(),
            "HTTP 404: ".chars().count() + 600
        );

        let mut dump = DumpState::new();
        let mut body = String::new();
        for line in [
            "HTTP/1.1 429 Too Many Requests",
            "Content-Type: text/plain",
            "",
            "slow-down",
        ] {
            if dump.push(line) == DumpKind::Body {
                push_clip(&mut body, line, MAX_ERR_BODY);
            }
        }
        let limited = http_error(dump.status, &body);
        assert_eq!(dump.status, 429);
        assert_eq!(limited.exit_code, 1);
        assert_eq!(limited.http_status, Some(429));
        assert_eq!(limited.raw, "slow-down");
        assert_eq!(limited.error, "HTTP 429: slow-down");
    }

    #[test]
    fn dump_headers_keep_final_status() {
        let mut dump = DumpState::new();
        let mut body = Vec::new();
        for line in [
            "HTTP/1.1 301 Moved",
            "Location: /next",
            "",
            "HTTP/1.1 200 OK",
            "Content-Type: text/event-stream",
            "",
            "data: hi",
        ] {
            if dump.push(line) == DumpKind::Body {
                body.push(line);
            }
        }
        assert_eq!(dump.status, 200);
        assert_eq!(body, vec!["data: hi"]);
    }

    #[test]
    fn transport_error_names_curl_timeout() {
        let err = transport_error("curl: (28) Operation timed out\n", 28);
        assert_eq!(err.exit_code, 1);
        assert!(err.http_status.is_none());
        assert!(err.error.contains("CurlError"));
        assert!(err.error.contains("timed out"));
        let bare = transport_error("  ", 7);
        assert_eq!(bare.error, "CurlError: curl exited 7");
    }
}
