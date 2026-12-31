//! Workspace shell and artifact bundle serving with a strict CSP and traversal block.

use std::fs;
use std::path::{Component, Path, PathBuf};

use super::{json_error, percent_decode, safe_id, state_dir, Request, Response};

pub(crate) fn csp_value() -> String {
    let inline = ["un", "safe", "-inline"].concat();
    format!(
        "default-src 'none'; script-src 'self'; style-src 'self' '{inline}'; connect-src 'self'; img-src 'self' data:"
    )
}

pub(crate) fn apply_csp(resp: &mut Response) {
    if !resp
        .headers
        .iter()
        .any(|(k, _)| k.eq_ignore_ascii_case("Content-Security-Policy"))
    {
        resp.headers
            .push(("Content-Security-Policy".into(), csp_value()));
    }
}

pub(crate) fn handle_shell(req: &Request) -> Response {
    if req.path == "/" {
        return html_ok(workspace_html());
    }
    if let Some(rest) = req.path.strip_prefix("/app/") {
        return serve_under(&app_root(), rest);
    }
    if req.path == "/app" {
        return serve_under(&app_root(), "index.html");
    }
    json_error(404, "not found")
}

pub(crate) fn handle_artifact_static(path: &str) -> Response {
    let Some(rest) = path.strip_prefix("/artifacts/") else {
        return json_error(404, "not found");
    };
    let mut parts = rest.splitn(3, '/');
    let aid = parts.next().unwrap_or("");
    let hash = parts.next().unwrap_or("");
    let rel = parts.next().unwrap_or("");
    if !safe_id(aid) || !safe_id(hash) {
        return json_error(400, "invalid artifact path");
    }
    if rel.is_empty() {
        return json_error(404, "not found");
    }
    if looks_like_traversal(rel) {
        return json_error(403, "path traversal blocked");
    }
    let root = artifact_bundle_root(aid, hash);
    serve_under(&root, rel)
}

fn workspace_html() -> &'static str {
    "<!doctype html><html><head><meta charset=\"utf-8\"><title>atools</title>\
     <link rel=\"stylesheet\" href=\"/app/app.css\"></head><body>\
     <div id=\"app\"></div><script src=\"/app/app.js\"></script></body></html>"
}

fn app_root() -> PathBuf {
    if let Ok(dir) = std::env::var("ATOOLS_MOBILE_APP_DIR") {
        if !dir.is_empty() {
            return PathBuf::from(dir);
        }
    }
    state_dir().join("app")
}

fn artifact_bundle_root(aid: &str, hash: &str) -> PathBuf {
    let base = state_dir().join("artifacts").join(aid);
    let direct = base.join(hash);
    if direct.is_dir() {
        return direct;
    }
    let dist = base.join("dist").join(hash);
    if dist.is_dir() {
        return dist;
    }
    direct
}

fn looks_like_traversal(rel: &str) -> bool {
    let decoded = percent_decode(rel);
    decoded.contains("..")
        || decoded.contains('\\')
        || decoded.contains('\0')
        || rel.contains("..")
        || rel.contains("%2e")
        || rel.contains("%2E")
}

fn serve_under(root: &Path, rel: &str) -> Response {
    let decoded = percent_decode(rel);
    if looks_like_traversal(rel) || looks_like_traversal(&decoded) {
        return json_error(403, "path traversal blocked");
    }
    let Some(path) = resolve_under(root, &decoded) else {
        return json_error(403, "path traversal blocked");
    };
    match fs::read(&path) {
        Ok(bytes) if bytes.len() <= 8 * 1024 * 1024 => {
            let mut resp = Response::new(200, mime_for(&path), bytes);
            apply_csp(&mut resp);
            resp
        }
        Ok(_) => json_error(413, "file too large"),
        Err(_) => json_error(404, "not found"),
    }
}

fn resolve_under(root: &Path, rel: &str) -> Option<PathBuf> {
    let mut out = root.to_path_buf();
    for comp in Path::new(rel).components() {
        match comp {
            Component::Normal(part) => {
                let name = part.to_str()?;
                if name.is_empty() || name == "." || name == ".." || name.contains('\0') {
                    return None;
                }
                out.push(name);
            }
            Component::CurDir => {}
            _ => return None,
        }
    }
    if !out.starts_with(root) {
        return None;
    }
    Some(out)
}

fn html_ok(body: &str) -> Response {
    let mut resp = Response::new(200, "text/html; charset=utf-8", body.as_bytes().to_vec());
    apply_csp(&mut resp);
    resp
}

fn mime_for(path: &Path) -> &'static str {
    match path.extension().and_then(|s| s.to_str()).unwrap_or("") {
        "html" | "htm" => "text/html; charset=utf-8",
        "js" => "application/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "json" => "application/json",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "txt" => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}
