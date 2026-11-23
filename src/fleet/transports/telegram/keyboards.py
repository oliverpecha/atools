"""Pure Telegram inline-keyboard builders for arouter fleet."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def build_purged_topic_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [
        [
            {"text": "▶️ reopen", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]},
            {"text": "📜 see log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "📋 all sessions", "callback_data": "sessions:all"},
        ]
    ]


def build_kill_autoclose_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [[{"text": "▶️ reopen", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]}]]


def build_let_go_autoclose_keyboard(session_name: str) -> List[List[Dict[str, str]]]:
    return [[{"text": "✋ abort", "callback_data": f"abort:{session_name}"[:64]}]]


def build_max_turns_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "▶️ Continue (Yes)", "callback_data": f"maxturns:yes:{session_name}"[:64]},
            {"text": "🛠 Debrief", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
            {"text": "🛑 Kill", "callback_data": f"kill:{session_name}"[:64]},
        ]
    ]


def build_ready_options_menu(
    session_name: str,
    sha: str = "-",
) -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "live", "callback_data": f"screen:{session_name}:{sha_s}"[:64]},
            {"text": "log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "tools", "callback_data": f"tools:{session_name}:{sha_s}"[:64]},
        ],
        [
            {"text": "🛑 kill", "callback_data": f"kill:{session_name}"},
            {"text": "star ⭐️", "callback_data": f"star:{session_name}"},
        ],
    ]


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


def build_options_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    return build_ready_options_menu(session_name, sha)
