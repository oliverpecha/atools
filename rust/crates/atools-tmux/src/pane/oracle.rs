//! Snapshots checked against the Python pane reference.

use super::*;

fn check(pane: &str, engine: &str, idle: bool, draft: &str, inject: bool, answer: &str) {
    assert_eq!(pane_looks_idle_at_followup(pane, engine), idle, "{engine} idle");
    assert_eq!(composer_draft_from_pane(pane), draft, "{engine} draft");
    assert_eq!(composer_ready_for_inject(pane, engine), inject, "{engine} inject");
    assert_eq!(extract_pane_answer(pane, "", &[], engine), answer, "{engine} answer");
}

#[test]
fn python_oracle_goose_and_cursor_surfaces() {
    let goose_ready = "\
goose is ready
loading extensions
extensions ready
>
enter to send
";
    assert!(goose_tui_idle_composer(goose_ready));
    assert!(goose_initial_prompt_ready(goose_ready));
    check(
        goose_ready,
        "goose",
        true,
        "enter to send",
        true,
        "extensions ready",
    );
    check(
        goose_ready,
        "cursor",
        true,
        "enter to send",
        true,
        "goose is ready\nloading extensions\nextensions ready",
    );

    let loading_after = "\
goose is ready
extensions ready
loading extensions
>
enter to send
";
    assert!(goose_tui_idle_composer(loading_after));
    assert!(!goose_initial_prompt_ready(loading_after));

    let goose_exit = "\
goose is ready
extensions ready
>
press ctrl+c again to exit
";
    assert!(!goose_tui_idle_composer(goose_exit));
    check(
        goose_exit,
        "cursor",
        true,
        "press ctrl+c again to exit",
        false,
        "goose is ready\nextensions ready\n>\npress ctrl+c again to exit",
    );
    check(
        goose_exit,
        "goose",
        true,
        "press ctrl+c again to exit",
        false,
        "extensions ready\n>\npress ctrl+c again to exit",
    );

    let cost = "answer text\nCost: $0.01\n⏱ 2s\n>\n";
    assert!(composer_ready_for_steer(cost));
    check(cost, "goose", true, "", true, "answer text");

    let submitted = "Cost: $0.01\n> Continue the task\n";
    check(submitted, "goose", false, "Continue the task", false, "");
    check(submitted, "cursor", true, "Continue the task", false, "");

    let follow = "The answer is 42.\n\n→ Add a follow-up\n";
    assert!(composer_ready_for_steer(follow));
    check(follow, "cursor", true, "", true, "The answer is 42.");

    let busy = "Running 2\n→ Add a follow-up\n";
    assert!(composer_ready_for_steer(busy));
    assert!(hud_looks_busy(busy));
    check(busy, "cursor", false, "", false, "Running 2");

    let approval = "$ rm -rf /tmp/demo\nRun this command?\nallow (y)  reject (n)\n";
    assert!(approval_overlay_live(approval));
    assert!(!pane_approval_rejected(approval));
    check(
        approval,
        "cursor",
        false,
        "",
        false,
        "Run this command?\nallow (y)  reject (n)",
    );

    let progress = "claude · 40% · 2 files edited Auto-review on\n";
    assert_eq!(pane_progress_line(progress), "claude · 40% · 2 files edited");
    check(progress, "cursor", true, "", true, "");
    check(
        progress,
        "goose",
        true,
        "",
        true,
        "claude · 40% · 2 files edited Auto-review on",
    );

    let interrupt = "thinking about it\nctrl+c to interrupt\n>\n";
    assert!(hud_looks_busy(interrupt));
    assert!(composer_ready_for_steer(interrupt));
    check(interrupt, "cursor", false, "", false, "thinking about it");
    check(
        interrupt,
        "goose",
        false,
        "",
        false,
        "thinking about it\nctrl+c to interrupt",
    );

    let trace = "Read src/main.rs\n      fn main() {}\nhello\n";
    assert_eq!(
        pane_chrome_excerpt(trace, 900),
        "Read src/main.rs\n      fn main() {}"
    );
    check(trace, "cursor", false, "", false, "fn main() {}\nhello");
}
