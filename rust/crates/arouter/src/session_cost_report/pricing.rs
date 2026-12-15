//! Goose catalog pricing and turn-by-turn cache/ROI presentation.

use std::fs;
use std::path::Path;

use serde_json::{json, Value};

pub const FLEX_PROVIDERS: &[&str] = &["google_flex", "gemini_flex"];

pub fn split_model_spec(model_spec: &str) -> (String, String) {
    let raw = model_spec.trim();
    if let Some((prov, model)) = raw.split_once(':') {
        (prov.trim().to_ascii_lowercase(), model.trim().to_string())
    } else {
        (String::new(), raw.to_string())
    }
}

pub fn is_flex_provider(provider: &str, model_id: &str) -> bool {
    let p = provider.trim().to_ascii_lowercase();
    FLEX_PROVIDERS.contains(&p.as_str()) || p.starts_with("gemini_flex") || model_id.ends_with("-flex")
}

fn catalog_provider(provider: &str) -> String {
    let p = provider.trim().to_ascii_lowercase();
    if matches!(p.as_str(), "gemini" | "gemini_flex" | "google_flex" | "google") {
        "google".to_string()
    } else {
        p.replace("_proxy", "")
    }
}

pub fn lookup_goose_rate(provider: &str, model_id: &str, catalog_path: &Path) -> Option<Value> {
    if !catalog_path.is_file() {
        return None;
    }
    let catalog: Value = serde_json::from_str(&fs::read_to_string(catalog_path).ok()?).ok()?;
    let catalog = catalog.as_object()?;
    let flex = is_flex_provider(provider, model_id);
    let clean_model = if let Some(stripped) = model_id.strip_suffix("-flex") { stripped } else { model_id };
    let prov_norm = catalog_provider(provider);
    let mut candidates: Vec<Value> = Vec::new();
    if let Some(models) = catalog.get(&prov_norm).and_then(|v| v.get("models")).and_then(|v| v.as_object()) {
        if let Some(hit) = models.get(clean_model) {
            candidates.push(hit.clone());
        }
    }
    if candidates.is_empty() {
        let short_tail = clean_model.rsplit('/').next().unwrap_or(clean_model);
        for v_obj in catalog.values() {
            let Some(models) = v_obj.get("models").and_then(|v| v.as_object()) else {
                continue;
            };
            if let Some(hit) = models.get(clean_model) {
                candidates.push(hit.clone());
                break;
            }
            if let Some(hit) = models.get(short_tail) {
                candidates.push(hit.clone());
                break;
            }
        }
    }
    let cost = candidates.first()?.get("cost")?.as_object()?;
    if !cost.contains_key("input") && !cost.contains_key("output") {
        return None;
    }
    let mult = if flex { 0.5 } else { 1.0 };
    let std_in = cost.get("input").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let std_out = cost.get("output").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let std_cache = cost.get("cache_read").and_then(|v| v.as_f64()).unwrap_or(std_in);
    Some(json!({
        "model": clean_model,
        "is_flex": flex,
        "multiplier": mult,
        "prompt": round6(std_in * mult),
        "completion": round6(std_out * mult),
        "cache_read": round6(std_cache * mult),
        "std_prompt": std_in,
        "std_completion": std_out,
        "std_cache_read": std_cache,
    }))
}

fn fmt_general(n: f64) -> String {
    let s = format!("{n:.6}");
    let trimmed = s.trim_end_matches('0').trim_end_matches('.');
    if trimmed.is_empty() { "0".into() } else { trimmed.to_string() }
}

fn round6(v: f64) -> f64 {
    (v * 1_000_000.0).round() / 1_000_000.0
}

pub fn format_pricing_header(model_spec: &str, catalog_path: &Path) -> String {
    let (prov, model) = split_model_spec(model_spec);
    if prov.starts_with("nvidia") {
        return "$0.00/M [NVIDIA NIM free tier]".into();
    }
    let Some(rate) = lookup_goose_rate(&prov, &model, catalog_path) else {
        return "catalog-unlisted".into();
    };
    let tag = if rate["is_flex"].as_bool().unwrap_or(false) { " [50% Flex]" } else { "" };
    format!(
        "${}/M in, ${}/M cache, ${}/M out{tag}",
        fmt_general(rate["prompt"].as_f64().unwrap_or(0.0)),
        fmt_general(rate["cache_read"].as_f64().unwrap_or(0.0)),
        fmt_general(rate["completion"].as_f64().unwrap_or(0.0))
    )
}

fn commas(n: i64) -> String {
    let neg = n < 0;
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    for (i, ch) in digits.chars().rev().enumerate() {
        if i > 0 && i % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    let body: String = out.chars().rev().collect();
    if neg { format!("-{body}") } else { body }
}

fn pad_left(s: &str, width: usize) -> String {
    if s.len() >= width { s.to_string() } else { format!("{s:>width$}") }
}

#[derive(Clone, Debug)]
pub struct TurnInput {
    pub content_json: String,
    pub metadata_json: String,
}

pub fn analyze_messages(session_id: &str, provider: &str, model: &str, goose_cost: Option<f64>, acc: (i64, i64, i64), rows: &[TurnInput], catalog_path: &Path) -> Value {
    let flex = is_flex_provider(provider, model);
    let rate = lookup_goose_rate(provider, model, catalog_path);
    let mut turns = Vec::new();
    let mut cache_floor: Option<i64> = None;
    let mut prev_in = 0i64;
    let mut total_missed = 0i64;
    let mut actual_sum = 0.0;
    let mut sticky_sum = 0.0;
    for (idx, row) in rows.iter().enumerate() {
        let turn_no = idx as i64 + 1;
        let meta: Value = serde_json::from_str(&row.metadata_json).unwrap_or(json!({}));
        let usage = meta.get("usage").cloned().unwrap_or(json!({}));
        let inp = usage.get("inputTokens").and_then(|v| v.as_i64()).unwrap_or(0);
        let cac = usage.get("cacheReadTokens").and_then(|v| v.as_i64()).unwrap_or(0);
        let out = usage.get("outputTokens").and_then(|v| v.as_i64()).unwrap_or(0);
        let uncached = (inp - cac).max(0);
        if cac > 0 && (cache_floor.is_none() || prev_in < cache_floor.unwrap_or(0)) {
            let base = if prev_in > 0 { prev_in.min(cac) } else { cac };
            cache_floor = Some(base.max(1));
        }
        let caching_active = cache_floor.is_some_and(|floor| prev_in >= floor);
        let expected_cache = if turn_no > 1 && caching_active { prev_in } else { cac };
        let missed = if turn_no > 1 && caching_active { (expected_cache - cac).max(0) } else { 0 };
        total_missed += missed;
        let blocks: Vec<Value> = serde_json::from_str(&row.content_json).unwrap_or_else(|_| vec![]);
        let mut tools = Vec::new();
        for b in &blocks {
            if b.get("type").and_then(|v| v.as_str()) == Some("toolRequest") {
                let name = b.get("toolCall").and_then(|t| t.get("value")).and_then(|v| v.get("name")).and_then(|n| n.as_str()).unwrap_or("");
                tools.push(Value::String(name.to_string()));
            }
        }
        let mut turn_usd = 0.0;
        let mut sticky_std = 0.0;
        if let Some(rate) = &rate {
            turn_usd = (uncached as f64 * rate["prompt"].as_f64().unwrap_or(0.0)
                + cac as f64 * rate["cache_read"].as_f64().unwrap_or(0.0)
                + out as f64 * rate["completion"].as_f64().unwrap_or(0.0))
                / 1_000_000.0;
            let sticky_cac = inp.min(expected_cache);
            let sticky_unc = (inp - sticky_cac).max(0);
            sticky_std = (sticky_unc as f64 * rate["std_prompt"].as_f64().unwrap_or(0.0)
                + sticky_cac as f64 * rate["std_cache_read"].as_f64().unwrap_or(0.0)
                + out as f64 * rate["std_completion"].as_f64().unwrap_or(0.0))
                / 1_000_000.0;
            actual_sum += turn_usd;
            sticky_sum += sticky_std;
        }
        turns.push(json!({
            "turn": turn_no,
            "input_tokens": inp,
            "cache_read_tokens": cac,
            "uncached_tokens": uncached,
            "output_tokens": out,
            "missed_prefix_tokens": missed,
            "cache_Drop": missed > 4096,
            "turn_usd": round6(turn_usd),
            "sticky_std_turn_usd": round6(sticky_std),
            "tools": tools,
        }));
        prev_in = inp;
    }
    let mult = if flex { 0.5 } else { 1.0 };
    let effective = if let Some(cost) = goose_cost {
        Some(round6(cost * mult))
    } else if rate.is_some() {
        Some(round6(actual_sum))
    } else {
        None
    };
    json!({
        "session_id": session_id,
        "provider": provider,
        "model": model,
        "is_flex": flex,
        "turns_count": turns.len(),
        "input_tokens": acc.0,
        "cache_read_tokens": acc.2,
        "output_tokens": acc.1,
        "missed_prefix_tokens": total_missed,
        "goose_raw_cost_usd": goose_cost.map(round6),
        "effective_usd": effective,
        "turn_sum_usd": if rate.is_some() { Some(round6(actual_sum)) } else { None::<f64> },
        "sticky_std_counterfactual_usd": if rate.is_some() { Some(round6(sticky_sum)) } else { None::<f64> },
        "rate": rate,
        "turns": turns,
    })
}

pub fn render_turn_table(report: &Value) -> String {
    let turns = report.get("turns").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    if turns.is_empty() {
        return String::new();
    }
    let sid = report["session_id"].as_str().unwrap_or("");
    let model = report["model"].as_str().unwrap_or("");
    let tier_lbl = if report["is_flex"].as_bool().unwrap_or(false) { "FLEX 0.5x" } else { "STANDARD" };
    let eff = report.get("effective_usd").and_then(|v| v.as_f64());
    let eff_s = eff.map(|v| format!("${v:.4}")).unwrap_or_else(|| "n/a".into());
    let mut lines = vec![
        format!("📊 [arouter] Session Telemetry: {sid} · {model} ({tier_lbl}) · Turns: {} · Effective: {eff_s}", turns.len()),
        format!(" {:>2} | {:>8} | {:>8} | {:>8} | {:>7} | {:>8} | {}", "T", "InTok", "Cache", "Uncached", "OutTok", "TurnUSD", "Status / Tools"),
        format!(" {}", "-".repeat(78)),
    ];
    let mut drops = 0i64;
    for t in &turns {
        let drop = t["cache_Drop"].as_bool().unwrap_or(false);
        if drop {
            drops += 1;
        }
        let flag = if drop { "⚠️ CACHE_MISS " } else { "" };
        let tools = t["tools"].as_array().map(|a| a.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>().join(",")).unwrap_or_default();
        let tools_s: String = tools.chars().take(32).collect();
        lines.push(format!(
            " {:>2} | {} | {} | {} | {} | ${:>7.4} | {flag}{tools_s}",
            t["turn"].as_i64().unwrap_or(0),
            pad_left(&commas(t["input_tokens"].as_i64().unwrap_or(0)), 8),
            pad_left(&commas(t["cache_read_tokens"].as_i64().unwrap_or(0)), 8),
            pad_left(&commas(t["uncached_tokens"].as_i64().unwrap_or(0)), 8),
            pad_left(&commas(t["output_tokens"].as_i64().unwrap_or(0)), 7),
            t["turn_usd"].as_f64().unwrap_or(0.0)
        ));
    }
    lines.push(format!(" {}", "-".repeat(78)));
    let in_t = report["input_tokens"].as_i64().unwrap_or(0);
    let ca_t = report["cache_read_tokens"].as_i64().unwrap_or(0);
    let un_t = (in_t - ca_t).max(0);
    let ou_t = report["output_tokens"].as_i64().unwrap_or(0);
    let mut foot = format!(
        " Σ  | {} | {} | {} | {} | {:>8} |",
        pad_left(&commas(in_t), 8),
        pad_left(&commas(ca_t), 8),
        pad_left(&commas(un_t), 8),
        pad_left(&commas(ou_t), 7),
        eff_s
    );
    if report["is_flex"].as_bool().unwrap_or(false) {
        if let Some(cf) = report.get("sticky_std_counterfactual_usd").and_then(|v| v.as_f64()) {
            if cf != 0.0 {
                let realized = (cf - eff.unwrap_or(0.0)) / cf * 100.0;
                let verdict = if realized >= 0.0 {
                    format!("{realized:+.1}% SAVED")
                } else {
                    format!("🚨 {realized:+.1}% LOSS")
                };
                foot.push_str(&format!(" vs Sticky-Std ${cf:.4} ({verdict}; {drops} cache drops / {} missed tok)", commas(report["missed_prefix_tokens"].as_i64().unwrap_or(0))));
            }
        }
    }
    lines.push(foot);
    lines.join("\n")
}
