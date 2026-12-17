//! Copy fleet notify policy from the environment into session metadata.

use std::env;

use serde_json::{json, Value};

fn policy() -> String {
    env::var("ATOOLS_NOTIFY_POLICY")
        .unwrap_or_default()
        .trim()
        .to_ascii_lowercase()
}

fn quiet_policy(pol: &str) -> bool {
    matches!(pol, "silent" | "rollup" | "escalate_only")
}

/// Fill notify, group, and role keys that the caller has not already set.
pub fn inject_env_notify_metadata(target: &mut Value) {
    let Some(obj) = target.as_object_mut() else {
        return;
    };
    let pol = policy();
    if env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        obj.entry("notify_disabled".to_string()).or_insert(json!(true));
        let stored = if quiet_policy(&pol) { pol.clone() } else { "silent".to_string() };
        obj.entry("notify_policy".to_string()).or_insert(json!(stored));
    } else if matches!(pol.as_str(), "topic" | "rollup" | "silent" | "escalate_only") {
        if quiet_policy(&pol) {
            obj.entry("notify_disabled".to_string()).or_insert(json!(true));
        }
        obj.entry("notify_policy".to_string()).or_insert(json!(pol.clone()));
    }
    if let Ok(gid) = env::var("ATOOLS_GROUP_ID") {
        let gid = gid.trim();
        if !gid.is_empty() {
            obj.entry("group_id".to_string()).or_insert(json!(gid));
        }
    }
    if let Ok(role) = env::var("ATOOLS_ROLE") {
        let role = role.trim();
        if !role.is_empty() {
            obj.entry("role".to_string()).or_insert(json!(role));
        }
    }
}

/// Session-start hooks stay quiet for silent, rollup, and escalate-only policies.
pub fn notify_emit_allowed() -> bool {
    if env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    !quiet_policy(&policy())
}
