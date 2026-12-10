use serde_json::{json, Value};

use crate::hooks;
use crate::jsonutil::py_str;

fn default_modes() -> Value {
    json!({
        "zero": {"label": "🆓 zero mode", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
        "pennies": {"label": "🪙 pennies mode", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
        "drink": {"label": "🥤 drink mode", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
        "lunch": {"label": "🌮 lunch mode", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
        "expert": {"label": "🎓 expert mode", "engine": "", "model": "", "description": "Manual engine & tier selection"}
    })
}

pub fn format_general_readme_card() -> String {
    [
        "#General Guide 🧭",
        "──────",
        "- **📚 readme**:",
        "How fleet works simply.",
        "",
        "- **⚙️ options**:",
        "Fleet control and actions.",
        "",
        "- **📋 sessions**:",
        "Browse and resume sessions (or `/sessions`).",
        "",
        "- **⚡ start**:",
        "Opens a new topic and runs a session for agent communication (or run `/cheap`, `/balanced`, `/smart <prompt>`).",
    ]
    .join("\n")
}

pub fn format_general_wiki_card() -> String {
    [
        "Topics 🗂️",
        "Each forum topic represents one agent session; reply inside it to send live follow-ups or auto-resume.",
        "──────",
        "- ⚡️ created:",
        "session just launched.",
        "",
        "- ☕️ vibing:",
        "agent is working.",
        "",
        "- ✅ ready:",
        "turn complete, awaiting follow-up.",
        "",
        "- 🏁 Finished:",
        "session exited cleanly.",
        "",
        "- ⭐️ starred:",
        "preserves from timed hijack & removals.",
        "",
        "- 🏴‍☠️ Hijacked:",
        "session stopped by watchdog timeout.",
        "",
        "- 🧹 Removed:",
        "auto-removed after an inactive period.",
        "",
        "- ‼️ Killed:",
        "manually terminated session.",
        "",
        "- 📣 Reopened:",
        "resumed from history or a removal.",
        "",
        "- 🪪 Approvals:",
        "waiting for your confirmation.",
        "",
        "- ❗️ errors:",
        "engine or API errors.",
    ]
    .join("\n")
}

pub fn format_general_engines_card() -> String {
    [
        "🛠️ Engines",
        "Choose which agent runtime executes your session.",
        "──────",
        "- ➤ Cursor:",
        "native Cursor agent CLI with fast code editing and free-tier `auto` routing.",
        "",
        "- 🦆 Goose:",
        "flexible open-source agent runtime supporting NVIDIA, Google Gemini, and OpenRouter models.",
    ]
    .join("\n")
}

pub fn format_general_tiers_card() -> String {
    [
        "Tiers 🤖",
        "Tiers map your prompt to the configured model for speed, cost, and reasoning depth.",
        "──────",
        "- ✨ auto:",
        "lets the engine pick the best available default model automatically.",
        "",
        "- 🏷 cheap:",
        "fastest, lowest-cost model for quick questions and routine tasks.",
        "",
        "- 🎯 balanced:",
        "everyday coding and analysis with solid reasoning.",
        "",
        "- 💡 smart:",
        "highest-capability model for complex architecture and debugging.",
    ]
    .join("\n")
}

pub fn format_general_sessions_guide_card() -> String {
    [
        "Sessions 📋",
        "Tap a number to open — or `/sessions label`",
        "──────",
        "- 📜 Inactive sessions:",
        "completed or stopped sessions from history; tap a number to resume.",
        "",
        "- 🟢 Active sessions:",
        "currently running top-level sessions; tap a number to jump into their topic.",
        "",
        "- 🧩 Subsessions:",
        "active worker subsessions (`-L2`), hidden by default until you manually attach.",
    ]
    .join("\n")
}

pub fn format_general_modes_card() -> String {
    let modes = hooks::load_modes_config()
        .filter(|v| v.as_object().is_some())
        .unwrap_or_else(default_modes);
    let obj = modes.as_object();
    let mut lines = vec![
        "Modes 🎨".to_string(),
        "Modes pair a budget level with a concrete engine and model.".to_string(),
        "──────".to_string(),
    ];
    for key in ["zero", "pennies", "drink", "lunch", "expert"] {
        let Some(m) = obj.and_then(|o| o.get(key)).and_then(|v| v.as_object()) else {
            continue;
        };
        let lbl = m.get("label").map(py_str).filter(|s| !s.is_empty()).unwrap_or_else(|| key.to_string());
        let eng = m.get("engine").map(py_str).unwrap_or_default();
        let eng = eng.trim().to_string();
        let model = m.get("model").map(py_str).unwrap_or_default();
        let model = model.trim().to_string();
        let desc = m.get("description").map(py_str).unwrap_or_default();
        let desc = desc.trim().to_string();
        let detail = if !eng.is_empty() && !model.is_empty() {
            format!("`{eng}/{model}`")
        } else {
            "manual engine & tier".to_string()
        };
        let mut line = format!("- {lbl}: {detail}");
        if !desc.is_empty() {
            line.push_str(" — ");
            line.push_str(&desc);
        }
        lines.push(line);
    }
    lines.join("\n")
}

pub fn format_general_expert_card() -> String {
    [
        "Expert 🎓",
        "Start sessions manually via the wizard or slash-command parser.",
        "──────",
        "- 🧙 Wizard (`⚡ start` → `🎓 expert mode`):",
        "pick **engine** → **tier** → send a custom **label** (or tap `⏭️ skip`), then enter your prompt inside the new topic.",
        "",
        "- ⌨️ Slash parser (`/cheap`, `/balanced`, `/smart` or `/acheap`, `/abalanced`, `/asmart`):",
        "parses shell-style args and auto-normalizes mobile smart quotes (`“…”`) and em-dashes (`—label` → `--label`).",
        "",
        "- 🚩 Launch flags:",
        "  • `--label <name>` (or `--name`): custom topic/session label",
        "  • `--engine <cursor|goose>`: override default engine",
        "  • `--model <id>`: pin a specific model",
        "",
        "- 💡 Example:",
        "`/acheap --label api-fix --engine goose \"check auth middleware\"`",
    ]
    .join("\n")
}

pub fn format_general_options_card() -> String {
    [
        "Options ⚙️",
        "Manage `#General` and clean up forum topics across your fleet.",
        "──────",
        "- 🧽 clear General:",
        "clears tracked messages here and reposts the Guide.",
        "",
        "- 🧹 remove inactive topics:",
        "removes unstarred topics (ready or finished).",
        "",
        "- 🗑 remove all topics:",
        "removes every session topic in this group.",
    ]
    .join("\n")
}
