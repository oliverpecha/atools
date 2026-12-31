// SPDX-License-Identifier: Apache-2.0
//! Typed JSON-RPC 2.0 / ACP v1-v2 NDJSON frames, Goose dedup, and truncated-tail recovery.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fmt;
use std::io::{self, BufRead};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum RpcId {
    Num(u64),
    Str(String),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InboundFrame {
    pub jsonrpc: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<RpcId>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub method: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<Value>,
    #[serde(default, rename = "_meta", skip_serializing_if = "Option::is_none")]
    pub meta: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OutboundFrame {
    pub jsonrpc: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<RpcId>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub method: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub params: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionNewParams {
    pub cwd: String,
    #[serde(rename = "mcpServers", default)]
    pub mcp_servers: Vec<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PromptParams {
    #[serde(rename = "sessionId")]
    pub session_id: String,
    pub prompt: Vec<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PermissionRequest {
    #[serde(rename = "sessionId")]
    pub session_id: String,
    #[serde(default)]
    pub options: Vec<Value>,
    #[serde(rename = "toolCall")]
    pub tool_call: Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ElicitationRequest {
    pub message: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    #[serde(default, rename = "sessionId", skip_serializing_if = "Option::is_none")]
    pub session_id: Option<String>,
    #[serde(
        default,
        rename = "requestedSchema",
        skip_serializing_if = "Option::is_none"
    )]
    pub requested_schema: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionUpdate {
    #[serde(rename = "sessionId")]
    pub session_id: String,
    pub update: Value,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ExecMode {
    Oneshot,
    Batch,
    Interactive,
}

impl ExecMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Oneshot => "oneshot",
            Self::Batch => "batch",
            Self::Interactive => "interactive",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TruncatedTail {
    pub kind: String,
    pub raw: String,
}

impl TruncatedTail {
    pub fn warning(raw: impl Into<String>) -> Self {
        Self {
            kind: "TruncatedTail".into(),
            raw: raw.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct NdjsonReplay {
    pub frames: Vec<InboundFrame>,
    pub truncated_tail: Option<TruncatedTail>,
    pub skipped_duplicates: u32,
}

#[derive(Debug)]
pub enum ProtocolError {
    Io(io::Error),
    Json(serde_json::Error),
    Invalid(String),
}

impl fmt::Display for ProtocolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(e) => write!(f, "io: {e}"),
            Self::Json(e) => write!(f, "json: {e}"),
            Self::Invalid(m) => write!(f, "invalid frame: {m}"),
        }
    }
}

impl std::error::Error for ProtocolError {}

impl From<io::Error> for ProtocolError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

impl From<serde_json::Error> for ProtocolError {
    fn from(value: serde_json::Error) -> Self {
        Self::Json(value)
    }
}

impl OutboundFrame {
    pub fn request(id: u64, method: &str, params: Value) -> Self {
        Self {
            jsonrpc: "2.0".into(),
            id: Some(RpcId::Num(id)),
            method: Some(method.into()),
            params: Some(params),
            result: None,
            error: None,
        }
    }

    pub fn session_new(id: u64, params: &SessionNewParams) -> Result<Self, ProtocolError> {
        Ok(Self::request(
            id,
            "session/new",
            serde_json::to_value(params)?,
        ))
    }

    pub fn prompt(id: u64, params: &PromptParams) -> Result<Self, ProtocolError> {
        Ok(Self::request(
            id,
            "session/prompt",
            serde_json::to_value(params)?,
        ))
    }
}

impl InboundFrame {
    pub fn is_notification(&self) -> bool {
        self.method.is_some() && self.id.is_none()
    }

    pub fn session_update(&self) -> Option<SessionUpdate> {
        if self.method.as_deref() != Some("session/update") {
            return None;
        }
        serde_json::from_value(self.params.clone()?).ok()
    }

    pub fn permission_request(&self) -> Option<PermissionRequest> {
        if self.method.as_deref() != Some("session/request_permission") {
            return None;
        }
        serde_json::from_value(self.params.clone()?).ok()
    }

    pub fn elicitation_request(&self) -> Option<ElicitationRequest> {
        if self.method.as_deref() != Some("elicitation/create") {
            return None;
        }
        serde_json::from_value(self.params.clone()?).ok()
    }

    pub fn stop_reason(&self) -> Option<&str> {
        self.result
            .as_ref()?
            .get("stopReason")
            .or_else(|| self.result.as_ref()?.get("stop_reason"))?
            .as_str()
    }

    pub fn is_goose_duplicate_notification(&self) -> bool {
        if !self.is_notification() {
            return false;
        }
        if goose_dup_meta(self.meta.as_ref()) {
            return true;
        }
        let Some(params) = self.params.as_ref() else {
            return false;
        };
        goose_dup_value(params) || params.get("update").is_some_and(goose_dup_value)
    }
}

fn goose_dup_meta(meta: Option<&Value>) -> bool {
    let Some(meta) = meta else {
        return false;
    };
    goose_flag(meta, "liveTranscript") || goose_flag(meta, "fallbackContent")
}

fn goose_dup_value(v: &Value) -> bool {
    goose_dup_meta(v.get("_meta"))
}

fn goose_flag(meta: &Value, key: &str) -> bool {
    meta.get("goose")
        .and_then(|g| g.get(key))
        .and_then(Value::as_bool)
        == Some(true)
}

pub fn encode_ndjson_line(frame: &OutboundFrame) -> Result<String, ProtocolError> {
    let mut line = serde_json::to_string(frame)?;
    line.push('\n');
    Ok(line)
}

pub fn parse_inbound_line(line: &str) -> Result<Option<InboundFrame>, ProtocolError> {
    let frame: InboundFrame = serde_json::from_str(line)?;
    if frame.jsonrpc != "2.0" {
        return Err(ProtocolError::Invalid("jsonrpc must be 2.0".into()));
    }
    if frame.is_goose_duplicate_notification() {
        return Ok(None);
    }
    Ok(Some(frame))
}

pub fn parse_inbound_ndjson<R: BufRead>(mut reader: R) -> Result<NdjsonReplay, ProtocolError> {
    let mut frames = Vec::new();
    let mut skipped_duplicates = 0u32;
    let mut truncated_tail = None;
    let mut buf = Vec::new();
    loop {
        buf.clear();
        let n = reader.read_until(b'\n', &mut buf)?;
        if n == 0 {
            break;
        }
        let ended_with_nl = buf.last() == Some(&b'\n');
        if ended_with_nl {
            buf.pop();
            if buf.last() == Some(&b'\r') {
                buf.pop();
            }
        }
        if buf.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let line = match std::str::from_utf8(&buf) {
            Ok(s) => s.to_string(),
            Err(_) => {
                if !ended_with_nl {
                    truncated_tail = Some(TruncatedTail::warning(String::from_utf8_lossy(&buf)));
                    break;
                }
                return Err(ProtocolError::Invalid("ndjson line is not utf-8".into()));
            }
        };
        match parse_inbound_line(&line) {
            Ok(None) => skipped_duplicates = skipped_duplicates.saturating_add(1),
            Ok(Some(frame)) => frames.push(frame),
            Err(err) => {
                if !ended_with_nl {
                    truncated_tail = Some(TruncatedTail::warning(line));
                    break;
                }
                return Err(err);
            }
        }
        if !ended_with_nl {
            break;
        }
    }
    Ok(NdjsonReplay {
        frames,
        truncated_tail,
        skipped_duplicates,
    })
}
