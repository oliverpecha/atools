//! UTC timestamps matching `datetime.now(timezone.utc)`.

use std::time::{SystemTime, UNIX_EPOCH};

struct Parts {
    year: i64,
    month: i64,
    day: i64,
    hour: i64,
    minute: i64,
    second: i64,
}

fn parts_now() -> Parts {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let hour = rem / 3_600;
    let minute = (rem % 3_600) / 60;
    let second = rem % 60;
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
    Parts {
        year,
        month: m,
        day: d,
        hour,
        minute,
        second,
    }
}

pub(crate) fn utc_now() -> String {
    let p = parts_now();
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z",
        p.year, p.month, p.day, p.hour, p.minute, p.second
    )
}

pub(crate) fn utc_stamp() -> String {
    let p = parts_now();
    format!(
        "{:04}{:02}{:02}T{:02}{:02}Z",
        p.year, p.month, p.day, p.hour, p.minute
    )
}

pub(crate) fn utc_hms() -> String {
    let p = parts_now();
    format!("{:02}{:02}{:02}", p.hour, p.minute, p.second)
}
