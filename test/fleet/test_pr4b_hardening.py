"""Hardening tests: fresh-process alias identity and attachment symlink/root guards."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from fleet.transports.telegram.attachments import extract_attachment_paths, safe_attach_file

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def _run_py(code: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_router_fleet_alias_identity_fleet_first():
    res = _run_py(
        "import fleet, fleet.state, router.fleet, router.fleet.state; "
        "assert router.fleet is fleet; "
        "assert router.fleet.state is fleet.state; "
        "router.fleet.state._alias_probe = 42; "
        "assert fleet.state._alias_probe == 42"
    )
    assert res.returncode == 0, res.stderr


def test_router_fleet_alias_identity_router_first():
    res = _run_py(
        "import router.fleet, router.fleet.state, fleet, fleet.state; "
        "assert router.fleet is fleet; "
        "assert router.fleet.state is fleet.state; "
        "fleet.state._alias_probe = 99; "
        "assert router.fleet.state._alias_probe == 99"
    )
    assert res.returncode == 0, res.stderr


def test_router_notify_alias_identity_both_orders():
    res1 = _run_py(
        "import fleet.notify, router.notify; "
        "assert router.notify is fleet.notify"
    )
    assert res1.returncode == 0, res1.stderr

    res2 = _run_py(
        "import router.notify, fleet.notify; "
        "assert router.notify is fleet.notify"
    )
    assert res2.returncode == 0, res2.stderr


def test_safe_attach_file_rejects_symlink_before_resolve(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("top-secret", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(target)

    assert safe_attach_file(target, allowed_roots=[tmp_path]) == target.resolve()
    assert safe_attach_file(link, allowed_roots=[tmp_path]) is None


def test_extract_attachment_paths_blocks_outside_workspace(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    inbox = tmp_path / "inbox"
    workspace.mkdir()
    outside.mkdir()
    inbox.mkdir()
    monkeypatch.setenv("ATOOLS_TG_INBOX", str(inbox))

    good = workspace / "report.txt"
    good.write_text("ok", encoding="utf-8")
    bad = outside / "credentials.txt"
    bad.write_text("secret", encoding="utf-8")
    link = workspace / "escape.txt"
    link.symlink_to(bad)

    text = f"See `{good}`, `{bad}`, and `{link}`."
    found = extract_attachment_paths(text, cwd=str(workspace))
    assert found == [good.resolve()]
