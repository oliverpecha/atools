//! Milestone heading detection for session audits.

const MILESTONE_KEYWORDS: [&str; 5] = ["plan", "finding", "pivot", "milestone", "blocked"];

fn head_eq_key(s: &str, key: &str) -> bool {
    s.get(..key.len()).is_some_and(|head| head.eq_ignore_ascii_case(key))
}

fn after_key<'a>(s: &'a str, key: &str) -> Option<&'a str> {
    if head_eq_key(s, key) {
        s.get(key.len()..)
    } else {
        None
    }
}

pub fn is_milestone_text(text: &str) -> bool {
    let s = text.trim_start();
    let s = s.trim_start_matches(|c: char| !c.is_ascii_alphanumeric() && c != '*');
    if let Some(rest) = s.strip_prefix("**") {
        let rest = rest.trim_start_matches(|c: char| !c.is_ascii_alphanumeric());
        for key in MILESTONE_KEYWORDS {
            if let Some(after) = after_key(rest, key) {
                let after = after.trim_start_matches(':').trim_start();
                if after.starts_with("**") {
                    return true;
                }
            }
        }
    }
    for key in MILESTONE_KEYWORDS {
        if let Some(after) = after_key(s, key) {
            if after.trim_start().starts_with(':') {
                return true;
            }
        }
    }
    false
}

pub fn parse_milestone_heading_and_body(text: &str) -> (String, String) {
    let lines = super::super::lines::py_splitlines(text);
    if lines.is_empty() {
        return ("Milestone".into(), String::new());
    }
    let first = lines[0].trim();
    if let Some(rest) = first.strip_prefix("**").or_else(|| {
        let idx = first.find("**");
        idx.and_then(|i| first[i..].strip_prefix("**"))
    }) {
        if let Some(end) = rest.find("**") {
            let title = rest[..end].trim().trim_end_matches(':').trim().to_string();
            let rest_first = rest[end + 2..].trim_start_matches([' ', ':', '—', '-']).trim().to_string();
            let mut tail = Vec::new();
            if !rest_first.is_empty() {
                tail.push(rest_first);
            }
            tail.extend(lines.iter().skip(1).map(|s| (*s).to_string()));
            return (if title.is_empty() { "Milestone".into() } else { title }, tail.join("\n").trim().to_string());
        }
    }
    for key in MILESTONE_KEYWORDS {
        if let Some(after_raw) = after_key(first, key) {
            let after = after_raw.trim_start();
            if let Some(body) = after.strip_prefix(':') {
                let mut tail = Vec::new();
                let body = body.trim();
                if !body.is_empty() {
                    tail.push(body.to_string());
                }
                tail.extend(lines.iter().skip(1).map(|s| (*s).to_string()));
                let title = {
                    let mut c = key.chars();
                    match c.next() {
                        Some(f) => f.to_uppercase().collect::<String>() + c.as_str(),
                        None => "Milestone".into(),
                    }
                };
                return (title, tail.join("\n").trim().to_string());
            }
        }
    }
    let cleaned = first.replace("**", "").trim().to_string();
    let body = lines.iter().skip(1).copied().collect::<Vec<_>>().join("\n");
    (if cleaned.is_empty() { "Milestone".into() } else { cleaned }, body.trim().to_string())
}

pub fn milestone_emoji(title: &str) -> &'static str {
    if title.trim().eq_ignore_ascii_case("plan") {
        "📝"
    } else {
        "📍"
    }
}
