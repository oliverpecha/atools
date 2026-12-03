//! Session label helpers mirroring `src/core/labels.py`.

use std::sync::OnceLock;

use regex::Regex;

fn label_depth_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)-L([0-9]+)$").expect("valid label depth regex"))
}

/// Return `n` when the arouter label ends with `-Ln`; otherwise `None`.
pub fn label_depth_level(session_name: &str) -> Option<u32> {
    let trimmed = session_name.trim();
    let caps = label_depth_re().captures(trimmed)?;
    caps.get(1)?.as_str().parse::<u32>().ok()
}
