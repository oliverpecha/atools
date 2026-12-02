"""Pure Telegram inline-keyboard builders for arouter fleet."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def build_purged_topic_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [
        [
            {"text": "▶️ resume", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]},
            {"text": "📜 log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
        ]
    ]


def build_kill_autoclose_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [[{"text": "▶️ resume", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]}]]


def build_let_go_autoclose_keyboard(session_name: str) -> List[List[Dict[str, str]]]:
    return [[{"text": "✋ abort", "callback_data": f"abort:{session_name}"[:64]}]]


def build_max_turns_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "▶️ Continue (Yes)", "callback_data": f"maxturns:yes:{session_name}"[:64]},
            {"text": "🛠 Debrief", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
            {"text": "🛑 Kill", "callback_data": f"kill:{session_name}"[:64]},
        ],
        [
            {"text": "📜 log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "📺 live", "callback_data": f"screen:{session_name}:{sha_s}"[:64]},
        ],
    ]


def build_ready_options_menu(
    session_name: str,
    sha: str = "-",
    *,
    starred: bool = False,
    thoughts_enabled: Optional[bool] = None,
) -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    star_btn = (
        {"text": "unstar ☆", "callback_data": f"star:{session_name}"}
        if starred
        else {"text": "star ⭐️", "callback_data": f"star:{session_name}"}
    )
    rows: List[List[Dict[str, str]]] = [
        [
            {"text": "live", "callback_data": f"screen:{session_name}:{sha_s}"[:64]},
            {"text": "log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "tools", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
        ],
        [
            {"text": "🛑 kill", "callback_data": f"kill:{session_name}"},
            star_btn,
        ],
    ]
    if thoughts_enabled is not None:
        th_label = "🔕 mute thoughts" if thoughts_enabled else "🔔 unmute thoughts"
        rows.append(
            [{"text": th_label, "callback_data": f"think:toggle:{session_name}:{sha_s}"[:64]}]
        )
    return rows


def build_context_keyboard(
    session_name: str,
    sha: str,
    mode: str = "turn",
    telemetry: Optional[Dict[str, Any]] = None,
) -> List[List[Dict[str, str]]]:
    if mode in ("system", "none", "status", "user_turn") or session_name == "arouter-fleet":
        if mode == "ps":
            return [[{"text": "🔄 refresh", "callback_data": "sessions:all"}]]
        return []

    sha_s = str(sha or "-")
    if mode == "spawn":
        return [
            [
                {"text": "options", "callback_data": f"opts:{session_name}:{sha_s}"[:64]},
            ]
        ]

    if mode == "finished":
        return [
            [
                {"text": "star ⭐️", "callback_data": f"star:{session_name}"},
                {
                    "text": "options",
                    "callback_data": f"opts:{session_name}:{sha_s}"[:64],
                },
                {"text": "let go 💨", "callback_data": f"letgo:{session_name}"},
            ]
        ]

    del telemetry
    return [
        [
            {
                "text": "options",
                "callback_data": f"opts:{session_name}:{sha_s}"[:64],
            }
        ]
    ]


def build_options_keyboard(
    session_name: str,
    sha: str = "-",
    *,
    starred: bool = False,
    thoughts_enabled: Optional[bool] = None,
) -> List[List[Dict[str, str]]]:
    return build_ready_options_menu(
        session_name,
        sha,
        starred=starred,
        thoughts_enabled=thoughts_enabled,
    )


def build_general_readme_keyboard() -> List[List[Dict[str, str]]]:
    return [
        [{"text": "📚 readme", "callback_data": "readme:guide"}],
        [{"text": "⚙️ options", "callback_data": "readme:options"}],
        [{"text": "📋 sessions", "callback_data": "sessions:open"}],
        [{"text": "⚡ start", "callback_data": "new:start"}],
    ]


def build_general_options_keyboard(
    forward_thinking: Optional[bool] = None,
) -> List[List[Dict[str, str]]]:
    rows: List[List[Dict[str, str]]] = [
        [{"text": "🧽 clear General", "callback_data": "fleetopt:clear_confirm"}],
        [{"text": "🧹 remove inactive topics", "callback_data": "fleetopt:remove_inactive_confirm"}],
        [{"text": "🗑 remove all topics", "callback_data": "fleetopt:remove_all_confirm"}],
    ]
    if forward_thinking is not None:
        th_txt = "🔕 mute thoughts (global)" if forward_thinking else "🔔 unmute thoughts (global)"
        rows.append([{"text": th_txt, "callback_data": "fleetopt:toggle_thoughts"}])
    rows.append([{"text": "✖️ close", "callback_data": "fleetopt:close"}])
    return rows


_README_TOPIC_BUTTONS: List[Tuple[str, str]] = [
    ("topics", "🗂️ topics readme"),
    ("modes", "🎨 modes readme"),
    ("expert", "🎓 expert readme"),
    ("engines", "🛠️ engines readme"),
    ("tiers", "🤖 tiers readme"),
    ("sessions", "📋 sessions readme"),
]


def build_general_readme_submenu_keyboard() -> List[List[Dict[str, str]]]:
    rows = [
        [{"text": label, "callback_data": f"readme:card:{key}"}]
        for key, label in _README_TOPIC_BUTTONS
    ]
    rows.append([{"text": "◀️ back", "callback_data": "readme:back"}])
    return rows


def build_readme_card_keyboard(active_topic: str) -> List[List[Dict[str, str]]]:
    active = (active_topic or "").strip().lower()
    rows = [
        [{"text": label, "callback_data": f"readme:card:{key}"}]
        for key, label in _README_TOPIC_BUTTONS
        if key != active
    ]
    rows.append([{"text": "◀️ back", "callback_data": "fleetopt:close"}])
    return rows
