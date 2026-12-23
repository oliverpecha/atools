import pytest
# Authored-by: Claude Sonnet 5.5 (Anthropic; accessed via the Perplexity web UI; Owner-attested 2026-10-20), model family: Claude
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

@pytest.fixture(autouse=True)
def _isolate_canonical_sessions_root(tmp_path, monkeypatch):
    """Prevent actl storage tests from touching live /var/log/atools/sessions."""
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(tmp_path / "canonical_sessions"))
    monkeypatch.setenv("GOOSE_SESSIONS_DB", str(tmp_path / "goose_sessions.db"))
