//! Cached route-model catalog refresh.

use std::fs;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Map, Value};

use super::discovery::{
    discover_route_models, find_cli_binary, get_catalog_path, has_provider_key, http_get_json, load_env_keys, load_route_priority, parse_openrouter_catalog,
};

fn now_secs() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

fn nonempty_route(cached: &Value, route: &str) -> Option<Vec<String>> {
    let models = cached.get("routes")?.get(route)?.as_array()?;
    let out: Vec<String> = models.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).filter(|s| !s.is_empty()).collect();
    if out.is_empty() { None } else { Some(out) }
}

pub fn load_or_refresh_catalog(
    routes: Option<&[String]>,
    ttl_seconds: i64,
    force_refresh: bool,
    catalog_path: Option<&Path>,
    env_file: Option<&Path>,
) -> Value {
    let cpath = catalog_path.map(Path::to_path_buf).unwrap_or_else(get_catalog_path);
    let route_list = routes.map(|r| r.to_vec()).unwrap_or_else(|| load_route_priority(None));
    let now = now_secs();
    if !force_refresh && cpath.is_file() {
        if let Ok(text) = fs::read_to_string(&cpath) {
            if let Ok(cached) = serde_json::from_str::<Value>(&text) {
                let routes_obj = cached.get("routes").and_then(|v| v.as_object());
                let fresh = routes_obj.is_some()
                    && now - cached.get("fetched_at").and_then(|v| v.as_f64()).unwrap_or(0.0) < ttl_seconds as f64;
                let stale_cursor = route_list.iter().any(|r| r == "grok/native")
                    && routes_obj.is_some_and(|routes| !routes.contains_key("grok/native") && routes.contains_key("cursor/native"));
                if fresh && !stale_cursor {
                    return cached;
                }
            }
        }
    }
    let prior = fs::read_to_string(&cpath).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()).unwrap_or_else(|| json!({}));
    let env_map = load_env_keys(env_file);
    let mut discovered = Map::new();
    let mut metadata = Map::new();
    for route in &route_list {
        if route == "goose/openrouter" && find_cli_binary("goose").is_some() {
            if let Some(api_key) = has_provider_key("openrouter", &env_map) {
                match http_get_json(
                    "https://openrouter.ai/api/v1/models",
                    &[("Authorization", &format!("Bearer {api_key}")), ("Accept", "application/json")],
                ) {
                    Ok(data) => {
                        let (models, meta) = parse_openrouter_catalog(&data);
                        discovered.insert(route.clone(), json!(models));
                        metadata.insert(route.clone(), Value::Object(meta));
                    }
                    Err(_) => {
                        if let Some(old) = nonempty_route(&prior, route) {
                            discovered.insert(route.clone(), json!(old));
                        }
                    }
                }
                continue;
            }
        }
        if let Some(models) = discover_route_models(route, &env_map) {
            if models.is_empty() {
                if let Some(old) = nonempty_route(&prior, route) {
                    discovered.insert(route.clone(), json!(old));
                    continue;
                }
            }
            discovered.insert(route.clone(), json!(models));
        } else if let Some(old) = nonempty_route(&prior, route) {
            discovered.insert(route.clone(), json!(old));
        }
    }
    let payload = json!({
        "fetched_at": now,
        "ttl_seconds": ttl_seconds,
        "routes": discovered,
        "metadata": metadata,
    });
    if let Ok(text) = serde_json::to_string_pretty(&payload) {
        let _ = crate::process::store::atomic_write_text(&cpath, &format!("{text}\n"), 0o600);
    }
    payload
}
