//! Push channels (Bark, Telegram, ntfy) configured from the environment or arouter config.

use std::env;
use std::process::Command;

use serde_json::Value;

use crate::config::load_config;
use crate::io_util::{writeln_stderr, writeln_stdout};

#[derive(Clone, Debug, Default)]
pub struct Channels {
    pub bark_url: Option<String>,
    pub tg_token: Option<String>,
    pub tg_chat: Option<String>,
    pub push_url: Option<String>,
}

fn nonempty(v: Option<String>) -> Option<String> {
    v.filter(|s| !s.trim().is_empty())
}

pub fn channels_from_env() -> Channels {
    let cfg = load_config();
    let notify = cfg.get("notify");
    let cfg_str = |key: &str| -> Option<String> {
        notify.and_then(|n| n.get(key)).and_then(|v| match v {
            Value::String(s) => Some(s.clone()),
            Value::Object(o) => o.get("url").and_then(|u| u.as_str()).map(|s| s.to_string()),
            _ => None,
        })
    };
    let tg = notify.and_then(|n| n.get("telegram"));
    Channels {
        bark_url: nonempty(env::var("ATOOLS_BARK_URL").ok()).or_else(|| cfg_str("bark")),
        tg_token: nonempty(env::var("ATOOLS_TG_BOT_TOKEN").ok()).or_else(|| {
            tg.and_then(|t| t.get("bot_token")).and_then(|v| v.as_str()).map(|s| s.to_string())
        }),
        tg_chat: nonempty(env::var("ATOOLS_TG_CHAT_ID").ok()).or_else(|| {
            tg.and_then(|t| t.get("chat_id")).and_then(|v| v.as_str()).map(|s| s.to_string())
        }),
        push_url: nonempty(env::var("ATOOLS_NOTIFY_URL").ok()).or_else(|| cfg_str("url")),
    }
}

pub fn configured(ch: &Channels) -> bool {
    ch.bark_url.is_some() || (ch.tg_token.is_some() && ch.tg_chat.is_some()) || ch.push_url.is_some()
}

pub fn http_post(url: &str, body: &str, content_type: &str) -> bool {
    if url.is_empty() {
        return false;
    }
    Command::new("curl")
        .args(["-fsS", "--max-time", "8", "-X", "POST", "-H", &format!("Content-Type: {content_type}"), "--data", body, url])
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false)
}

pub fn send_bark(title: &str, msg: &str) -> bool {
    send_bark_via(&channels_from_env(), title, msg, http_post)
}

pub fn send_push(title: &str, msg: &str) -> bool {
    send_push_via(&channels_from_env(), title, msg, http_post)
}

pub fn send_telegram(session: &str, tier: &str, msg: &str) -> bool {
    send_telegram_via(&channels_from_env(), session, tier, msg, http_post)
}

pub fn send_bark_via(ch: &Channels, title: &str, msg: &str, post: impl Fn(&str, &str, &str) -> bool) -> bool {
    let Some(url) = ch.bark_url.as_deref() else {
        return false;
    };
    let body = serde_json::json!({"title": title, "body": msg}).to_string();
    post(url, &body, "application/json")
}

pub fn send_push_via(ch: &Channels, title: &str, msg: &str, post: impl Fn(&str, &str, &str) -> bool) -> bool {
    let Some(url) = ch.push_url.as_deref() else {
        return false;
    };
    post(url, &format!("{title}\n{msg}"), "text/plain")
}

pub fn send_telegram_via(ch: &Channels, session: &str, tier: &str, msg: &str, post: impl Fn(&str, &str, &str) -> bool) -> bool {
    let (Some(token), Some(chat)) = (ch.tg_token.as_deref(), ch.tg_chat.as_deref()) else {
        return false;
    };
    let url = format!("https://api.telegram.org/bot{token}/sendMessage");
    let body = serde_json::json!({
        "chat_id": chat,
        "text": format!("[{tier}] {session}: {msg}")
    })
    .to_string();
    post(&url, &body, "application/json")
}

pub fn cmd_notify(args: &[String]) -> i32 {
    if args.first().map(|s| s.to_ascii_lowercase()).as_deref() != Some("test") {
        let _ = writeln_stderr("Usage: arouter notify test [msg]");
        return 1;
    }
    let msg = if args.len() > 1 {
        args[1..].join(" ")
    } else {
        "notify test".into()
    };
    let title = "arouter notify test";
    let ch = channels_from_env();
    let bark_ok = send_bark_via(&ch, title, &msg, http_post);
    let tg_ok = send_telegram_via(&ch, "notify-test", "-", &msg, http_post);
    let push_ok = send_push_via(&ch, title, &msg, http_post);
    let _ = writeln_stdout(&format!("bark: {}", if bark_ok { "ok" } else { "fail" }));
    let _ = writeln_stdout(&format!("telegram: {}", if tg_ok { "ok" } else { "fail" }));
    let _ = writeln_stdout(&format!("push: {}", if push_ok { "ok" } else { "fail" }));
    if bark_ok || tg_ok || push_ok {
        return 0;
    }
    if !configured(&ch) {
        let _ = writeln_stdout("unconfigured");
        return 0;
    }
    1
}

/// Session-exit notifier invoked as `arouter notify` compatibility is CLI;
/// the runner calls `router.notify <session> <code>`.
pub fn notify_session_exit(session: &str, code: &str) -> i32 {
    if env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return 0;
    }
    let ch = channels_from_env();
    if !configured(&ch) {
        return 0;
    }
    let title = format!("arouter {session}");
    let msg = format!("exit {code}");
    let _ = send_push_via(&ch, &title, &msg, http_post);
    let _ = send_bark_via(&ch, &title, &msg, http_post);
    let _ = send_telegram_via(&ch, session, "-", &msg, http_post);
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Mutex, OnceLock};

    fn posts() -> &'static Mutex<Vec<String>> {
        static P: OnceLock<Mutex<Vec<String>>> = OnceLock::new();
        P.get_or_init(|| Mutex::new(Vec::new()))
    }

    #[test]
    fn unconfigured_channels_fail_closed() {
        let ch = Channels::default();
        assert!(!configured(&ch));
        assert!(!send_bark_via(&ch, "t", "m", |_, _, _| true));
        assert!(!send_telegram_via(&ch, "s", "cheap", "m", |_, _, _| true));
        let ch = Channels {
            bark_url: Some("https://example.test/bark".into()),
            push_url: Some("https://example.test/ntfy".into()),
            tg_token: Some("tok".into()),
            tg_chat: Some("1".into()),
        };
        posts().lock().unwrap().clear();
        let post = |url: &str, body: &str, _ct: &str| {
            posts().lock().unwrap().push(format!("{url}|{body}"));
            true
        };
        assert!(send_bark_via(&ch, "T", "M", post));
        assert!(send_push_via(&ch, "T", "M", post));
        assert!(send_telegram_via(&ch, "sess", "smart", "hi", post));
        assert_eq!(posts().lock().unwrap().len(), 3);
    }
}
