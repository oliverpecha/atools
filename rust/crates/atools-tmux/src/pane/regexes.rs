//! Static pane patterns. Compiled once; never inside a loop.

use regex::Regex;
use std::sync::OnceLock;

pub(crate) struct Res {
    pub activity_summary: Regex,
    pub ansi: Regex,
    pub approval_action: Regex,
    pub approval_codeish: Regex,
    pub approval_reject: Regex,
    pub approval_wait: Regex,
    pub askquestion_header: Regex,
    pub box_bottom: Regex,
    pub box_nav_hint: Regex,
    pub box_option: Regex,
    pub box_question_index: Regex,
    pub box_top: Regex,
    pub braille: Regex,
    pub chrome_drop: Regex,
    pub cursor_bottom: Regex,
    pub followups: Regex,
    pub goose_chrome: Regex,
    pub hard_spend_cap: Regex,
    pub pane_error: Regex,
    pub question_option: Regex,
    pub rate_limit_retryable: Regex,
    pub running_hud: Regex,
    pub tool_boundary: Regex,
    pub tool_trace: Regex,
    pub active_status: Regex,
    pub prompt_lead: Regex,
    pub goose_empty_prompt: Regex,
    pub files_edited: Regex,
    pub percent: Regex,
    pub auto_review_tail: Regex,
    pub deep_indent: Regex,
    pub goose_progress: Regex,
    pub goose_progress_block: Regex,
    pub row_focus_start: Regex,
    pub row_focus_bracket: Regex,
    pub other_option: Regex,
    pub ctrl_c_stop_tail: Regex,
    pub task_count: Regex,
    pub strip_follow_up: Regex,
    pub strip_ctrl_c: Regex,
    pub strip_enter_hint: Regex,
    pub question_num: Regex,
    pub goose_submitted: Regex,
    pub goose_at_prompt: Regex,
    pub only_gt: Regex,
    pub grok_empty_prompt: Regex,
    pub grok_clock: Regex,
}

fn compile(name: &'static str, pat: &'static str) -> Regex {
    let _ = name;
    Regex::new(pat).expect("static pane regex")
}

pub(crate) fn res() -> &'static Res {
    static RE: OnceLock<Res> = OnceLock::new();
    RE.get_or_init(|| Res {
        activity_summary: compile(
            "activity_summary",
            r"(?i)^\s*(?:(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*|…?\s*\d+\s+earlier items hidden.*|…\s*\d+\s+(?:more|hidden|truncated).*)$",
        ),
        ansi: compile(
            "ansi",
            r"\x1b(?:[@-Z\\-_]|\[[0-9?;]*[ -/]*[@-~]|].*?(?:\x07|\x1b\\))",
        ),
        approval_action: compile(
            "approval_action",
            r"(?i)run \(once\)|run outside sandbox \(once\)|allow once|skip & tell the agent|run everything|proceed\s+\(y\)|delete\s+\(y\)|fetch\s+\(y\)|allow search\s+\(y\)|reject & propose changes|approve mode switch|\(y\)\s*run|\(n\)\s*skip|allow\s*\(y\)|always\s*\(tab\)|reject\s*\(n\)|yes\s*\(y\)|\bdeny\b|yes,\s*proceed|no,\s*quit|no,\s*reject|allow \(allow the tool call once\)|always allow|always-approve mode",
        ),
        approval_codeish: compile(
            "approval_codeish",
            r"(?i)^\s*(?:▎|[+\-]{1,3}\s|@@\s|diff --git|index [0-9a-f]+|assert\b|def\s+_|_APPROVAL_|monkeypatch\.|#\s|//\s|\d+:\s)",
        ),
        approval_reject: compile(
            "approval_reject",
            r"(?i)user rejected|rejected by user|rejected this (?:command|tool)",
        ),
        approval_wait: compile(
            "approval_wait",
            r"(?i)waiting for approval|requesting approval|needs your approval|approve this|allow this command|allow this tool|blocked until you approve|approval required|needs review|run this command(?: outside the sandbox)?\?|run this mcp tool\?|allow this web (?:search|fetch)\?|(?:write|read|delete) this file\?|proceed with this edit\?|switch to .* mode\?|sudo authentication required|do you trust the contents of this directory\?|tool approval request|would like to call the above tool,\s*do you allow\?|no,\s*reject\s*\(type to add feedback\)|never allow:|yes,\s*and don't ask again for anything|tab:next option",
        ),
        askquestion_header: compile(
            "askquestion_header",
            r"(?i)^\s*AskQuestion\s+(.+?)(?:\s+\((\d+)\))?\s*$",
        ),
        box_bottom: compile("box_bottom", r"^└"),
        box_nav_hint: compile(
            "box_nav_hint",
            r"(?i)↑/↓\s*option|Space select|Esc to skip|Enter next/submit",
        ),
        box_option: compile("box_option", r"^[›>\s]*\[([ xX])\]\s*(\S.*)$"),
        box_question_index: compile(
            "box_question_index",
            r"(?i)^Question\s+(\d+)\s+of\s+(\d+)\s*$",
        ),
        box_top: compile("box_top", r"^┌"),
        braille: compile("braille", "[\u{2800}-\u{28FF}]"),
        chrome_drop: compile(
            "chrome_drop",
            r"(?i)^\s*(?:Cursor Agent|v\d{4}\.\d+|Tip:|→\s*.*|Auto-review|~/|\d+\s+task|Auto\s*·|[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒⠠⠛⠰]+|▎.*|…\s*truncated.*ctrl\+r.*|…\s*\d+.*hidden.*ctrl\+o.*|(?:Edited|Read|Grepped|Globbed|Searched|Monitored)\s+\S+.*|\$\s+.*)$",
        ),
        cursor_bottom: compile(
            "cursor_bottom",
            r"(?i)^\s*(?:.*\bAuto-review\b.*|.*·\s*\d+(?:\.\d+)?%.*|Auto\s*·.*|~/.*|\d+\s+tasks?\b.*|/commands\b.*|ctrl\+\S+.*)$",
        ),
        followups: compile(
            "followups",
            r"(?i)┌─\s*follow-ups|enter steer|↑ select/edit",
        ),
        goose_chrome: compile(
            "goose_chrome",
            r"(?i)^\s*(?:starting session\b.*|logging to\b.*|working directory:.*|goose is ready.*|G O O S E.*|__\(\s*O\)>.*|loading extension.*|extension\s+\S+\s+loaded.*|Cost:.*|⏱.*|[━╌─]+\s+\d+%.*)$",
        ),
        hard_spend_cap: compile(
            "hard_spend_cap",
            r"(?i)(?:has exceeded its monthly spending cap|go to ai studio|add more credits|insufficient credits|out of credits|credit balance|model unavailable on free)",
        ),
        pane_error: compile(
            "pane_error",
            concat!(
                r"(?i)^(?:error:\s+ran into this error:.*",
                r"|error:\s+model unavailable.*",
                r"|error:\s+.*(?:rate limit|spending cap|quota|unauthorized|forbidden|api|timeout|overloaded|connection|failed|credit|billing|unavailable|plan limit).*",
                r"|request failed:.*",
                r"|warning:\s+.*(?:add more credits|insufficient credits|out of credits|credit balance|check your account with your provider).*",
                r"|🚨\s*\[(?:ERROR|TIMEOUT)\].*",
                r"|.*(?:Rate limit exceeded|exceeded its monthly spending cap|Quota exceeded|InsufficientQuota|AuthenticationError|PermissionDenied|add more credits|insufficient credits).*)$",
            ),
        ),
        question_option: compile("question_option", r"^\s*\[([ xX])\]\s+(\S.*)$"),
        rate_limit_retryable: compile(
            "rate_limit_retryable",
            r"(?i)(?:temporarily rate-limited|wait before retrying|resource_exhausted|429\b|temporarily overloaded|503\b|too many requests)",
        ),
        running_hud: compile(
            "running_hud",
            r"(?im)(?:^|\s)(?:Running|Reading|Thinking|Generating|Streaming|Editing|Grepping|Searching|Planning|Compacting|Waiting)\s+\d",
        ),
        tool_boundary: compile(
            "tool_boundary",
            r"(?i)^\s*(?:▎|…\s*truncated.*ctrl\+r|…\s*\d+.*hidden.*ctrl\+o|(?:Edited|Read|Grepped|Globbed)\s+\S+|Monitored background tasks|\$\s+\S+)",
        ),
        tool_trace: compile(
            "tool_trace",
            r"(?i)^\s*(?:(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|Wrote|StrReplace|Ran)\b.*|Found\s+\d+\s+references?)$",
        ),
        active_status: compile(
            "active_status",
            r"\b(?:thinking|generating|streaming|working|running)\b",
        ),
        prompt_lead: compile("prompt_lead", r"^[→❯›»>\s]+"),
        goose_empty_prompt: compile("goose_empty_prompt", r"(?m)^>\s*$"),
        files_edited: compile("files_edited", r"(?i)\d+\s+files?\s+edited"),
        percent: compile("percent", r"\d+(?:\.\d+)?%"),
        auto_review_tail: compile("auto_review_tail", r"(?i)\s*Auto-review.*"),
        deep_indent: compile("deep_indent", r"^\s{6,}\S"),
        goose_progress: compile("goose_progress", r"^[━╌─]+\s+\d+%"),
        goose_progress_block: compile(
            "goose_progress_block",
            r"(?m)^[━╌─]{4,}\s+\d+%\s+\S+/\S+",
        ),
        row_focus_start: compile("row_focus_start", r"^[›>]"),
        row_focus_bracket: compile("row_focus_bracket", r"[›>]\s*\["),
        other_option: compile("other_option", r"(?i)^other\b"),
        ctrl_c_stop_tail: compile("ctrl_c_stop_tail", r"(?i)ctrl\+c to stop.*"),
        task_count: compile("task_count", r"^\d+\s+task"),
        strip_follow_up: compile("strip_follow_up", r"(?i)add a follow-up"),
        strip_ctrl_c: compile("strip_ctrl_c", r"(?i)ctrl\+c to stop"),
        strip_enter_hint: compile(
            "strip_enter_hint",
            r"(?i)enter to send\s*·\s*ctrl\+j newline",
        ),
        question_num: compile("question_num", r"^\d+\.\s+"),
        goose_submitted: compile("goose_submitted", r"^[>❯]\s+\S"),
        goose_at_prompt: compile("goose_at_prompt", r"^[>❯]\s*$"),
        only_gt: compile("only_gt", r"^>\s*$"),
        grok_empty_prompt: compile("grok_empty_prompt", r"^[│┃|]?\s*❯\s*[│┃|]?$"),
        grok_clock: compile("grok_clock", r"(?i)\s{2,}\d{1,2}:\d{2}\s*(?:AM|PM)\s*$"),
    })
}
