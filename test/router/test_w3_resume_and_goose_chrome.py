"""Regression tests for W3 decomposed sessions.storage resume and Goose boot-banner stripping."""

from __future__ import annotations

from unittest import mock

from router.engines.pane import extract_pane_answer
from router.process import resume as resume_mod


def test_extract_pane_answer_strips_goose_initializer_banner() -> None:
    boot_pane = (
        "    __( O)>  ● new session · google gemini-4-hydrogen\n"
        "   \\____)    20261210_11 · /root\n"
        "     L L     goose is ready\n"
        "  ⏳ loading extensions in background...\n"
        "  ✓ extensions ready\n"
        "  ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ 0% 0/1.0M\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> Enter to send · Ctrl+J newline\n"
    )
    assert extract_pane_answer(boot_pane, prompt="Delegate L2 task", engine="goose") == ""


def test_resume_uses_resolve_for_resume_when_storage_is_decomposed_package(monkeypatch) -> None:
    import sessions.storage as storage_mod

    # Simulate W1 decomposed package where resolve_session_path.__module__ == "sessions.storage.paths"
    def fake_resolve_session_path(*args, **kwargs):
        raise AssertionError("Legacy resolve_session_path must NOT be called for decomposed sessions.storage.paths")

    fake_resolve_session_path.__module__ = "sessions.storage.paths"
    monkeypatch.setattr(storage_mod, "resolve_session_path", fake_resolve_session_path)

    captured = {}

    def fake_resolve_for_resume(target, *, name_only=False):
        captured["target"] = target
        return {
            "canonical_id": "cff0d0a7009149e097d2937f3e662118",
            "engine_session_id": "20261210_7",
            "fpath": "goose:20261210_7",
            "meta": {
                "id": "cff0d0a7009149e097d2937f3e662118",
                "label": "uatA-1726",
                "engine": "goose",
                "model": "google:gemini-3.8-flash",
                "tier": "cheap",
                "cwd": "/root",
            },
        }

    def fake_spawn(**kwargs):
        captured["spawn"] = kwargs
        return 0

    with (
        mock.patch("router.process.is_legacy_flat_test_mode", return_value=False),
        mock.patch("router.process.resolve_for_resume", side_effect=fake_resolve_for_resume),
        mock.patch("router.process.list_active_tmux_sessions", return_value=[]),
        mock.patch("router.process.spawn_detached_session", side_effect=fake_spawn),
    ):
        rc = resume_mod.resume_tracked_session("cff0d0a7009149e097d2937f3e662118", followup="JSON", detach=True)

    assert rc == 0
    assert captured["target"] == "cff0d0a7009149e097d2937f3e662118"
    assert "--session-id" in captured["spawn"]["dispatch_args"]
    sid_idx = captured["spawn"]["dispatch_args"].index("--session-id")
    assert captured["spawn"]["dispatch_args"][sid_idx + 1] == "20261210_7"


def test_approval_overlay_detects_grok_trust_and_goose_tool_modal() -> None:
    from router.engines.pane import _approval_overlay_live, _approval_snippet

    grok_trust = (
        "                  Do you trust the contents of this directory?\n"
        "                                  /root/atools\n"
        "            Grok Build may run or modify contents in this directory,\n"
        "                             posing security risks.\n"
        "                         Yes, proceed                 y\n"
        "                         No, quit                     n\n"
        "                                                  Grok Build  2.0.15 [unified]\n"
    )
    assert _approval_overlay_live(grok_trust) is True
    assert "Do you trust the contents" in _approval_snippet(grok_trust)

    goose_appr = (
        "  Tool approval request\n"
        "    {\"tool_name\": \"shell\", \"arguments\": {\"command\": \"rm -f /tmp/x\"}}\n"
        "◆  Goose would like to call the above tool, do you allow?\n"
        "│  ● Allow (Allow the tool call once)\n"
        "│  ○ Always Allow\n"
        "│  ○ Deny\n"
        "│  ○ Cancel\n"
        "└\n"
    )
    assert _approval_overlay_live(goose_appr) is True
    assert "Tool approval request" in _approval_snippet(goose_appr)


def test_spawn_exports_goose_mode(tmp_path, monkeypatch) -> None:
    from router.process import spawn

    monkeypatch.setenv("GOOSE_MODE", "approve")
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(tmp_path))
    monkeypatch.setenv("ATOOLS_TEST_MODE", "1")
    monkeypatch.setattr(spawn._process_facade(), "is_legacy_flat_test_mode", lambda: False)
    monkeypatch.setattr(spawn._process_facade(), "resolve_goose_auto_compact_threshold", lambda *a, **k: "0.8")

    spawn.create_runner_script(
        session_name="uat-appr-test",
        engine_script="/bin/true",
        dispatch_args=["google:gemini-3.8-flash", "hi"],
        watchdog_timeout="1h",
        kill_grace="3s",
        tier="cheap",
        model="google:gemini-3.8-flash",
        engine="goose",
        log_file=tmp_path / "console.log",
        canonical_dir=tmp_path,
        canonical_id="test-cid",
    )
    txt = (tmp_path / "uat-appr-test.run.sh").read_text(encoding="utf-8")
    assert "export GOOSE_MODE=approve" in txt
