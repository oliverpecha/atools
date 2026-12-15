//! Watchdog duration parsing and formatting mirroring `src/core/duration.py`.

use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

use regex::Regex;

const UNIT1_W: usize = 3;
const UNIT2_W: usize = 3;
pub const DURATION_CELL_W: usize = UNIT1_W + 1 + UNIT2_W;

fn single_unit_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[0-9]+(\.[0-9]+)?[smhd]$").expect("valid single unit regex"))
}

fn bare_int_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[0-9]+$").expect("valid bare int regex"))
}

/// 365 days. Longer watchdog strings clamp here.
pub const MAX_DURATION_SECS: u64 = 31_536_000;

fn unit_mul(unit: u8) -> Option<f64> {
    match unit {
        b's' => Some(1.0),
        b'm' => Some(60.0),
        b'h' => Some(3600.0),
        b'd' => Some(86400.0),
        _ => None,
    }
}

/// Whole-string `Nh`/`Nm` compounds, including decimals (`1.5h30m`).
/// Returns `None` when any character is outside the anchored token grammar.
fn anchored_compound_secs(s: &str) -> Option<f64> {
    let bytes = s.as_bytes();
    let mut i = 0;
    let mut total = 0.0;
    let mut any = false;
    while i < bytes.len() {
        while i < bytes.len() && bytes[i] == b' ' {
            i += 1;
        }
        if i >= bytes.len() {
            break;
        }
        let start = i;
        if !bytes[i].is_ascii_digit() {
            return None;
        }
        while i < bytes.len() && bytes[i].is_ascii_digit() {
            i += 1;
        }
        if i < bytes.len() && bytes[i] == b'.' {
            i += 1;
            if i >= bytes.len() || !bytes[i].is_ascii_digit() {
                return None;
            }
            while i < bytes.len() && bytes[i].is_ascii_digit() {
                i += 1;
            }
        }
        if i >= bytes.len() {
            return None;
        }
        let mul = unit_mul(bytes[i])?;
        let num: f64 = s[start..i].parse().ok()?;
        if !num.is_finite() {
            return None;
        }
        total += num * mul;
        any = true;
        i += 1;
    }
    if any {
        Some(total)
    } else {
        None
    }
}

fn format_capped_secs(total: f64) -> String {
    format!("{}s", clamp_duration_secs(total))
}

fn clamp_duration_secs(total: f64) -> u64 {
    if !total.is_finite() || total <= 0.0 {
        0
    } else if total < 1.0 {
        1
    } else if total >= MAX_DURATION_SECS as f64 {
        MAX_DURATION_SECS
    } else {
        total as u64
    }
}

pub fn parse_duration(raw: &str) -> Result<String, String> {
    let s = raw.trim().to_lowercase();
    if s == "0" || s == "off" {
        return Ok("off".to_string());
    }
    if s.is_empty() {
        return Err("empty duration".to_string());
    }
    if s.starts_with('-') {
        return Err(format!("invalid duration: {raw}"));
    }
    if bare_int_re().is_match(&s) {
        return Ok(format!("{s}m"));
    }
    if single_unit_re().is_match(&s) {
        return Ok(s);
    }
    if let Some(total) = anchored_compound_secs(&s) {
        return Ok(format_capped_secs(total));
    }
    Err(format!("invalid duration: {raw}"))
}

fn clamp_seconds(seconds: f64) -> u64 {
    if seconds <= 0.0 || seconds.is_nan() {
        0
    } else if seconds >= u64::MAX as f64 {
        u64::MAX
    } else {
        seconds as u64
    }
}

/// Biggest two units: `(days, hours)` | `(hours, min)` | `(min, sec)` | `(sec, "")`.
pub fn duration_unit_pair(seconds: f64) -> (String, String) {
    let secs = clamp_seconds(seconds);
    let days = secs / 86400;
    let rem = secs % 86400;
    let hours = rem / 3600;
    let rem = rem % 3600;
    let minutes = rem / 60;
    let s = rem % 60;
    if days > 0 {
        (format!("{days}d"), format!("{hours}h"))
    } else if hours > 0 {
        (format!("{hours}h"), format!("{minutes:02}m"))
    } else if minutes > 0 {
        (format!("{minutes}m"), format!("{s:02}s"))
    } else {
        (format!("{s}s"), String::new())
    }
}

/// True when the visible second unit is seconds (duration under 1 hour).
pub fn duration_shows_seconds(seconds: f64) -> bool {
    let (a, b) = duration_unit_pair(seconds);
    a.ends_with('s') || b.ends_with('s')
}

/// Fixed two-unit columns for explorer elapsed/left (always 7 visible cols).
pub fn format_two_col_duration(seconds: f64) -> String {
    let (a, b) = duration_unit_pair(seconds);
    format!("{a:>UNIT1_W$} {b:<UNIT2_W$}")
}

/// Pad an already-formatted two-unit string (or now/dash) into fixed columns.
pub fn format_duration_cell(raw: &str) -> String {
    let text = raw.trim();
    if text.is_empty() || matches!(text, "-" | "—" | "N/A") {
        return format!("{:>UNIT1_W$} {:<UNIT2_W$}", "—", "");
    }
    if text.eq_ignore_ascii_case("now") {
        return format!("{:>UNIT1_W$} {:<UNIT2_W$}", "now", "");
    }
    let mut parts = text.split_whitespace();
    let a = parts.next().unwrap_or("—");
    let b = parts.next().unwrap_or("");
    format!("{a:>UNIT1_W$} {b:<UNIT2_W$}")
}

/// Two-unit wall clock: min+sec, hours+min, or days+hours.
pub fn format_compact_duration(seconds: f64) -> String {
    let (a, b) = duration_unit_pair(seconds);
    format!("{a} {b}").trim().to_string()
}

/// Human span: 45s, 1m 30s, 1h 20m, 2d 3h. Never 80m.
pub fn format_pretty_span(seconds: f64) -> String {
    let secs = clamp_seconds(seconds);
    let days = secs / 86400;
    let rem = secs % 86400;
    let hours = rem / 3600;
    let rem = rem % 3600;
    let minutes = rem / 60;
    let s = rem % 60;
    if days > 0 {
        if hours > 0 {
            format!("{days}d {hours}h")
        } else {
            format!("{days}d")
        }
    } else if hours > 0 {
        if minutes > 0 {
            format!("{hours}h {minutes}m")
        } else {
            format!("{hours}h")
        }
    } else if minutes > 0 {
        if s > 0 {
            format!("{minutes}m {s}s")
        } else {
            format!("{minutes}m")
        }
    } else {
        format!("{secs}s")
    }
}

/// Active elapsed/left: two units, fixed columns.
pub fn format_live_duration(seconds: f64) -> String {
    format_two_col_duration(seconds)
}

/// Watchdog string to seconds. `None` if off/invalid.
pub fn duration_to_seconds(raw: &str) -> Option<i64> {
    let parsed = parse_duration(raw).ok()?;
    if parsed == "off" || parsed == "0" {
        return None;
    }
    if single_unit_re().is_match(&parsed) {
        let unit = parsed.chars().last()?;
        let num_str = &parsed[..parsed.len() - unit.len_utf8()];
        let n: f64 = num_str.parse().ok()?;
        let mul = match unit {
            's' => 1.0,
            'm' => 60.0,
            'h' => 3600.0,
            'd' => 86400.0,
            _ => return None,
        };
        return Some(clamp_duration_secs(n * mul) as i64);
    }
    if !parsed.is_empty() && parsed.chars().all(|c| c.is_ascii_digit()) {
        let n: u64 = parsed.parse().ok()?;
        return Some(n.min(MAX_DURATION_SECS) as i64);
    }
    None
}

/// Time left on a watchdog using two compact units, or empty if there is no timer.
pub fn format_until_clock(start_ts: f64, watchdog: &str, now: Option<f64>) -> String {
    let Some(secs) = duration_to_seconds(watchdog) else {
        return String::new();
    };
    if secs == 0 {
        return String::new();
    }
    let deadline = start_ts + secs as f64;
    let current = now.unwrap_or_else(|| {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    });
    let remaining = deadline - current;
    if remaining <= 0.0 {
        return "now".to_string();
    }
    format_compact_duration(remaining)
}
