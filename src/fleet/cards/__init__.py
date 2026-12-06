"""Public package facade for Telegram notification card formatting and TUI sanitization."""
from __future__ import annotations
from typing import Any, Dict, Optional
import re
import time
from typing import Callable, List
from fleet.formatting import excerpt as _excerpt
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

from fleet.cards.sanitization import (
    _WRAP_QUOTES_RE,
    _MAX_TURNS_PROMPT_RE,
    _LEGACY_TURN_PREFIX_RE,
    _LEGACY_BRACKET_HEADER_RE,
    _NOISE_ONLY_RE,
    _TOOL_HEADER_RE,
    _TOOL_TRACE_RE,
    _ACTIVITY_SUMMARY_RE,
    _HUD_LINE_RE,
    _TOOL_PAYLOAD_RE,
    _READY_FOOTER_LINE_RE,
    _strip_wrapping_quotes,
    _md_quote_block,
    strip_tui_chrome_lines,
    is_usable_turn_text,
    strip_legacy_turn_chrome,
    _balance_md_code,
    is_max_turns_prompt_text,
)

from fleet.cards.session_cards import (
    _split_thought_heading_and_body,
    format_thinking_card_body,
    _compact_thought_step,
    format_approval_reasoning_section,
    session_run_seconds,
    format_launch_header,
    format_launch_prompt_body,
    format_launch_card,
    format_vps_followup_card,
    format_hijacked_card,
    _ready_summary_lines,
    format_telegram_header,
    format_turn_message_first,
    format_params_card,
)

from fleet.cards.lifecycle_cards import (
    KILL_AUTOCLOSE_S,
    _effective_kill_autoclose_s,
    format_kill_autoclose_card,
    format_let_go_autoclose_card,
    format_removal_header,
    _format_removal_recap_card,
    format_killed_topic_closed_card,
    format_let_go_topic_closed_card,
    format_inactive_topic_purged_card,
    _format_removed_inactive_entry_block,
    format_removed_all_summary_chunks,
    format_removed_inactive_summary_chunks,
    format_removed_inactive_summary_card,
    format_autoclose_bar,
    format_ephemeral_card_with_bar,
)

from fleet.cards.general_cards import (
    format_general_readme_card,
    format_general_wiki_card,
    format_general_engines_card,
    format_general_tiers_card,
    format_general_sessions_guide_card,
    format_general_modes_card,
    format_general_expert_card,
    format_general_options_card,
)

"""Telegram card formatters and TUI chrome strippers for arouter fleet."""
