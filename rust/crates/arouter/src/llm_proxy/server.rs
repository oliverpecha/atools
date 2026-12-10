//! Blocking HTTP/1.1 front door for the LLM proxy.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::time::Duration;

use super::{configure_runtime, health_body, maybe_inject_thinking, resolve_route, ProxyRuntime};
use crate::io_util::writeln_stdout;

#[derive(Debug)]
struct Req {
    method: String,
    path: String,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

fn read_req(stream: &mut TcpStream) -> Option<Req> {
    let mut buf = Vec::new();
    let mut tmp = [0u8; 2048];
    loop {
        let n = stream.read(&mut tmp).ok()?;
        if n == 0 {
            return None;
        }
        buf.extend_from_slice(&tmp[..n]);
        if buf.windows(4).any(|w| w == b"\r\n\r\n") {
            break;
        }
        if buf.len() > 1024 * 1024 {
            return None;
        }
    }
    let split = buf.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = String::from_utf8_lossy(&buf[..split]).to_string();
    let mut lines = head.split("\r\n");
    let req_line = lines.next()?;
    let mut parts = req_line.split_whitespace();
    let method = parts.next()?.to_string();
    let path = parts.next()?.to_string();
    let mut headers = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    let cl = headers.iter().find(|(k, _)| k.eq_ignore_ascii_case("content-length")).and_then(|(_, v)| v.parse::<usize>().ok()).unwrap_or(0);
    let mut body = buf[split + 4..].to_vec();
    while body.len() < cl {
        let n = stream.read(&mut tmp).ok()?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&tmp[..n]);
    }
    body.truncate(cl);
    Some(Req { method, path, headers, body })
}

fn header<'a>(headers: &'a [(String, String)], name: &str) -> Option<&'a str> {
    headers.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v.as_str())
}

fn write_json(stream: &mut TcpStream, status: u16, reason: &str, body: &[u8]) -> std::io::Result<()> {
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    stream.write_all(head.as_bytes())?;
    stream.write_all(body)?;
    Ok(())
}

fn handle(mut stream: TcpStream, rt: &ProxyRuntime) {
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    let Some(req) = read_req(&mut stream) else {
        return;
    };
    if req.method == "GET" && req.path.split('?').next() == Some("/health") {
        let body = health_body();
        let _ = write_json(&mut stream, 200, "OK", &body);
        return;
    }
    let path_only = req.path.split('?').next().unwrap_or(&req.path);
    let (up, mut upstream_path, path_effort) = resolve_route(path_only, &rt.upstreams);
    let Some(up) = up else {
        let body = format!("{{\"error\": \"unknown proxy route: {}\"}}\n", req.path);
        let _ = write_json(&mut stream, 404, "Not Found", body.as_bytes());
        return;
    };
    let hdr_effort = header(&req.headers, "X-Atools-Reasoning-Effort").unwrap_or("").trim().to_ascii_lowercase();
    let requested = if hdr_effort.is_empty() { path_effort } else { hdr_effort };
    if up.thinking_style == "google_native_flex" && upstream_path.contains("/models/") && upstream_path.contains("-flex:") {
        upstream_path = upstream_path.replacen("-flex:", ":", 1);
    }
    let (body, model, injected) = maybe_inject_thinking(&req.body, &upstream_path, &up.thinking_style, &requested);
    if let Some(query) = req.path.split_once('?').map(|(_, q)| q).filter(|q| !q.is_empty()) {
        upstream_path.push('?');
        upstream_path.push_str(query);
    }
    let host = super::forward::origin_authority(&up.base_url);
    let mut req_headers = super::filtered_req_headers(&req.headers, &host);
    if !body.is_empty() {
        req_headers.push(("Content-Length".into(), body.len().to_string()));
    }
    let url = super::forward::upstream_request_url(&up.base_url, &upstream_path);
    super::forward::exchange(
        &mut stream,
        &super::forward::ExchangeReq {
            method: &req.method,
            client_path: &req.path,
            upstream_url: &url,
            upstream_path: &upstream_path,
            provider: &up.name,
            model: &model,
            injected_effort: &injected,
            headers: &req_headers,
            body: &body,
            timeout: rt.upstream_timeout,
            idle_timeout: rt.stream_idle_timeout,
            backoff: &rt.backoff,
            max_concurrency: up.max_concurrency,
        },
    );
}

pub fn serve_with_runtime(rt: ProxyRuntime) -> i32 {
    configure_runtime(|slot| *slot = rt.clone());
    match serve_loop(&rt) {
        Ok(()) => 0,
        Err(err) => {
            let _ = crate::io_util::writeln_stderr(&format!("llm proxy bind failed: {err}"));
            1
        }
    }
}

fn serve_loop(rt: &ProxyRuntime) -> std::io::Result<()> {
    if let Some(parent) = rt.log_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let listener = TcpListener::bind((rt.bind_host.as_str(), rt.bind_port))?;
    let routes: Vec<String> = rt.upstreams.iter().map(|(k, v)| format!("/{k}-> {}", v.base_url)).collect();
    let _ = writeln_stdout(&format!(
        "atools-llm-proxy listening on http://{}:{} (idle_timeout={}s) [{}]",
        rt.bind_host,
        rt.bind_port,
        rt.stream_idle_timeout,
        routes.join(", ")
    ));
    for conn in listener.incoming() {
        match conn {
            Ok(stream) => {
                let snap = rt.clone();
                let _ = std::thread::Builder::new().name("llm-proxy".into()).spawn(move || handle(stream, &snap));
            }
            Err(_) => continue,
        }
    }
    Ok(())
}

pub fn main() -> i32 {
    let rt = super::with_runtime(|r| r.clone());
    serve_with_runtime(rt)
}
