//! Cookie and Bearer authentication for the mobile HTTP transport.

use std::collections::HashMap;
use std::fs::File;
use std::io::Read;

use serde_json::Value;

use super::{header, json_error, json_ok, Request, Response};

const COOKIE_NAME: &str = "atools_mob";

pub(crate) fn mobile_token() -> String {
    std::env::var("ATOOLS_MOBILE_TOKEN").unwrap_or_default()
}

pub(crate) fn ct_eq(left: &[u8], right: &[u8]) -> bool {
    let lh = sha256_raw(left);
    let rh = sha256_raw(right);
    let mut diff = 0u8;
    for i in 0..32 {
        diff |= lh[i] ^ rh[i];
    }
    diff == 0
}

fn sha256_raw(data: &[u8]) -> [u8; 32] {
    let hex = crate::sha256::sha256_hex(data);
    let mut out = [0u8; 32];
    for i in 0..32 {
        out[i] = u8::from_str_radix(&hex[i * 2..i * 2 + 2], 16).unwrap_or(0);
    }
    out
}

fn hmac_sha256(key: &[u8], msg: &[u8]) -> [u8; 32] {
    let mut k = [0u8; 64];
    if key.len() > 64 {
        k[..32].copy_from_slice(&sha256_raw(key));
    } else {
        k[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5cu8; 64];
    for i in 0..64 {
        ipad[i] ^= k[i];
        opad[i] ^= k[i];
    }
    let mut inner = Vec::with_capacity(64 + msg.len());
    inner.extend_from_slice(&ipad);
    inner.extend_from_slice(msg);
    let inner_hash = sha256_raw(&inner);
    let mut outer = Vec::with_capacity(96);
    outer.extend_from_slice(&opad);
    outer.extend_from_slice(&inner_hash);
    sha256_raw(&outer)
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0xf) as usize] as char);
    }
    out
}

fn random_bytes(n: usize) -> std::io::Result<Vec<u8>> {
    let mut buf = vec![0u8; n];
    File::open("/dev/urandom")?.read_exact(&mut buf)?;
    Ok(buf)
}

pub(crate) fn mint_session(secret: &str) -> std::io::Result<String> {
    let nonce = random_bytes(16)?;
    let nonce_hex = hex_encode(&nonce);
    let mac = hmac_sha256(secret.as_bytes(), nonce_hex.as_bytes());
    Ok(format!("{nonce_hex}.{}", hex_encode(&mac)))
}

pub(crate) fn session_valid(secret: &str, token: &str) -> bool {
    if secret.is_empty() {
        return false;
    }
    let Some((nonce, mac_hex)) = token.split_once('.') else {
        return false;
    };
    if nonce.len() != 32 || mac_hex.len() != 64 {
        return false;
    }
    if !nonce.bytes().all(|b| b.is_ascii_hexdigit()) || !mac_hex.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return false;
    }
    let expect = hmac_sha256(secret.as_bytes(), nonce.as_bytes());
    ct_eq(hex_encode(&expect).as_bytes(), mac_hex.as_bytes())
}

fn cookie_value(headers: &HashMap<String, String>) -> Option<String> {
    let raw = header(headers, "cookie")?;
    for part in raw.split(';') {
        let part = part.trim();
        if let Some(val) = part
            .strip_prefix(COOKIE_NAME)
            .and_then(|rest| rest.strip_prefix('='))
        {
            return Some(val.trim().to_string());
        }
    }
    None
}

fn bearer_value(headers: &HashMap<String, String>) -> Option<String> {
    let raw = header(headers, "authorization")?;
    let rest = raw
        .strip_prefix("Bearer ")
        .or_else(|| raw.strip_prefix("bearer "))?;
    Some(rest.trim().to_string())
}

pub(crate) fn request_authorized(req: &Request) -> bool {
    let secret = mobile_token();
    if secret.is_empty() {
        return false;
    }
    if let Some(cookie) = cookie_value(&req.headers) {
        if session_valid(&secret, &cookie) {
            return true;
        }
    }
    if let Some(bearer) = bearer_value(&req.headers) {
        if ct_eq(bearer.as_bytes(), secret.as_bytes()) || session_valid(&secret, &bearer) {
            return true;
        }
    }
    false
}

pub(crate) fn require_auth(req: &Request) -> Option<Response> {
    if request_authorized(req) {
        None
    } else {
        Some(json_error(401, "unauthorized"))
    }
}

fn presented_token(req: &Request) -> Option<String> {
    if let Some(bearer) = bearer_value(&req.headers) {
        return Some(bearer);
    }
    if req.body.is_empty() {
        return None;
    }
    if let Ok(Value::Object(map)) = serde_json::from_slice::<Value>(&req.body) {
        if let Some(tok) = map.get("token").and_then(Value::as_str) {
            return Some(tok.to_string());
        }
    }
    let raw = String::from_utf8_lossy(&req.body).trim().to_string();
    if raw.is_empty() {
        None
    } else {
        Some(raw)
    }
}

pub(crate) fn handle_cookie_exchange(req: &Request) -> Response {
    let secret = mobile_token();
    let Some(presented) = presented_token(req) else {
        return json_error(401, "unauthorized");
    };
    if secret.is_empty() || !ct_eq(presented.as_bytes(), secret.as_bytes()) {
        return json_error(401, "unauthorized");
    }
    let Ok(session) = mint_session(&secret) else {
        return json_error(500, "session mint failed");
    };
    let mut resp = json_ok(&serde_json::json!({"ok": true}));
    resp.headers.push((
        "Set-Cookie".into(),
        format!("{COOKIE_NAME}={session}; HttpOnly; SameSite=Strict; Path=/"),
    ));
    resp
}
