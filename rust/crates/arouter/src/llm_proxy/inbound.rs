//! Bounded HTTP/1.1 request reader for the LLM proxy front door.

use std::io::Read;

pub const MAX_BODY_BYTES: usize = 32 * 1024 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub enum InboundError {
    Closed,
    TooLarge,
    BadRequest,
}

#[derive(Debug)]
pub struct InboundRequest {
    pub method: String,
    pub path: String,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

pub fn read_inbound(stream: &mut dyn Read) -> Result<InboundRequest, InboundError> {
    let (head, rest) = read_head(stream)?;
    let mut lines = head.split("\r\n");
    let req_line = lines.next().ok_or(InboundError::BadRequest)?;
    let mut parts = req_line.split_whitespace();
    let method = parts.next().ok_or(InboundError::BadRequest)?.to_string();
    let path = parts.next().ok_or(InboundError::BadRequest)?.to_string();
    if method.is_empty() || path.is_empty() {
        return Err(InboundError::BadRequest);
    }
    let mut headers = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    let body = read_body(stream, &headers, rest)?;
    Ok(InboundRequest { method, path, headers, body })
}

fn read_head(stream: &mut dyn Read) -> Result<(String, Vec<u8>), InboundError> {
    let mut buf = Vec::new();
    let mut tmp = [0u8; 2048];
    loop {
        let n = stream.read(&mut tmp).map_err(|_| InboundError::Closed)?;
        if n == 0 {
            return Err(InboundError::Closed);
        }
        buf.extend_from_slice(&tmp[..n]);
        if let Some(split) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            let head = String::from_utf8_lossy(&buf[..split]).into_owned();
            let rest = buf[split + 4..].to_vec();
            return Ok((head, rest));
        }
        if buf.len() > 1024 * 1024 {
            return Err(InboundError::BadRequest);
        }
    }
}

fn header_value<'a>(headers: &'a [(String, String)], name: &str) -> Option<&'a str> {
    headers.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v.as_str())
}

fn is_chunked(headers: &[(String, String)]) -> bool {
    header_value(headers, "transfer-encoding").is_some_and(|v| {
        v.split(',').any(|part| part.trim().eq_ignore_ascii_case("chunked"))
    })
}

fn content_length(headers: &[(String, String)]) -> Result<Option<usize>, InboundError> {
    let Some(raw) = header_value(headers, "content-length") else {
        return Ok(None);
    };
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Ok(None);
    }
    let n: u64 = trimmed.parse().map_err(|_| InboundError::BadRequest)?;
    if n > MAX_BODY_BYTES as u64 {
        return Err(InboundError::TooLarge);
    }
    Ok(Some(n as usize))
}

fn read_body(stream: &mut dyn Read, headers: &[(String, String)], rest: Vec<u8>) -> Result<Vec<u8>, InboundError> {
    if is_chunked(headers) {
        return read_chunked(stream, rest);
    }
    let Some(need) = content_length(headers)? else {
        return Ok(Vec::new());
    };
    if rest.len() >= need {
        return Ok(rest[..need].to_vec());
    }
    read_exact(stream, rest, need)
}

fn read_exact(stream: &mut dyn Read, mut body: Vec<u8>, need: usize) -> Result<Vec<u8>, InboundError> {
    let mut tmp = [0u8; 8192];
    while body.len() < need {
        let n = stream.read(&mut tmp).map_err(|_| InboundError::Closed)?;
        if n == 0 {
            return Err(InboundError::Closed);
        }
        let room = need - body.len();
        body.extend_from_slice(&tmp[..n.min(room)]);
    }
    Ok(body)
}

fn read_chunked(stream: &mut dyn Read, mut buf: Vec<u8>) -> Result<Vec<u8>, InboundError> {
    let mut body = Vec::new();
    loop {
        let line = read_line(stream, &mut buf)?;
        let line_text = String::from_utf8_lossy(&line);
        let hex = line_text.split(';').next().unwrap_or("").trim();
        if hex.is_empty() {
            return Err(InboundError::BadRequest);
        }
        let size = usize::from_str_radix(hex, 16).map_err(|_| InboundError::BadRequest)?;
        if size == 0 {
            return Ok(body);
        }
        if body.len().saturating_add(size) > MAX_BODY_BYTES {
            return Err(InboundError::TooLarge);
        }
        let data = take_n(stream, &mut buf, size)?;
        body.extend_from_slice(&data);
        let crlf = take_n(stream, &mut buf, 2)?;
        if crlf.as_slice() != b"\r\n" {
            return Err(InboundError::BadRequest);
        }
    }
}

fn read_line(stream: &mut dyn Read, buf: &mut Vec<u8>) -> Result<Vec<u8>, InboundError> {
    loop {
        if let Some(i) = buf.iter().position(|b| *b == b'\n') {
            let mut line: Vec<u8> = buf.drain(..=i).collect();
            if line.last() == Some(&b'\n') {
                line.pop();
            }
            if line.last() == Some(&b'\r') {
                line.pop();
            }
            return Ok(line);
        }
        if buf.len() > 65_536 {
            return Err(InboundError::BadRequest);
        }
        let mut tmp = [0u8; 1024];
        let n = stream.read(&mut tmp).map_err(|_| InboundError::Closed)?;
        if n == 0 {
            return Err(InboundError::Closed);
        }
        buf.extend_from_slice(&tmp[..n]);
    }
}

fn take_n(stream: &mut dyn Read, buf: &mut Vec<u8>, n: usize) -> Result<Vec<u8>, InboundError> {
    while buf.len() < n {
        if buf.len() > MAX_BODY_BYTES {
            return Err(InboundError::TooLarge);
        }
        let mut tmp = [0u8; 8192];
        let got = stream.read(&mut tmp).map_err(|_| InboundError::Closed)?;
        if got == 0 {
            return Err(InboundError::Closed);
        }
        buf.extend_from_slice(&tmp[..got]);
    }
    Ok(buf.drain(..n).collect())
}
