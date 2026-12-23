import os
from pathlib import Path


def get_cursor_home() -> Path:
    """Resolve Cursor home; honors ATOOLS_CURSOR_HOME when set (S1-R10.4)."""
    override = os.environ.get("ATOOLS_CURSOR_HOME")
    if override:
        return Path(override)
    return Path("/root/.cursor")


ROUTER_CONFIG_PATH = Path(
    os.environ.get("ATOOLS_CONFIG", os.path.expanduser("~/.atools/arouter-config.json"))
)

_CURSOR_HOME = get_cursor_home()
TRANSCRIPTS_GLOB = str(_CURSOR_HOME / "projects" / "*" / "agent-transcripts" / "*" / "*.jsonl")
CHATS_GLOB_BASE = str(_CURSOR_HOME / "chats" / "*")
PROJECTS_TRANSCRIPTS_BASE = str(_CURSOR_HOME / "projects" / "*" / "agent-transcripts")
