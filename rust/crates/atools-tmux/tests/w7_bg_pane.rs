use atools_tmux::pane::{
    approval_overlay_live, extract_pane_answer, get_pane_adapter, goose_initial_prompt_ready,
    goose_tui_idle_composer, pane_looks_idle_at_followup, question_overlay_live, GrokPaneAdapter,
};
use atools_tmux::{live_reply_route, LiveReplyRoute};

const SKIPPED_ASK: &str = "\
goose is ready
extensions ready
AskQuestion Env (1)
Pick:
[ ] Dev
[ ] Prod

Using Dev.
Cost: $0.01
>
Enter to send
";

#[test]
fn bg36_initial_prompt_requires_extensions_ready() {
    let bare = "__( O)>\ngoose is ready\n> Enter to send · Ctrl+J newline\n";
    assert!(goose_tui_idle_composer(bare));
    assert!(!goose_initial_prompt_ready(bare));
    let ready = "goose is ready\nextensions ready\n>\nenter to send\n";
    assert!(goose_initial_prompt_ready(ready));
}

#[test]
fn bg40_skipped_ask_and_approval_dismissal() {
    assert!(!question_overlay_live(SKIPPED_ASK));
    assert!(goose_tui_idle_composer(SKIPPED_ASK));
    assert!(pane_looks_idle_at_followup(SKIPPED_ASK, "goose"));

    let unanswered = "\
AskQuestion Env (1)
Pick:
[ ] Dev
[ ] Prod
";
    assert!(question_overlay_live(unanswered));

    let prose_followup = "\
As a follow-up, see the notes.
> quoted plan
Allow this command?
allow (y) reject (n)
";
    assert!(approval_overlay_live(prose_followup));
    assert!(!pane_looks_idle_at_followup(prose_followup, "cursor"));

    let dismissed = "\
Allow this command?
allow (y) reject (n)
→ Add a follow-up
";
    assert!(!approval_overlay_live(dismissed));

    assert!(!approval_overlay_live("Section 3 needs review\n"));
}

#[test]
fn bg09_routes_goose_inference_and_explicit_grok() {
    let goose = "__( O)>\nCost: $0.01\n>\n";
    assert_eq!(live_reply_route(None, goose), LiveReplyRoute::Goose);
    assert_eq!(live_reply_route(Some(""), goose), LiveReplyRoute::Goose);
    assert_eq!(
        live_reply_route(Some("cursor"), goose),
        LiveReplyRoute::Cursor
    );
    assert_eq!(live_reply_route(Some("grok-cli"), "idle"), LiveReplyRoute::Grok);
    assert_eq!(
        live_reply_route(Some("goose"), "plain cursor pane"),
        LiveReplyRoute::Goose
    );
    assert_eq!(get_pane_adapter("grok", "").name(), "grok");
}

#[test]
fn grok_2015_and_2021_pane_parse() {
    let idle = "\
The port landed  3:49 PM
│ ❯ │
│ grok 4.7 · 12% ctx · shift+tab:mode │
╭ grok build ╮
";
    assert!(GrokPaneAdapter.is_idle(idle));
    assert!(pane_looks_idle_at_followup(idle, "grok"));
    assert_eq!(
        extract_pane_answer(idle, "", &[], "grok"),
        "The port landed"
    );

    let radio = "\
[unified]
Yes, proceed
No, reject (type to add feedback)
tab:next option
";
    assert!(approval_overlay_live(radio));
    assert!(!GrokPaneAdapter.is_idle(radio));
    assert!(!pane_looks_idle_at_followup(radio, "grok"));

    let busy = "\
│ ❯ │
thinking about the patch
";
    assert!(!GrokPaneAdapter.is_idle(busy));
}
