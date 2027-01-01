import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from qctl import scheduler, tui


def test_tui_collapses_exit2_and_preserves_piped_markdown(tmp_path, monkeypatch):
    monkeypatch.setenv("QCTL_ROOT", str(tmp_path))
    ctx = scheduler.QueueContext()
    ctx.ensure_dirs()
    events = [
        {"event": "WAVE_COMPLETED", "wave_id": f"wave-000{i}", "exit_code": 2, "tasks": ["WI-A-FOO"], "ts": "2026-12-18T11:10:00Z"}
        for i in range(4)
    ] + [
        {"event": "WAVE_COMPLETED", "wave_id": "wave-0099", "exit_code": 0, "tasks": ["WI-B-BAR"], "ts": "2026-12-18T11:20:00Z"}
    ]
    ctx.history_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    rendered = tui.render_dashboard(ctx, color=False)
    assert "QCTL WAVE ORCHESTRATOR" in rendered
    assert "HeavyLock:" in rendered
    assert "RETRY-2 (x4)" in rendered
    assert "PASS (EXIT-0)" in rendered

    qctl_bin = str(Path(__file__).resolve().parents[2] / "bin" / "qctl")
    piped = subprocess.run([qctl_bin, "status"], capture_output=True, text=True, env={**dict(__import__("os").environ), "QCTL_ROOT": str(tmp_path)})
    assert piped.returncode == 0
    assert "# MochiClaw qctl" in piped.stdout

    forced_tui = subprocess.run([qctl_bin, "status", "--tui", "--no-color"], capture_output=True, text=True, env={**dict(__import__("os").environ), "QCTL_ROOT": str(tmp_path)})
    assert forced_tui.returncode == 0
    assert "QCTL WAVE ORCHESTRATOR" in forced_tui.stdout


def test_tui_shows_awaiting_ok_last_note_and_unclipped_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv("QCTL_ROOT", str(tmp_path))
    ctx = scheduler.QueueContext()
    ctx.ensure_dirs()
    ctx.save_pool([
        {
            "id": "WI-A-SENSITIVE",
            "state": "awaiting_ok",
            "priority": 2,
            "base_ref": "wip/train-a",
            "last_note": "awaiting_ok:SENSITIVE_SCOPE",
        }
    ])
    long_reason = "check script needs exact '# abash-class: read-only' header (mandatory lint): checks/WI-M1-ACP_SUPER.sh"
    ctx.history_path.write_text(
        json.dumps({"event": "REJECTED", "ts": "2027-01-01T12:20:52Z", "workload_id": "wl_test", "reason": long_reason}) + "\n",
        encoding="utf-8",
    )
    rendered = tui.render_dashboard(ctx, color=False)
    assert "(awaiting_ok:SENSITIVE_SCOPE)" in rendered
    assert long_reason in rendered
