//! Interactive tier assignment menu.

use std::collections::BTreeMap;
use std::io::{self, BufRead, Write};

use crate::config::{load_tier_config, normalize_tier, save_tier_config};
use crate::discovery::{categorize_model, fetch_available_models, VENDOR_ORDER};
use crate::io_util::writeln_stdout;

pub fn render_menu(models: &[String], tier_config: &BTreeMap<String, String>) -> (String, BTreeMap<String, String>) {
    let mut grouped: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for (vendor, _) in VENDOR_ORDER {
        grouped.insert(vendor, Vec::new());
    }
    for m in models {
        let fam = categorize_model(m);
        grouped.entry(fam).or_default().push(m);
    }
    let mut text = String::new();
    text.push_str("\n======================================================================\n");
    text.push_str("  AVAILABLE CURSOR MODELS (GROUPED BY VENDOR)\n");
    text.push_str("======================================================================\n");
    let mut number_to_model = BTreeMap::new();
    let mut idx = 1usize;
    for (vendor, _) in VENDOR_ORDER {
        let members = grouped.get(vendor).cloned().unwrap_or_default();
        if members.is_empty() {
            continue;
        }
        text.push('\n');
        text.push_str(&format!("--- {vendor} ---\n"));
        for m in members {
            number_to_model.insert(idx.to_string(), m.to_string());
            text.push_str(&format!("  [{idx:2}] {m}\n"));
            idx += 1;
        }
    }
    text.push_str("\n----------------------------------------------------------------------\n");
    text.push_str("Current Active Tiers:\n");
    for t in ["cheap", "balanced", "smart"] {
        let model = tier_config.get(t).map(|s| s.as_str()).unwrap_or("auto");
        text.push_str(&format!("  [a{t:<8}] -> {model:<28}\n"));
    }
    text.push_str("======================================================================\n");
    (text, number_to_model)
}

pub fn menu_from(reader: &mut dyn BufRead, models: &[String]) -> i32 {
    let mut tier_config = load_tier_config(None);
    loop {
        let (text, number_to_model) = render_menu(models, &tier_config);
        let _ = writeln_stdout(text.trim_end());
        let _ = write!(io::stdout().lock(), "👉 Enter tier to edit (a[c]heap / a[b]alanced / a[s]mart, or 'q' to exit): ");
        let _ = io::stdout().lock().flush();
        let mut line = String::new();
        if reader.read_line(&mut line).unwrap_or(0) == 0 {
            let _ = writeln_stdout("\nExiting.");
            return 0;
        }
        let tier_raw = line.trim().to_ascii_lowercase();
        if matches!(tier_raw.as_str(), "q" | "quit" | "exit" | "") {
            let _ = writeln_stdout("Configuration saved.");
            return 0;
        }
        let Some(tier_choice) = normalize_tier(&tier_raw) else {
            let _ = writeln_stdout("⚠ Invalid tier. Choose 'c' (acheap), 'b' (abalanced), or 's' (asmart).");
            continue;
        };
        let _ = write!(
            io::stdout().lock(),
            "👉 Enter model number for 'a{tier_choice}' [1..{}]: ",
            number_to_model.len()
        );
        let _ = io::stdout().lock().flush();
        line.clear();
        if reader.read_line(&mut line).unwrap_or(0) == 0 {
            let _ = writeln_stdout("\nExiting.");
            return 0;
        }
        let model_pick = line.trim();
        if let Some(selected) = number_to_model.get(model_pick) {
            tier_config.insert(tier_choice.to_string(), selected.clone());
            let _ = save_tier_config(&tier_config, None);
            let _ = writeln_stdout(&format!("✓ Tier 'a{tier_choice}' updated to -> {selected}"));
        } else {
            let _ = writeln_stdout(&format!("⚠️ Invalid model selection: '{model_pick}'"));
        }
    }
}

pub fn display_interactive_menu() -> i32 {
    let models = fetch_available_models();
    let stdin = io::stdin();
    let mut lock = stdin.lock();
    menu_from(&mut lock, &models)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn groups_models_and_rejects_bad_pick() {
        let tiers = BTreeMap::from([
            ("cheap".into(), "auto".into()),
            ("balanced".into(), "gpt-4o".into()),
            ("smart".into(), "grok-4.7".into()),
        ]);
        let models = vec!["gpt-4o".into(), "grok-4.7".into(), "mystery".into()];
        let (text, map) = render_menu(&models, &tiers);
        assert!(text.contains("--- OPENAI ---"));
        assert!(text.contains("--- CURSOR & XAI ---"));
        assert!(text.contains("--- OTHER ---"));
        assert_eq!(map.get("1").map(String::as_str), Some("gpt-4o"));
        let mut input = Cursor::new(b"nope\nq\n");
        // menu_from also calls load_tier_config; that is fine with defaults.
        let code = menu_from(&mut input, &models);
        assert_eq!(code, 0);
    }
}
