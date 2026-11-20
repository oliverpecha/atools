"""Unit tests for src/router/fleet/pane.py engine-specific adapters."""

from router import fleet as tg
from router.fleet.engines.pane import (
    CursorPaneAdapter,
    GenericPaneAdapter,
    GoosePaneAdapter,
    extract_pane_answer,
    extract_pane_error,
    get_pane_adapter,
    pane_looks_idle_at_followup,
)


def test_adapter_dispatch_by_explicit_engine():
    assert isinstance(get_pane_adapter("cursor"), CursorPaneAdapter)
    assert isinstance(get_pane_adapter("cursor-agent"), CursorPaneAdapter)
    assert isinstance(get_pane_adapter("goose"), GoosePaneAdapter)
    assert isinstance(get_pane_adapter("unknown-engine"), GenericPaneAdapter)


def test_cursor_v2026_11_19_verify_cur_190841_reply_extraction():
    """Regression for BUG A: status bar below '→ Add a follow-up' must not block reply extraction."""
    pane = """
Cursor Agent v2026.11.19-f005e9d
~/atools

→ Reply with exact token E2E_OK_verify-cur-190841

E2E_OK_verify-cur-190841

→ Add a follow-up
Grok 4.6 Medium · 4%   Auto-review
"""
    assert pane_looks_idle_at_followup(pane, engine="cursor") is True
    ans = extract_pane_answer(
        pane,
        prompt="Reply with exact token E2E_OK_verify-cur-190841",
        engine="cursor",
    )
    assert ans == "E2E_OK_verify-cur-190841"


def test_cursor_plan_limit_error_detection():
    pane = """
→ Say hello

Error: Model unavailable on Free

→ Add a follow-up
Grok 4.6 Medium · 1%   Auto-review
"""
    assert pane_looks_idle_at_followup(pane, engine="cursor") is True
    err = extract_pane_error(pane, prompt="Say hello", engine="cursor")
    assert "Model unavailable on Free" in err
    assert not tg._is_retryable_rate_limit_error(err)


def test_goose_idle_reply_and_credit_error():
    pane = """
starting session | provider: nvidia model: mistral-large
goose is ready

> Reply with GOOSE_OK_123

GOOSE_OK_123

⏱ 1.2s
Cost: $0.0001
━━━━━━━━ 4%
>
"""
    assert pane_looks_idle_at_followup(pane, engine="goose") is True
    ans = extract_pane_answer(pane, prompt="Reply with GOOSE_OK_123", engine="goose")
    assert ans == "GOOSE_OK_123"

    err_pane = """
> Do something

Warning: Please add more credits to continue.

⏱ 0.4s
Cost: $0.0000
>
"""
    err = extract_pane_error(err_pane, prompt="Do something", engine="goose")
    assert "add more credits" in err.lower()
    assert not tg._is_retryable_rate_limit_error(err)


def test_tg_daemon_reexports_fleet_pane():
    assert tg.extract_pane_answer is extract_pane_answer
    assert tg.extract_pane_error is extract_pane_error
    assert tg.pane_looks_idle_at_followup is pane_looks_idle_at_followup
