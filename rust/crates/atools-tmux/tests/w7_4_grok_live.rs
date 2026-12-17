//! Boxed Grok composer follow-up guard and visible thinking blocks.

use atools_tmux::pane::{
    grok_composer_accepts_followup, grok_composer_draft, grok_visible_thoughts, pane_looks_idle_at_followup,
    parse_grok_question, GrokVisibleThought,
};

#[test]
fn boxed_composer_followup_guard() {
    let busy_empty = "\
⠋ Still working
│ ❯ │
";
    assert!(!pane_looks_idle_at_followup(busy_empty, "grok"));
    assert_eq!(grok_composer_draft(busy_empty).as_deref(), Some(""));
    assert!(grok_composer_accepts_followup(busy_empty));

    let drafted = "\
│ ❯ fix the bug │
";
    assert_eq!(grok_composer_draft(drafted).as_deref(), Some("fix the bug"));
    assert!(!grok_composer_accepts_followup(drafted));

    let approval = "\
│ ❯ │
Run this command?
allow (y)  reject (n)
";
    assert!(!grok_composer_accepts_followup(approval));

    let question = "\
│ ❯ │
AskQuestion Env (1)
Pick:
[ ] Dev
[ ] Prod
";
    assert!(parse_grok_question(question).is_some());
    assert!(!grok_composer_accepts_followup(question));
    assert!(!grok_composer_accepts_followup(""));
    assert!(!grok_composer_accepts_followup("plain prose\n"));
}

#[test]
fn visible_thoughts_open_closed_and_collapsed() {
    let open = "\
Thinking...
consider the patch
│ ❯ │
";
    assert_eq!(
        grok_visible_thoughts(open),
        vec![GrokVisibleThought {
            text: "consider the patch".into(),
            closed: false,
            collapsed: false,
        }]
    );

    let closed = "\
Thinking...
consider the patch
Worked for 2s
The answer is ready
│ ❯ │
";
    assert_eq!(
        grok_visible_thoughts(closed),
        vec![GrokVisibleThought {
            text: "consider the patch".into(),
            closed: true,
            collapsed: false,
        }]
    );

    let collapsed = "\
◆ Thought for 3s
The answer is ready
│ ❯ │
";
    assert_eq!(
        grok_visible_thoughts(collapsed),
        vec![GrokVisibleThought {
            text: String::new(),
            closed: true,
            collapsed: true,
        }]
    );
}
