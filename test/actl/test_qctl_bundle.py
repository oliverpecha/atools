import hashlib
import json
import os
import pathlib
import types

import pytest

from qctl.scheduler import bundle as B


class Ctx:
    def __init__(self, root):
        self.inbox_dir = root / "inbox"
        self.campaigns_dir = root / "campaigns"
        self.rejected_dir = root / "rejected"
        self.rejected_dir.mkdir()
        self.inbox_dir.mkdir()
        self.campaigns_dir.mkdir()
        self.events = []

    def emit_event(self, name, payload, callback_path=None):
        self.events.append((name, payload, callback_path))


def make_bundle(inbox, wid="wl_demo_1", extra=None, manifest=True, wl=None):
    d = inbox / f"{wid}.bundle"
    (d / "prompts").mkdir(parents=True)
    (d / "checks").mkdir()
    (d / "prompts" / "WI-X.md").write_text("do it {{TAG}}\n")
    (d / "checks" / "WI-X.sh").write_text("#!/bin/bash\n# abash-class: read-only\ntrue\n")
    body = {"workload_id": wid, "source_dir": "/root/evil", "tasks": []}
    body.update(wl or {})
    (d / "workload.json").write_text(json.dumps(body))
    for rel, data in (extra or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    if manifest:
        lines = []
        for f in sorted(d.rglob("*")):
            if f.is_file() and not f.is_symlink() and f.name != B.MANIFEST:
                lines.append(hashlib.sha256(f.read_bytes()).hexdigest() + "  " + str(f.relative_to(d)))
        (d / B.MANIFEST).write_text("\n".join(lines) + "\n")
    return d


@pytest.fixture
def ctx(tmp_path):
    return Ctx(tmp_path)


def test_stage_ok_rewrites_source_dir(ctx):
    d = make_bundle(ctx.inbox_dir)
    msgs, fails = B.stage_bundles(ctx)
    assert fails == [] and len(msgs) == 1
    finals = list((ctx.campaigns_dir / "_bundles").glob("wl_demo_1.*"))
    assert len(finals) == 1
    final = finals[0]
    assert (final / "prompts" / "WI-X.md").read_text().startswith("do it")
    assert oct((final / "checks" / "WI-X.sh").stat().st_mode & 0o777) == "0o755"
    out = json.loads((ctx.inbox_dir / "wl_demo_1.workload.json").read_text())
    assert out["source_dir"] == str(final)
    assert not d.exists()
    assert ctx.events[0][0] == "BUNDLE_STAGED"


def test_agent_source_dir_ignored(ctx):
    make_bundle(ctx.inbox_dir, wl={"source_dir": "/var/lib/qctl/campaigns/other"})
    B.stage_bundles(ctx)
    out = json.loads((ctx.inbox_dir / "wl_demo_1.workload.json").read_text())
    assert "/_bundles/wl_demo_1." in out["source_dir"]


def test_symlink_rejected(ctx):
    d = make_bundle(ctx.inbox_dir, manifest=False)
    os.symlink("/etc/passwd", d / "prompts" / "evil.md")
    msgs, fails = B.stage_bundles(ctx)
    assert msgs == [] and "symlink" in fails[0][1]
    assert not list((ctx.campaigns_dir / "_bundles").glob("wl_demo_1.*")) if (ctx.campaigns_dir / "_bundles").exists() else True


def test_hardlink_rejected(ctx, tmp_path):
    src = tmp_path / "outside.txt"
    src.write_text("x")
    d = make_bundle(ctx.inbox_dir, manifest=False)
    os.link(src, d / "prompts" / "hl.md")
    _, fails = B.stage_bundles(ctx)
    assert "hardlink" in fails[0][1]


def test_oversize_rejected(ctx):
    make_bundle(ctx.inbox_dir, extra={"prompts/big.md": b"a" * (B.MAX_FILE_BYTES + 1)}, manifest=False)
    _, fails = B.stage_bundles(ctx)
    assert "too large" in fails[0][1]


def test_wid_mismatch_rejected(ctx):
    make_bundle(ctx.inbox_dir, wl={"workload_id": "other_wl"})
    _, fails = B.stage_bundles(ctx)
    assert "workload_id must equal" in fails[0][1]


def test_illegal_name_and_toplevel(ctx):
    make_bundle(ctx.inbox_dir, wid="wl_a_1", extra={"prompts/..x y.md": b"a"}, manifest=False)
    make_bundle(ctx.inbox_dir, wid="wl_b_1", extra={"stray.sh": b"a"}, manifest=False)
    _, fails = B.stage_bundles(ctx)
    assert len(fails) == 2


def test_not_ready_deferred_then_rejected(ctx):
    d = make_bundle(ctx.inbox_dir, manifest=False)
    msgs, fails = B.stage_bundles(ctx)
    assert msgs == [] and fails == [] and d.exists()
    _, fails = B.stage_bundles(ctx, now=10 ** 11)
    assert "incomplete" in fails[0][1]


def test_manifest_mismatch_is_not_ready(ctx):
    d = make_bundle(ctx.inbox_dir)
    (d / "prompts" / "WI-X.md").write_text("tampered {{TAG}}\n")
    msgs, fails = B.stage_bundles(ctx)
    assert msgs == [] and fails == [] and d.exists()
    _, fails = B.stage_bundles(ctx, now=10 ** 11)
    assert "sha256 mismatch" in fails[0][1]


def test_partial_and_hidden_ignored(ctx):
    (ctx.inbox_dir / "wl_x_1.partial").mkdir()
    (ctx.inbox_dir / ".wl_y_1.bundle").mkdir()
    (ctx.inbox_dir / "file.bundle").write_text("x")
    os.symlink(ctx.inbox_dir, ctx.inbox_dir / "link.bundle")
    assert B.stage_bundles(ctx) == ([], [])


def test_identical_resubmit_reuses_and_changed_content_gets_new_dir(ctx):
    make_bundle(ctx.inbox_dir)
    B.stage_bundles(ctx)
    first = json.loads((ctx.inbox_dir / "wl_demo_1.workload.json").read_text())["source_dir"]
    (ctx.inbox_dir / "wl_demo_1.workload.json").unlink()
    make_bundle(ctx.inbox_dir)
    msgs, fails = B.stage_bundles(ctx)
    assert fails == [] and len(msgs) == 1
    assert json.loads((ctx.inbox_dir / "wl_demo_1.workload.json").read_text())["source_dir"] == first
    (ctx.inbox_dir / "wl_demo_1.workload.json").unlink()
    make_bundle(ctx.inbox_dir, extra={"prompts/WI-X.md": b"fixed {{TAG}}\n"}, manifest=False)
    d = ctx.inbox_dir / "wl_demo_1.bundle"
    lines = [hashlib.sha256(f.read_bytes()).hexdigest() + "  " + str(f.relative_to(d)) for f in sorted(d.rglob("*")) if f.is_file()]
    (d / B.MANIFEST).write_text("\n".join(lines) + "\n")
    _, fails = B.stage_bundles(ctx)
    assert fails == []
    assert json.loads((ctx.inbox_dir / "wl_demo_1.workload.json").read_text())["source_dir"] != first


def test_symlinked_subdir_not_followed(ctx, tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "k.md").write_text("secret {{TAG}}")
    d = make_bundle(ctx.inbox_dir, manifest=False)
    os.symlink(secret, d / "ref")
    _, fails = B.stage_bundles(ctx)
    assert "symlink" in fails[0][1]


def test_check_without_class_header_rejected(ctx):
    make_bundle(ctx.inbox_dir, extra={"checks/WI-Y.sh": b"#!/bin/bash\nrm -rf /\n"})
    _, fails = B.stage_bundles(ctx)
    assert "abash-class" in fails[0][1]


def test_too_many_entries_rejected(ctx):
    d = make_bundle(ctx.inbox_dir, manifest=False)
    for i in range(B.MAX_ENTRIES + 5):
        (d / "ref" / f"d{i}").mkdir(parents=True, exist_ok=True)
    _, fails = B.stage_bundles(ctx)
    assert "too many entries" in fails[0][1]


def test_fifo_rejected(ctx):
    d = make_bundle(ctx.inbox_dir, manifest=False)
    os.mkfifo(d / "prompts" / "pipe.md")
    _, fails = B.stage_bundles(ctx)
    assert "special" in fails[0][1]


def test_quota_enforced(ctx, monkeypatch):
    make_bundle(ctx.inbox_dir, wid="wl_q_1")
    B.stage_bundles(ctx)
    used = B._tree_bytes(ctx.campaigns_dir / "_bundles")
    monkeypatch.setattr(B, "MAX_STAGE_ROOT_BYTES", used + 10)
    make_bundle(ctx.inbox_dir, wid="wl_q_2")
    _, fails = B.stage_bundles(ctx)
    assert "quota" in fails[0][1]


def test_reject_bundle_moves_or_deletes_and_emits(ctx):
    import time as _t
    d = make_bundle(ctx.inbox_dir)
    B.reject_bundle(ctx, d, "because", "wl_demo_1", None)
    assert not d.exists() and len(list(ctx.rejected_dir.iterdir())) == 1
    assert ctx.events[-1][0] == "REJECTED"
    d2 = make_bundle(ctx.inbox_dir)
    target = ctx.rejected_dir / (_t.strftime("%Y%m%dT%H%M%SZ", _t.gmtime()) + "_wl_demo_1.bundle")
    target.mkdir(exist_ok=True)
    (target / "x").write_text("x")
    B.reject_bundle(ctx, d2, "again", "wl_demo_1", None)
    assert not d2.exists()


def test_interlock_fail_when_allow_bot_bundles_without_qrunner(ctx):
    from qctl.scheduler.admit import ingest_inbox_locked

    d = make_bundle(ctx.inbox_dir)
    ingest_inbox_locked(ctx, [], [], {"allow_bot_bundles": True, "worker_user": "bot"})
    interlocks = [e for e in ctx.events if e[0] == "INTERLOCK_FAIL"]
    assert interlocks
    assert interlocks[0][1] == {"reason": "allow_bot_bundles requires worker_user=qrunner"}
    assert d.exists()
    assert not (ctx.inbox_dir / "wl_demo_1.workload.json").exists()
    assert not (ctx.campaigns_dir / "_bundles").exists() or not list(
        (ctx.campaigns_dir / "_bundles").glob("wl_demo_1.*")
    )


def test_check_non_readonly_class_rejected(ctx):
    make_bundle(
        ctx.inbox_dir,
        extra={"checks/WI-X.sh": b"#!/bin/bash\n# abash-class: kit-write\ntrue\n"},
    )
    _, fails = B.stage_bundles(ctx)
    assert fails and "read-only" in fails[0][1]
    assert not list((ctx.campaigns_dir / "_bundles").glob("wl_demo_1.*")) if (
        ctx.campaigns_dir / "_bundles"
    ).exists() else True


def test_check_lint_allow_rejected(ctx):
    make_bundle(
        ctx.inbox_dir,
        extra={"checks/WI-X.sh": b"#!/bin/bash\n# abash-class: read-only\ntrue  # lint-allow: skip\n"},
    )
    _, fails = B.stage_bundles(ctx)
    assert fails and "lint-allow" in fails[0][1]


def test_check_failing_foreman_lint_rejected(ctx):
    make_bundle(
        ctx.inbox_dir,
        extra={"checks/WI-X.sh": b"#!/bin/bash\n# abash-class: read-only\ngit commit -m x\n"},
    )
    _, fails = B.stage_bundles(ctx)
    assert fails and "foreman_lint" in fails[0][1]
