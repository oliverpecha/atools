//! UTC timestamps and epoch conversions.

use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::Value;

pub fn now_epoch_f64() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn epoch_secs_to_iso(secs: i64) -> String {
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let hour = rem / 3_600;
    let minute = (rem % 3_600) / 60;
    let second = rem % 60;

    // Howard Hinnant's civil_from_days
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = y + if m <= 2 { 1 } else { 0 };

    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{minute:02}:{second:02}Z")
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

fn is_leap_year(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || (y % 400 == 0)
}

fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if is_leap_year(y) {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

pub fn utc_now_iso() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    epoch_secs_to_iso(secs)
}

pub fn epoch_to_utc_iso(val: Option<&Value>) -> String {
    match val {
        Some(Value::String(s)) => {
            let trimmed = s.trim();
            if trimmed.is_empty() {
                return utc_now_iso();
            }
            if let Ok(f) = trimmed.parse::<f64>() {
                if f.is_finite() {
                    return epoch_secs_to_iso(f.floor() as i64);
                }
            }
            trimmed.to_string()
        }
        Some(Value::Number(n)) => {
            if let Some(f) = n.as_f64() {
                if f.is_finite() {
                    return epoch_secs_to_iso(f.floor() as i64);
                }
            }
            utc_now_iso()
        }
        _ => utc_now_iso(),
    }
}

fn parse_iso_timestamp(s: &str) -> Option<f64> {
    // Expected prefix: YYYY-MM-DD[T ]HH:MM:SS
    let bytes = s.as_bytes();
    if bytes.len() < 19 || !bytes[..19].iter().all(|b| b.is_ascii()) {
        return None;
    }
    if bytes[4] != b'-' || bytes[7] != b'-' || !(bytes[10] == b'T' || bytes[10] == b't' || bytes[10] == b' ')
        || bytes[13] != b':' || bytes[16] != b':'
    {
        return None;
    }
    let year: i64 = s[0..4].parse().ok()?;
    let month: i64 = s[5..7].parse().ok()?;
    let day: i64 = s[8..10].parse().ok()?;
    let hour: i64 = s[11..13].parse().ok()?;
    let minute: i64 = s[14..16].parse().ok()?;
    let second: i64 = s[17..19].parse().ok()?;

    if !(1..=12).contains(&month)
        || day < 1
        || day > days_in_month(year, month)
        || !(0..=23).contains(&hour)
        || !(0..=59).contains(&minute)
        || !(0..=59).contains(&second)
    {
        return None;
    }

    let mut rest = &s[19..];
    let mut frac = 0.0_f64;
    if let Some(after_dot) = rest.strip_prefix('.') {
        let digits_len = after_dot
            .bytes()
            .take_while(|b| b.is_ascii_digit())
            .count();
        if digits_len == 0 {
            return None;
        }
        let frac_str = &after_dot[..digits_len];
        let frac_num: f64 = format!("0.{frac_str}").parse().ok()?;
        frac = frac_num;
        rest = &after_dot[digits_len..];
    }

    let mut offset_secs: i64 = 0;
    if !rest.is_empty() {
        if rest == "Z" || rest == "z" {
            offset_secs = 0;
        } else if let Some(sign_ch) = rest.chars().next() {
            if sign_ch == '+' || sign_ch == '-' {
                let sign = if sign_ch == '+' { 1_i64 } else { -1_i64 };
                let tz = &rest[1..];
                if !tz.is_ascii() {
                    return None;
                }
                let (th, tm) = if tz.len() == 5 && tz.as_bytes()[2] == b':' {
                    (tz[0..2].parse::<i64>().ok()?, tz[3..5].parse::<i64>().ok()?)
                } else if tz.len() == 4 && tz.bytes().all(|b| b.is_ascii_digit()) {
                    (tz[0..2].parse::<i64>().ok()?, tz[2..4].parse::<i64>().ok()?)
                } else {
                    return None;
                };
                if !(0..=23).contains(&th) || !(0..=59).contains(&tm) {
                    return None;
                }
                offset_secs = sign * (th * 3_600 + tm * 60);
            } else {
                // Unknown trailing suffix; mirror Python fallback on first 19 chars as UTC
                frac = 0.0;
                offset_secs = 0;
            }
        }
    }

    let days = days_from_civil(year, month, day);
    let total_secs = days * 86_400 + hour * 3_600 + minute * 60 + second - offset_secs;
    Some(total_secs as f64 + frac)
}

pub fn parse_utc_to_epoch(val: Option<&Value>) -> Option<f64> {
    let v = val?;
    match v {
        Value::Null => None,
        Value::Number(n) => {
            let f = n.as_f64()?;
            if !f.is_finite() {
                return None;
            }
            Some(if f.abs() < 1e11 { f } else { f / 1000.0 })
        }
        Value::String(raw) => {
            let s = raw.trim();
            if s.is_empty() {
                return None;
            }
            if let Ok(f) = s.parse::<f64>() {
                if f.is_finite() {
                    return Some(if f.abs() < 1e11 { f } else { f / 1000.0 });
                }
            }
            parse_iso_timestamp(s)
        }
        _ => None,
    }
}
