//! Forum-topic sticker chip map and cached `getForumTopicIconStickers` ids.

use std::collections::HashMap;
use std::sync::Mutex;

use serde_json::Value;

use super::common::{json_headers, Poster};
use super::config::{resolve_cfg, telegram_creds};

pub const FORUM_ICON_COLOR_GREEN: i64 = 9_367_192;

pub fn forum_sticker_emoji(status_icon: &str) -> String {
    let mapped = match status_icon {
        "\u{2705}" => "\u{2705}",
        "\u{1f9e0}" => "\u{1f9e0}",
        "\u{270d}\u{fe0f}" => "\u{270d}\u{fe0f}",
        "\u{1f4bb}" => "\u{1f4bb}",
        "\u{1f3c1}" => "\u{1f3c1}",
        "\u{203c}\u{fe0f}" => "\u{203c}\u{fe0f}",
        "\u{2757}\u{fe0f}" => "\u{2757}\u{fe0f}",
        "\u{23f3}" => "\u{2615}\u{fe0f}",
        "\u{1f510}" => "\u{1faaa}",
        "\u{1f464}" => "\u{1f5e3}",
        "\u{1f4f1}" => "\u{1f4f1}",
        "\u{1f504}" => "\u{1f4e3}",
        "\u{26a1}\u{fe0f}" => "\u{26a1}\u{fe0f}",
        "\u{1f4a1}" => "\u{1faaa}",
        "\u{1f7e2}" => "\u{2705}",
        "\u{1f4ad}" => "\u{1f9e0}",
        "\u{1f5a5}" => "\u{1f4bb}",
        "\u{1f6a8}" => "\u{203c}\u{fe0f}",
        "\u{26a0}\u{fe0f}" => "\u{2757}\u{fe0f}",
        "\u{1f6d1}" => "\u{203c}\u{fe0f}",
        "\u{1f680}" => "\u{1f680}",
        "\u{1f3f4}\u{200d}\u{2620}\u{fe0f}" => "\u{1f3f4}\u{200d}\u{2620}\u{fe0f}",
        "\u{1f4cd}" => "\u{2b50}\u{fe0f}",
        "\u{1f4cc}" => "\u{2b50}\u{fe0f}",
        "\u{2b50}\u{fe0f}" => "\u{2b50}\u{fe0f}",
        "\u{2b50}" => "\u{2b50}\u{fe0f}",
        _ => "",
    };
    if mapped.is_empty() {
        status_icon.to_string()
    } else {
        mapped.to_string()
    }
}

fn cache() -> &'static Mutex<Option<HashMap<String, String>>> {
    static CACHE: Mutex<Option<HashMap<String, String>>> = Mutex::new(None);
    &CACHE
}

pub fn clear_forum_icon_cache() {
    *cache().lock().unwrap_or_else(|e| e.into_inner()) = None;
}

pub fn fetch_forum_topic_icon_ids<P: Poster>(cfg: Option<&Value>, post: &P) -> HashMap<String, String> {
    let mut out = HashMap::new();
    let cfg = resolve_cfg(cfg);
    let (token, _) = telegram_creds(&cfg);
    if token.is_empty() {
        return out;
    }
    let url = format!("https://api.telegram.org/bot{token}/getForumTopicIconStickers");
    let Ok(raw) = post.post(&url, b"{}", &json_headers(), 5.0) else {
        return out;
    };
    let Ok(data) = serde_json::from_slice::<Value>(&raw) else {
        return out;
    };
    let Some(stickers) = data.get("result").and_then(|v| v.as_array()) else {
        return out;
    };
    for sticker in stickers {
        let Some(sticker) = sticker.as_object() else { continue };
        let em = sticker.get("emoji").and_then(|v| v.as_str()).unwrap_or("");
        let cid = sticker.get("custom_emoji_id").and_then(|v| v.as_str()).unwrap_or("");
        if !em.is_empty() && !cid.is_empty() && !out.contains_key(em) {
            out.insert(em.to_string(), cid.to_string());
        }
    }
    out
}

pub fn cached_icon_ids<P: Poster>(cfg: Option<&Value>, post: &P) -> HashMap<String, String> {
    let mut guard = cache().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(hit) = guard.clone() {
        return hit;
    }
    let fetched = fetch_forum_topic_icon_ids(cfg, post);
    *guard = Some(fetched.clone());
    fetched
}

pub fn forum_icon_custom_emoji_id<P: Poster>(status_icon: &str, cfg: Option<&Value>, post: &P) -> Option<String> {
    let sticker = forum_sticker_emoji(status_icon);
    let ids = cached_icon_ids(cfg, post);
    ids.get(&sticker).cloned().or_else(|| ids.get(status_icon).cloned()).filter(|s| !s.is_empty())
}

pub fn launch_forum_icon_and_suffix<P: Poster>(origin: &str, post: &P) -> (String, String) {
    let phone = origin.trim().eq_ignore_ascii_case("telegram");
    let suffix = if phone { "Phone" } else { "VPS" };
    let fallback = if phone { "\u{1f4f1}" } else { "\u{1f464}" };
    if forum_icon_custom_emoji_id("\u{26a1}\u{fe0f}", None, post).is_some() {
        return ("\u{26a1}\u{fe0f}".to_string(), suffix.to_string());
    }
    if forum_icon_custom_emoji_id("\u{1f680}", None, post).is_some() {
        return ("\u{1f680}".to_string(), suffix.to_string());
    }
    (fallback.to_string(), suffix.to_string())
}

pub fn forum_topic_title(session_name: &str, _icon: &str, suffix: &str) -> String {
    let name = super::config::display_session_label(session_name);
    let su = suffix.trim();
    let title = if !name.is_empty() && !su.is_empty() {
        format!("{name} \u{00b7} {su}")
    } else if !name.is_empty() {
        name
    } else {
        su.to_string()
    };
    super::common::trunc_chars(&title, 120)
}
