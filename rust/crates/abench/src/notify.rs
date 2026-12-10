//! Best-effort Telegram notifications. Failures are swallowed.

use serde_json::Value;

use crate::util::{obj_pairs, py_json_dumps, python_run};

const NOTIFY_SCRIPT: &str = r#"
import json, os, sys
if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
    sys.exit(3)
data = json.load(sys.stdin)
try:
    from fleet.notify import send_telegram
    res = send_telegram(data["session"], data["sha"], data["message"], extra={"mode": "system"})
    sys.exit(0 if res else 1)
except Exception:
    sys.exit(1)
"#;

pub fn notify_telegram_best_effort(message: &str, suite_id: &str) -> bool {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    let session = if suite_id.is_empty() {
        "abench".to_string()
    } else {
        format!("abench-{suite_id}")
    };
    let tag_src = if suite_id.is_empty() { "bench" } else { suite_id };
    let sha_tag: String = tag_src.chars().take(12).collect();
    let payload = obj_pairs(vec![
        ("session", Value::String(session)),
        ("sha", Value::String(sha_tag)),
        ("message", Value::String(message.to_string())),
    ]);
    match python_run(NOTIFY_SCRIPT, py_json_dumps(&payload).as_bytes()) {
        Ok((status, _, _)) => status.success(),
        Err(_) => false,
    }
}
