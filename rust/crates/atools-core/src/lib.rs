//! Wave 0 core utilities mirroring `src/core/{config,docs,duration,labels,terminal}.py`.

pub mod config;
pub mod docs;
pub mod duration;
pub mod labels;
pub mod sessions_root;
pub mod terminal;

pub use config::get_cursor_home;
pub use sessions_root::{
    ensure_dir_0700, ensure_three_root_layout, resolve_config_dir, resolve_log_dir,
    resolve_sessions_root, resolve_state_dir, state_pods_dir, state_sessions_dir, state_subdir,
};

use regex::Regex;
use textwrap::{Options, WrapAlgorithm};
use unicode_width::UnicodeWidthStr;

pub fn crate_ready() -> bool {
    let re = Regex::new(r"^ok$").expect("valid regex");
    let wrapped = textwrap::fill("ok", Options::new(8).wrap_algorithm(WrapAlgorithm::FirstFit));
    re.is_match(&wrapped) && UnicodeWidthStr::width(wrapped.as_str()) == 2
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde::Deserialize;

    #[derive(Deserialize)]
    struct SmokeCase {
        ok: bool,
    }

    #[test]
    fn scaffold_smoke() {
        let parsed: SmokeCase = serde_json::from_str(r#"{"ok":true}"#).expect("json");
        let _ = std::any::type_name::<trycmd::TestCases>();
        assert!(parsed.ok && crate_ready());
    }
}
