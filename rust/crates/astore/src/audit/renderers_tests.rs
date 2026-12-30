    use super::{format_session_markdown, format_tool_markdown, opening_turns_banner, slice_last_user_turns, turn_accounting};
    use crate::audit::{AuditMeta, DialogueEntry, SessionAudit};
    use serde_json::json;

    fn entry(role: &str, text: &str) -> DialogueEntry {
        DialogueEntry {
            role: role.to_string(),
            text: text.to_string(),
            tool_name: String::new(),
            tool_args: json!(null),
        }
    }

    fn sample() -> SessionAudit {
        let mut tool = entry("TOOL", "");
        tool.tool_name = "Shell".into();
        tool.tool_args = json!({"command": "echo ok", "description": "probe"});
        SessionAudit {
            meta: AuditMeta {
                model: "auto".into(),
                title: "Wave 5".into(),
                duration: "2m".into(),
                created_ms: None,
                updated_ms: None,
                created_utc: "Wed, Dec 09, 2026 · 18:00 UTC".into(),
                updated_utc: "Wed, Dec 09, 2026 · 18:02 UTC".into(),
                cwd: "/work/asessions".into(),
                approval_mode: String::new(),
            },
            full_id: "abc123def456".into(),
            label: "wave5-fix".into(),
            total_db_messages: 4,
            dialogue: vec![
                entry("USER", "briefly inform the user about the task result and stop"),
                entry("USER", "Show the summary"),
                entry("AGENT", "Summary ready."),
                tool,
            ],
            user_turns: 2,
            agent_turns: 1,
            tool_calls: 1,
            dialogue_chars: 40,
            total_in: 100,
            cum_cached: 80,
            cum_fresh: 20,
            cum_out: 10,
            total_tokens: 110,
            cache_pct: 80.0,
            realized_cost: 1.25,
            uncached_cost: 2.5,
            blended: 0.5,
            plan_pct: 6.25,
        }
    }

    #[test]
    fn summary_depth_and_markdown_rendering() {
        let audit = sample();
        assert_eq!(
            turn_accounting(audit.user_turns, audit.agent_turns, audit.tool_calls),
            "2 user turns | 1 agent turns | 1 tool calls"
        );
        let md = format_session_markdown(&audit);
        assert!(md.starts_with("# wave5-fix\n"), "{md}");
        assert!(md.contains("`abc123def456` · auto · 2m"));
        assert!(md.contains("- **Started:** Wed, Dec 09, 2026 · 18:00 UTC"));
        assert!(md.contains("- **Turns:** 2 user · 1 agent · 1 tools"));
        assert!(md.contains("- **Est. cost:** ~$1.25"));
        assert!(md.contains("## ⚡ Harness"));
        assert!(md.contains("## 👤 User"));
        assert!(md.contains("> Show the summary"));
        assert!(md.contains("## ✅ Ready"));
        assert!(md.contains("Summary ready."));
        assert!(md.contains("- **Shell** — probe"));
        assert!(md.contains("echo ok"));
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "a.rs", "contents": "one\ntwo\n"})),
            "- **Write** `a.rs` (+2 lines)"
        );
        assert_eq!(
            format_tool_markdown(
                "StrReplace",
                &json!({"path": "a.rs", "old_string": "one\n", "new_string": "one\ntwo"})
            ),
            "- **Edit** `a.rs` (+2 −1)"
        );
        assert_eq!(
            format_tool_markdown("Read", &json!({"path": "a.rs", "start_line": 3, "end_line": 9})),
            "- **Read** `a.rs` (lines 3-9)"
        );
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "empty.rs", "contents": ""})),
            "- **Write** `empty.rs`"
        );
        assert_eq!(super::py_line_count(""), 0);
        assert_eq!(super::py_line_count("\n"), 1);
        assert_eq!(super::py_line_count("one\ntwo\n"), 2);
        assert_eq!(super::py_line_count("one\r\ntwo\r\n"), 2);
        assert_eq!(super::py_line_count("only\r"), 1);
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "a.rs", "contents": "one\r\ntwo\r\n"})),
            "- **Write** `a.rs` (+2 lines)"
        );
        assert_eq!(
            format_tool_markdown("StrReplace", &json!({"path": "a.rs", "old_string": "", "new_string": "one\r\n"})),
            "- **Edit** `a.rs` (+1 −0)"
        );

        let (shown, n, total) = slice_last_user_turns(&audit.dialogue, Some(1));
        assert_eq!((n, total), (1, 2));
        assert_eq!(shown[0].text, "Show the summary");
        assert!(!shown.iter().any(|item| item.text.contains("task result")));
        assert_eq!(opening_turns_banner(n, total, false), "Showing last 1 of 2 user turns.");
        assert_eq!(opening_turns_banner(2, 2, false), "Showing all 2 user turns.");
        assert_eq!(opening_turns_banner(1, 2, true), "Opening last 1 of 2 user turns.");
        assert_eq!(opening_turns_banner(0, 0, false), "Showing 0 of 0 user turns.");
    }
