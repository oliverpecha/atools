#![cfg(test)]

use super::*;
use serde_json::json;

fn goose_ready_pane() -> String {
    "\
goose is ready
loading extensions
extensions ready
>
enter to send
"
    .to_string()
}

#[test]
fn goose_idle_composer_and_initial_prompt() {
    let pane = goose_ready_pane();
    assert!(goose_tui_idle_composer(&pane));
    assert!(goose_initial_prompt_ready(&pane));
    assert!(composer_ready_for_inject(&pane, "goose"));
    assert!(pane_looks_idle_at_followup(&pane, "goose"));
}

#[test]
fn goose_initial_ready_when_markers_are_split_by_ansi_or_cr() {
    let pane = "goose is ready\rloading extensions\r\u{1b}[32mextensions\u{1b}[0m ready\r>\r";
    assert!(goose_tui_idle_composer(pane));
    assert!(goose_initial_prompt_ready(pane));
    let after = "\
  goose is ready
  ⏳ loading extensions in background...
  ✓ extensions ready
> Enter to send · Ctrl+J newline
";
    assert!(goose_initial_prompt_ready(after));
    assert!(goose_tui_idle_composer(after));
}

#[test]
fn goose_initial_ready_on_idle_composer_without_extension_banner() {
    let pane = "goose is ready\n>\nEnter to send · Ctrl+J newline\n";
    assert!(goose_tui_idle_composer(pane));
    assert!(goose_initial_prompt_ready(pane));
    let loading = "\
goose is ready
⏳ loading extensions in background...
> Enter to send · Ctrl+J newline
";
    assert!(goose_tui_idle_composer(loading));
    assert!(!goose_initial_prompt_ready(loading));
}

#[test]
fn goose_initial_false_when_extensions_still_loading() {
    let pane = "\
goose is ready
extensions ready
loading extensions
>
enter to send
";
    assert!(goose_tui_idle_composer(pane));
    assert!(!goose_initial_prompt_ready(pane));
}

#[test]
fn goose_idle_false_on_exit_or_closed_or_empty() {
    assert!(!goose_tui_idle_composer(""));
    assert!(!goose_initial_prompt_ready(""));
    let exiting = "goose is ready\nextensions ready\n>\npress ctrl+c again to exit\n";
    assert!(!goose_tui_idle_composer(exiting));
    let closed = "session closed\ngoose is ready\n>\n";
    assert!(!goose_tui_idle_composer(closed));
    assert!(!goose_tui_idle_composer("extensions ready\nworking on it\n"));
}

#[test]
fn cursor_idle_followup_and_draft() {
    let pane = "\
The answer is 42.

→ Add a follow-up
";
    assert!(pane_looks_idle_at_followup(pane, "cursor"));
    assert!(composer_ready_for_inject(pane, "cursor"));
    assert_eq!(composer_draft_from_pane(pane), "");
    let drafted = "→ hello world\n";
    assert_eq!(composer_draft_from_pane(drafted), "hello world");
    assert!(!composer_ready_for_inject(drafted, "cursor"));
}

#[test]
fn approval_overlay_blocks_idle_and_steer() {
    let pane = "\
$ rm -rf /tmp/demo
Run this command?
allow (y)  reject (n)
";
    assert!(approval_overlay_live(pane));
    assert!(pane_needs_approval(pane));
    assert!(!pane_looks_idle_at_followup(pane, "cursor"));
    assert!(!composer_ready_for_inject(pane, "cursor"));
    assert!(!composer_ready_for_steer(pane));
    assert!(approval_snippet(pane).to_lowercase().contains("run this command"));
}

#[test]
fn rejected_approval_is_not_live() {
    let pane = "\
Run this command?
user rejected this command
";
    assert!(!approval_overlay_live(pane));
    assert!(pane_approval_rejected(pane));
}

#[test]
fn hud_busy_spinner_and_running_count() {
    assert!(hud_looks_busy("Reading 3 files"));
    assert!(hud_looks_busy("please wait ⠋"));
    assert!(!hud_looks_busy("all done"));
    assert!(followups_panel_open("┌─ follow-ups\nenter steer"));
}

#[test]
fn parse_boxed_question_and_dump() {
    let boxed = "\
┌ box
│ Fruit
│ Question 1 of 1
│ Which fruit?
│ › [ ] Apple
│ [x] Pear
│ ↑/↓ option Space select
└
";
    let parsed = parse_cursor_question(boxed).expect("boxed");
    assert_eq!(parsed.title, "Fruit");
    assert_eq!(parsed.prompt, "Which fruit?");
    assert_eq!(parsed.question_index, Some(1));
    assert_eq!(parsed.question_count, Some(1));
    assert_eq!(parsed.live_form, Some(true));
    assert!(parsed.options[0].focused);
    assert!(!parsed.options[0].selected);
    assert!(parsed.options[1].selected);
    assert!(question_overlay_live(boxed));
    let card = format_question_telegram(&parsed);
    assert_eq!(card.header, "❓ Fruit");
    assert!(card.body.contains("1. Apple"));
    assert!(card.body.contains("2. Pear"));

    let dump = "\
AskQuestion Pick a fruit (2)
Which one?
[ ] Apple
[x] Pear
";
    let dumped = parse_cursor_question(dump).expect("dump");
    assert_eq!(dumped.title, "Pick a fruit");
    assert_eq!(dumped.live_form, Some(false));
    assert!(!question_overlay_live(dump));
    assert!(question_snippet(dump).starts_with("❓"));
}

#[test]
fn question_inject_target_and_keyboard() {
    let parsed = parse_cursor_question(
        "\
AskQuestion Choose
[ ] Alpha
[ ] Other
",
    )
    .expect("q");
    let by_label = resolve_question_inject_target(&parsed, "alpha");
    assert_eq!(by_label.idx, 0);
    assert!(by_label.free.is_empty());
    let by_index = resolve_question_inject_target(&parsed, "1");
    assert_eq!(by_index.idx, 0);
    let other = resolve_question_inject_target(&parsed, "custom text");
    assert_eq!(other.idx, 1);
    assert_eq!(other.free, "custom text");
    let rows = build_question_keyboard("sess", &parsed.options);
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0][0].text, "1. Alpha");
    assert_eq!(rows[0][0].callback_data, "qst:0:sess");
    let keys = build_approval_keyboard("sess", "");
    assert_eq!(keys[0][0].callback_data, "appr:y:sess");
    assert!(keys[1][0].callback_data.contains(":-"));
    assert!(!question_stable_key(&parsed).is_empty());
}

#[test]
fn askquestion_tool_payload() {
    let payload = json!({
        "toolName": "AskQuestion",
        "arguments": {
            "title": "Ship",
            "questions": [{
                "prompt": "1. When?",
                "options": [{"label": "Now"}, {"id": "later"}]
            }]
        }
    });
    let parsed = parse_askquestion_tool_input(&payload).expect("payload");
    assert_eq!(parsed.title, "Ship");
    assert_eq!(parsed.options.len(), 2);
    assert_eq!(parsed.options[1].label, "later");
    let block = json!({"name": "AskQuestion", "input": {"options": ["Red"], "prompt": "Color"}});
    let from_block = askquestion_payload_from_tool_block(&block).expect("block");
    assert_eq!(from_block.options[0].label, "Red");
    assert!(parse_askquestion_tool_input(&json!("nope")).is_none());
}

#[test]
fn extract_answer_drops_footer_and_chrome() {
    let pane = "\
Read, edited 2 files
The port is complete.

→ Add a follow-up
ctrl+c to stop
";
    assert_eq!(
        extract_pane_answer(pane, "", &[], "cursor"),
        "The port is complete."
    );
    let err_pane = "\
→ fix the bug
Error: model unavailable for this account
Please retry if you think this is wrong
>
";
    let err = extract_pane_error(err_pane, "fix the bug", "cursor");
    assert!(err.contains("Engine / API Error"));
    assert!(err.contains("model unavailable"));
    assert!(!is_retryable_rate_limit_error("add more credits"));
    assert!(is_retryable_rate_limit_error("temporarily rate-limited 429"));
    assert_eq!(
        rate_limit_backoff_schedule(),
        &[15.0, 30.0, 60.0, 120.0, 180.0]
    );
}

#[test]
fn adapter_dispatch_and_progress_excerpt() {
    assert_eq!(get_pane_adapter("Cursor-Agent", "").name(), "cursor");
    assert_eq!(get_pane_adapter("goose", "").name(), "goose");
    assert_eq!(get_pane_adapter("other", "").name(), "generic");
    assert_eq!(get_pane_adapter("", "Add a follow-up").name(), "cursor");
    assert_eq!(get_pane_adapter("", "goose is ready").name(), "goose");
    let progress = "claude · 40% · 2 files edited Auto-review on\n";
    assert!(pane_progress_line(progress).contains("40%"));
    assert!(!pane_progress_line(progress).to_lowercase().contains("auto-review"));
    let trace = "\
Read src/main.rs
      fn main() {}
hello
";
    let excerpt = pane_chrome_excerpt(trace, 900);
    assert!(excerpt.contains("Read src/main.rs"));
    assert!(excerpt.contains("fn main"));
    assert!(!excerpt.contains("hello"));
}

#[test]
fn steer_ready_while_turn_running() {
    let pane = "\
Running 2
→ Add a follow-up
";
    assert!(composer_ready_for_steer(pane));
    assert!(!composer_ready_for_inject(pane, "cursor"));
}

#[test]
fn pane_error_variants_roundtrip() {
    let err = PaneError::ambiguous("two overlays");
    assert_eq!(err.to_string(), "two overlays");
    assert_eq!(PaneError::contract("bad").to_string(), "bad");
}
