from __future__ import annotations
from typing import Any, Dict, Optional
import re
import time
from typing import Callable, List
from fleet.formatting import excerpt as _excerpt
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts
import sys

def _cards_facade():
    mod = sys.modules.get("fleet.cards")
    if mod is None:
        import fleet.cards as mod
    return mod


def format_general_readme_card() -> str:
    """Brief #General guide card for operating arouter fleet from Telegram."""
    return (
        "#General Guide 🧭\n"
        "──────\n"
        "- **📚 readme**:\n"
        "How fleet works simply.\n"
        "\n"
        "- **⚙️ options**:\n"
        "Fleet control and actions.\n"
        "\n"
        "- **📋 sessions**:\n"
        "Browse and resume sessions (or `/sessions`).\n"
        "\n"
        "- **⚡ start**:\n"
        "Opens a new topic and runs a session for agent communication (or run `/cheap`, `/balanced`, `/smart <prompt>`)."
    )

def format_general_wiki_card() -> str:
    """Topics card explaining forum topics and their tab status chips."""
    return (
        "Topics 🗂️\n"
        "Each forum topic represents one agent session; reply inside it to send live follow-ups or auto-resume.\n"
        "──────\n"
        "- ⚡️ created:\n"
        "session just launched.\n"
        "\n"
        "- ☕️ vibing:\n"
        "agent is working.\n"
        "\n"
        "- ✅ ready:\n"
        "turn complete, awaiting follow-up.\n"
        "\n"
        "- 🏁 Finished:\n"
        "session exited cleanly.\n"
        "\n"
        "- ⭐️ starred:\n"
        "preserves from timed hijack & removals.\n"
        "\n"
        "- 🏴‍☠️ Hijacked:\n"
        "session stopped by watchdog timeout.\n"
        "\n"
        "- 🧹 Removed:\n"
        "auto-removed after an inactive period.\n"
        "\n"
        "- ‼️ Killed:\n"
        "manually terminated session.\n"
        "\n"
        "- 📣 Reopened:\n"
        "resumed from history or a removal.\n"
        "\n"
        "- 🪪 Approvals:\n"
        "waiting for your confirmation.\n"
        "\n"
        "- ❗️ errors:\n"
        "engine or API errors."
    )

def format_general_engines_card() -> str:
    """Engines card explaining available agent runtimes."""
    return (
        "🛠️ Engines\n"
        "Choose which agent runtime executes your session.\n"
        "──────\n"
        "- ➤ Cursor:\n"
        "native Cursor agent CLI with fast code editing and free-tier `auto` routing.\n"
        "\n"
        "- 🦆 Goose:\n"
        "flexible open-source agent runtime supporting NVIDIA, Google Gemini, and OpenRouter models."
    )

def format_general_tiers_card() -> str:
    """Tiers card explaining model quality/speed tiers."""
    return (
        "Tiers 🤖\n"
        "Tiers map your prompt to the configured model for speed, cost, and reasoning depth.\n"
        "──────\n"
        "- ✨ auto:\n"
        "lets the engine pick the best available default model automatically.\n"
        "\n"
        "- 🏷 cheap:\n"
        "fastest, lowest-cost model for quick questions and routine tasks.\n"
        "\n"
        "- 🎯 balanced:\n"
        "everyday coding and analysis with solid reasoning.\n"
        "\n"
        "- 💡 smart:\n"
        "highest-capability model for complex architecture and debugging."
    )

def format_general_sessions_guide_card() -> str:
    """Sessions card explaining the /sessions picker sections."""
    return (
        "Sessions 📋\n"
        "Tap a number to open — or `/sessions label`\n"
        "──────\n"
        "- 📜 Inactive sessions:\n"
        "completed or stopped sessions from history; tap a number to resume.\n"
        "\n"
        "- 🟢 Active sessions:\n"
        "currently running top-level sessions; tap a number to jump into their topic.\n"
        "\n"
        "- 🧩 Subsessions:\n"
        "active worker subsessions (`-L2`), hidden by default until you manually attach."
    )

def format_general_modes_card() -> str:
    """Modes card explaining budget modes and their engine/model mappings."""
    try:
        from router.config import load_modes_config

        modes = load_modes_config()
    except Exception:
        modes = {
            "zero": {"label": "🆓 zero mode", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
            "pennies": {"label": "🪙 pennies mode", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
            "drink": {"label": "🥤 drink mode", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
            "lunch": {"label": "🌮 lunch mode", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
            "expert": {"label": "🎓 expert mode", "engine": "", "model": "", "description": "Manual engine & tier selection"},
        }
    lines = [
        "Modes 🎨",
        "Modes pair a budget level with a concrete engine and model.",
        "──────",
    ]
    for key in ("zero", "pennies", "drink", "lunch", "expert"):
        m = modes.get(key)
        if not m:
            continue
        lbl = str(m.get("label") or key)
        eng = str(m.get("engine") or "").strip()
        mod = str(m.get("model") or "").strip()
        desc = str(m.get("description") or "").strip()
        detail = f"`{eng}/{mod}`" if (eng and mod) else "manual engine & tier"
        lines.append(f"- {lbl}: {detail}" + (f" — {desc}" if desc else ""))
    return "\n".join(lines)

def format_general_expert_card() -> str:
    """Expert README explaining manual wizard flow, slash parser, and launch flags."""
    return (
        "Expert 🎓\n"
        "Start sessions manually via the wizard or slash-command parser.\n"
        "──────\n"
        "- 🧙 Wizard (`⚡ start` → `🎓 expert mode`):\n"
        "pick **engine** → **tier** → send a custom **label** (or tap `⏭️ skip`), then enter your prompt inside the new topic.\n"
        "\n"
        "- ⌨️ Slash parser (`/cheap`, `/balanced`, `/smart` or `/acheap`, `/abalanced`, `/asmart`):\n"
        "parses shell-style args and auto-normalizes mobile smart quotes (`“…”`) and em-dashes (`—label` → `--label`).\n"
        "\n"
        "- 🚩 Launch flags:\n"
        "  • `--label <name>` (or `--name`): custom topic/session label\n"
        "  • `--engine <cursor|goose>`: override default engine\n"
        "  • `--model <id>`: pin a specific model\n"
        "\n"
        "- 💡 Example:\n"
        '`/acheap --label api-fix --engine goose "check auth middleware"`'
    )

def format_general_options_card() -> str:
    """#General Fleet Options card."""
    return (
        "Options ⚙️\n"
        "Manage `#General` and clean up forum topics across your fleet.\n"
        "──────\n"
        "- 🧽 clear General:\n"
        "clears tracked messages here and reposts the Guide.\n"
        "\n"
        "- 🧹 remove inactive topics:\n"
        "removes unstarred topics (ready or finished).\n"
        "\n"
        "- 🗑 remove all topics:\n"
        "removes every session topic in this group."
    )
