//! Kill / let-go / purge cards and autoclose progress bars.

use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::Value;

use crate::formatting::excerpt;
use crate::jsonutil::{char_count, py_round, py_str_or_empty};
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};

use super::sanitize::{balance_md_code, md_quote_block, strip_tui_chrome_lines, strip_wrapping_quotes};
use super::session::ready_summary_lines;

pub const KILL_AUTOCLOSE_S: f64 = 10.0;

static KILL_BITS: AtomicU64 = AtomicU64::new(10.0f64.to_bits());

pub fn kill_autoclose_s() -> f64 {
    f64::from_bits(KILL_BITS.load(Ordering::Relaxed))
}

pub fn set_kill_autoclose_s(v: f64) {
    KILL_BITS.store(v.to_bits(), Ordering::Relaxed);
}

pub fn effective_kill_autoclose_s() -> f64 {
    let cur = kill_autoclose_s();
    if cur != DEFAULT_TIMEOUTS.kill_autoclose_s {
        cur
    } else {
        load_fleet_timeouts(None, false)
            .map(|t| t.kill_autoclose_s)
            .unwrap_or(DEFAULT_TIMEOUTS.kill_autoclose_s)
    }
}

pub fn format_autoclose_bar(remaining_s: f64, total_s: f64, width: usize) -> String {
    let live = kill_autoclose_s();
    let chosen = if total_s == 0.0 { live } else { total_s };
    let tot = chosen.max(1.0);
    let rem = remaining_s.clamp(0.0, tot);
    let filled = py_round((rem / tot) * width as f64).max(0) as usize;
    let empty = width.saturating_sub(filled);
    format!("`{}{}` {}s", "▓".repeat(filled), "░".repeat(empty), py_round(rem))
}

pub fn format_kill_autoclose_card(remaining_s: Option<f64>, total_s: Option<f64>) -> String {
    let tot = total_s.map(|t| t.max(1.0)).unwrap_or_else(effective_kill_autoclose_s);
    let rem = remaining_s.map(|r| r.max(0.0)).unwrap_or(tot);
    let bar = format_autoclose_bar(rem, tot, 8);
    format!("⏱ **Auto-close in {}s**\n{bar}\nThis topic will be removed unless you resume it.", py_round(rem))
}

pub fn format_let_go_autoclose_card(remaining_s: Option<f64>, total_s: Option<f64>) -> String {
    let tot = total_s.map(|t| t.max(1.0)).unwrap_or_else(effective_kill_autoclose_s);
    let rem = remaining_s.map(|r| r.max(0.0)).unwrap_or(tot);
    let bar = format_autoclose_bar(rem, tot, 8);
    format!("💨 **Letting go in {}s**\n{bar}\nThis topic will be removed unless you abort.", py_round(rem))
}

pub fn format_removal_header(shown: &str, reason: &str, emoji: &str) -> String {
    format!("`{shown}` •\nremoved after {reason} {emoji}")
}

pub fn format_removal_recap_card(
    session_name: &str,
    reason: &str,
    emoji: &str,
    user: &str,
    ready: &str,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    let shown = display_label_fn(session_name);
    let user_bit = if user.is_empty() {
        String::new()
    } else {
        balance_md_code(&strip_wrapping_quotes(&excerpt(user, 800)))
    };
    let mut parts = vec![
        format_removal_header(&shown, reason, emoji),
        String::new(),
        "👤 last request".to_string(),
        md_quote_block(if user_bit.is_empty() { "—" } else { &user_bit }),
        String::new(),
    ];
    parts.extend(ready_summary_lines(ready));
    parts.join("\n").trim().to_string()
}

pub fn format_killed_topic_closed_card(
    session_name: &str,
    user: &str,
    ready: &str,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    format_removal_recap_card(session_name, "killed", "🛑", user, ready, display_label_fn)
}

pub fn format_let_go_topic_closed_card(
    session_name: &str,
    user: &str,
    ready: &str,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    format_removal_recap_card(session_name, "letting it go", "💨", user, ready, display_label_fn)
}

pub fn format_inactive_topic_purged_card(
    session_name: &str,
    user: &str,
    ready: &str,
    inactive_seconds: f64,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    let hours = inactive_seconds.max(0.0) / 3600.0;
    format_removal_recap_card(
        session_name,
        &format!("{hours:.1}h inactivity"),
        "🧹",
        user,
        ready,
        display_label_fn,
    )
}

pub fn format_removed_inactive_entry_block(item: &Value, display_label_fn: &dyn Fn(&str) -> String) -> String {
    let obj = item.as_object();
    let sess = obj.map(|m| py_str_or_empty(m.get("session"))).unwrap_or_default();
    let shown = display_label_fn(&sess);
    let user = obj.map(|m| py_str_or_empty(m.get("user"))).unwrap_or_default();
    let ready = obj.map(|m| py_str_or_empty(m.get("ready"))).unwrap_or_default();
    let user_bit = if user.is_empty() {
        String::new()
    } else {
        balance_md_code(&strip_wrapping_quotes(&excerpt(&user, 400)))
    };
    let mut ready_raw = if ready.is_empty() {
        String::new()
    } else {
        excerpt(&strip_tui_chrome_lines(&ready, ""), 600)
    };
    if ready_raw.is_empty() && !ready.is_empty() {
        ready_raw = excerpt(&ready, 600);
    }
    let ready_bit = balance_md_code(&ready_raw);
    let mut lines = vec![
        format!("`{shown}` •"),
        "👤 last request".to_string(),
        md_quote_block(if user_bit.is_empty() { "—" } else { &user_bit }),
    ];
    if !ready_bit.is_empty() {
        lines.push("✅ last ready".to_string());
        lines.push(md_quote_block(&ready_bit));
    } else {
        lines.push("☑️ no last ready".to_string());
    }
    lines.join("\n")
}

pub fn format_removed_inactive_summary_chunks(
    entries: &[Value],
    display_label_fn: &dyn Fn(&str) -> String,
    max_chars: usize,
    header: Option<&str>,
) -> Vec<String> {
    if entries.is_empty() {
        return vec!["No inactive topics to remove.".to_string()];
    }
    let n = entries.len();
    let word = if n == 1 { "topic" } else { "topics" };
    let owned;
    let header = if let Some(h) = header {
        h
    } else {
        owned = format!("🧹 Removed {n} inactive forum {word}.");
        owned.as_str()
    };
    let sep = "\n\n──────\n\n";
    let mut chunks: Vec<String> = Vec::new();
    let mut current = header.to_string();
    for item in entries {
        let block = format_removed_inactive_entry_block(item, display_label_fn);
        let candidate = if current.is_empty() {
            block.clone()
        } else {
            format!("{current}{sep}{block}")
        };
        if !current.is_empty() && char_count(&candidate) > max_chars {
            chunks.push(current.trim().to_string());
            current = block;
        } else {
            current = candidate;
        }
    }
    if !current.is_empty() {
        chunks.push(current.trim().to_string());
    }
    chunks
}

pub fn format_removed_inactive_summary_card(entries: &[Value], display_label_fn: &dyn Fn(&str) -> String) -> String {
    format_removed_inactive_summary_chunks(entries, display_label_fn, 1_000_000, None).join("\n\n──────\n\n")
}

pub fn format_removed_all_summary_chunks(
    entries: &[Value],
    display_label_fn: &dyn Fn(&str) -> String,
    max_chars: usize,
) -> Vec<String> {
    if entries.is_empty() {
        return vec!["No forum topics to remove.".to_string()];
    }
    let n = entries.len();
    let verb = if n == 1 { "topic has" } else { "topics have" };
    let header = format!("🗑️ All {n} {verb} been removed.");
    format_removed_inactive_summary_chunks(entries, display_label_fn, max_chars, Some(&header))
}

pub fn format_l2_general_recap(
    session_name: &str,
    user: &str,
    ready: &str,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    let shown = display_label_fn(session_name);
    let user_bit = if user.is_empty() {
        String::new()
    } else {
        balance_md_code(&strip_wrapping_quotes(&excerpt(user, 800)))
    };
    let ready_lines = ready_summary_lines(ready);
    format!(
        "🧩 **`{shown}`** (L2 pod — read-only inspection)\n──────\n👤 last request\n{}\n\n{}\n\nℹ️ L2 pods require a strict `FILES:` / `TASK:` / `VERIFY:` contract and cannot be resumed interactively from Telegram. Start a `*-L1` session if you want L2 delegation.",
        md_quote_block(if user_bit.is_empty() { "—" } else { &user_bit }),
        ready_lines.join("\n")
    )
}

pub fn format_ephemeral_card_with_bar(body_text: &str, remaining_s: f64, total_s: f64, width: usize) -> String {
    let bar = format_autoclose_bar(remaining_s, total_s, width);
    format!("{}\n\n──────\n⏱ Auto-close · {bar}", body_text.trim_end())
}
