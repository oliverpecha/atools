//! Telegram HTTP failures, matching `urllib.error.HTTPError` / `URLError`.

use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ApiErrorKind {
    Http,
    Url,
    Other,
}

#[derive(Debug, Clone)]
pub struct ApiError {
    pub kind: ApiErrorKind,
    pub message: String,
    pub status: Option<u16>,
    pub body: Vec<u8>,
}

impl ApiError {
    pub fn url(message: impl Into<String>) -> Self {
        Self {
            kind: ApiErrorKind::Url,
            message: message.into(),
            status: None,
            body: Vec::new(),
        }
    }

    pub fn http(status: u16, body: Vec<u8>) -> Self {
        Self {
            kind: ApiErrorKind::Http,
            message: format!("HTTP Error {status}"),
            status: Some(status),
            body,
        }
    }

    pub fn is_http(&self) -> bool {
        self.kind == ApiErrorKind::Http
    }

    pub fn body_text(&self) -> String {
        String::from_utf8_lossy(&self.body).into_owned()
    }

    pub fn combined(&self) -> String {
        let body = self.body_text();
        if body.is_empty() {
            self.message.clone()
        } else {
            format!("{} {body}", self.message)
        }
    }
}

impl fmt::Display for ApiError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for ApiError {}
