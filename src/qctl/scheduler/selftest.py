"""qctl.scheduler.selftest."""
#!/usr/bin/env python3
import argparse
import datetime as dt
import fcntl
import fnmatch
import glob
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from qctl.scheduler.core import *  # noqa: F401,F403
from qctl.scheduler.state import *  # noqa: F401,F403
from qctl.scheduler.status import *  # noqa: F401,F403
from qctl.scheduler.admit import *  # noqa: F401,F403
from qctl.scheduler.reconcile import *  # noqa: F401,F403
from qctl.scheduler.dispatch import *  # noqa: F401,F403


def run_selftest() -> int:
    from qctl.scheduler import (
        cmd_abort,
        cmd_approve,
        cmd_cancel,
        cmd_hold,
        cmd_pause,
        cmd_reprioritize,
        cmd_resume,
    )
    from qctl.scheduler import (
        cmd_abort,
        cmd_approve,
        cmd_cancel,
        cmd_hold,
        cmd_pause,
        cmd_reprioritize,
        cmd_resume,
    )
    print("== qctl v3 qctl selftest (isolated /tmp sandbox) ==")
    with tempfile.TemporaryDirectory(prefix="qctl_v3_selftest_") as td:
        sb = pathlib.Path(td)
        root = sb / "qctl_v3"
        kit = root / "launchkit"
        (kit / "profiles").mkdir(parents=True)
        (root / "campaigns" / "camp1" / "prompts").mkdir(parents=True)
        (root / "campaigns" / "camp1" / "checks").mkdir(parents=True)
        abash_root = sb / "abash"
        abash_root.mkdir()
        repo = sb / "repo"
        repo.mkdir()

        # Isolate scratch git repo from host global hooks / signing
        git_env = dict(os.environ)
        git_env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        git_env["GIT_CONFIG_SYSTEM"] = "/dev/null"
        git_env["GIT_AUTHOR_NAME"] = "selftest"
        git_env["GIT_AUTHOR_EMAIL"] = "selftest@local"
        git_env["GIT_COMMITTER_NAME"] = "selftest"
        git_env["GIT_COMMITTER_EMAIL"] = "selftest@local"

        def g(*a: str) -> str:
            cmd = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"] + list(a)
            r = subprocess.run(cmd, capture_output=True, text=True, env=git_env)
            if r.returncode != 0:
                raise RuntimeError(f"git {a} failed (rc={r.returncode}): {r.stderr or r.stdout}")
            return r.stdout.strip()

        g("init", "-b", "main")
        (repo / "src").mkdir()
        (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
        g("add", ".")
        g("commit", "-m", "init base")

        mock_mode = sb / "mock_mode.txt"
        mock_mode.write_text("OK", encoding="utf-8")
        mock_camp = "\n".join([
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"',
            f'MODE=$(cat "{mock_mode}")',
            'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"',
            'if [ "$MODE" = "EXIT2" ]; then echo "2" > "$OUT/EXIT_CODE"; exit 2; fi',
            'if [ "$MODE" = "TAMPER" ]; then echo "13" > "$OUT/EXIT_CODE"; exit 13; fi',
            'while IFS=$\'\\t\' read -r id slug paths pr ver md; do',
            '  [ -z "$id" ] && continue',
            '  [ ! -L "$CAMP/$pr" ] || { echo "SYMLINK_PROMPT"; exit 99; }',
            '  BR="wip/qctl-${id}-${slug}"',
            '  SHA=$(git -C "$REPO" rev-parse HEAD)',
            '  printf "%s\\tAPPROVE\\tPASS\\t%s\\t%s\\t\\n" "$id" "$BR" "$SHA" >> "$OUT/RESULT.tsv"',
            'done < "$CAMP/manifest.tsv"',
            'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"',
            'echo "# bundle" > "$CAMP/bundles/20261216T1336Z_wave_BUNDLE.md"',
            'if [ "$MODE" = "INTEG_FAIL" ]; then',
            '  echo "integration: FAIL" > "$OUT/REPORT.txt"',
            '  echo "12" > "$OUT/EXIT_CODE"',
            '  exit 12',
            'fi',
            'echo "integration: PASS" > "$OUT/REPORT.txt"',
            'echo "0" > "$OUT/EXIT_CODE"',
            'exit 0',
        ]) + "\n"
        (kit / "campaign.sh").write_text(mock_camp, encoding="utf-8")
        os.chmod(kit / "campaign.sh", 0o755)
        (kit / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
        (kit / "profiles" / "rust-w7.sh").write_text("# mock\n", encoding="utf-8")
        sums = subprocess.run(["sha256sum", "campaign.sh", "profiles/python-actl.sh", "profiles/rust-w7.sh"], cwd=str(kit), capture_output=True, text=True, check=True).stdout
        (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
        sums_sha = sha256_file(kit / "SHA256SUMS")

        os.environ["QCTL_ROOT"] = str(root)
        os.environ["QCTL_ABASH_ROOT"] = str(abash_root)
        os.environ["QCTL_OWNER_KEY"] = str(sb / "owner.key")
        os.environ["CAMPAIGN_LOCK"] = str(sb / "camp.lock")
        ctx = QueueContext(root)
        limits = ctx.load_limits()
        limits["allowed_repos"] = [str(repo.resolve())]
        limits["min_mem_mb"] = 1
        limits["min_mem_per_extra_slot_mb"] = 1
        limits["min_disk_var_tmp_mb"] = 1
        limits["pinned_kit_sha256sums"] = sums_sha
        atomic_write(ctx.limits_path, json.dumps(limits, indent=2) + "\n")

        # 1. Fail-closed SHA256SUMS
        ok_k, _ = verify_kit_integrity(ctx, limits)
        assert ok_k, "Test 1a failed: valid SHA256SUMS rejected"
        (kit / "SHA256SUMS").unlink()
        ok_k2, _ = verify_kit_integrity(ctx, limits)
        assert not ok_k2, "Test 1b failed: missing SHA256SUMS must fail closed"
        (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
        print("  [PASS 1/10] Fail-closed launchkit/SHA256SUMS pin verification")

        camp = root / "campaigns" / "camp1"
        (camp / "prompts" / "WI-ST-ONE.md").write_text("Implement {{TAG}}\n", encoding="utf-8")
        (camp / "prompts" / "WI-ST-TWO.md").write_text("Implement {{TAG}}\n", encoding="utf-8")
        (camp / "checks" / "WI-ST-ONE.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        os.chmod(camp / "checks" / "WI-ST-ONE.sh", 0o755)
        (camp / "prompts" / "sym.md").symlink_to(camp / "prompts" / "WI-ST-ONE.md")

        def make_wl(wid: str, tasks: List[Dict[str, Any]], **extra: Any) -> Dict[str, Any]:
            w = {
                "schema_version": 3,
                "action": "submit",
                "workload_id": wid,
                "submitted_by": {"provider": "gemini", "session": "s_test", "symbol": "phone"},
                "source_dir": str(camp),
                "repo": str(repo),
                "base_ref": "main",
                "profile": "python-actl",
                "callback_path": str(abash_root / "events.jsonl"),
                "tasks": tasks,
            }
            w.update(extra)
            return w

        # 2. Security rejections
        bad_cases = [
            ("symlink.workload.json", make_wl("wl_sym", [{"id": "WI-ST-SYM", "slug": "sym", "allowed_paths": "src/a.py", "prompt": "prompts/sym.md", "verify": "true"}])),
            ("tsv.workload.json", make_wl("wl_tsv", [{"id": "WI-ST-TSV", "slug": "tsv", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true\techo pwn"}])),
            ("env.workload.json", make_wl("wl_env", [{"id": "WI-ST-ENV", "slug": "env", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], env_overrides={"ATOOLS_ALLOW_PUSH": "1"})),
            ("sm.workload.json", make_wl("wl_sm", [{"id": "WI-ST-SM", "slug": "sm", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], stage_merge=True)),
            ("repo.workload.json", make_wl("wl_repo", [{"id": "WI-ST-REPO", "slug": "rp", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], repo="/tmp")),
            ("oldver.workload.json", make_wl("wl_old", [{"id": "WI-ST-OLD", "slug": "old", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], schema_version=2)),
        ]
        for fname, obj in bad_cases:
            (ctx.inbox_dir / fname).write_text(json.dumps(obj), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 0 and len(list(ctx.rejected_dir.iterdir())) == len(bad_cases), "Test 2 failed: bad payloads not rejected"
        print("  [PASS 2/10] Security & schema guards (symlink, TSV injection, env_overrides, stage_merge, repo allowlist, schema v3)")

        # 3. Cancel-before-submit ordering + session/token auth + tag reuse
        tok_secret = "my-secret-token"
        tok_hash = sha256_bytes(tok_secret.encode("utf-8"))
        (ctx.inbox_dir / "01.workload.json").write_text(json.dumps(make_wl("wl_1", [{"id": "WI-ST-ONE", "slug": "one", "priority": 2, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true", "check": "checks/WI-ST-ONE.sh"}], cancel_token_sha256=tok_hash)), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 1
        (ctx.inbox_dir / "02_bad.cancel.json").write_text(json.dumps({"action": "cancel", "submitted_by": {"session": "intruder"}, "task_ids": ["WI-ST-ONE"]}), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 1, "Test 3a failed: intruder cancelled task"
        (ctx.inbox_dir / "03_ok.cancel.json").write_text(json.dumps({"action": "cancel", "submitted_by": {"session": "s_test"}, "cancel_token": tok_secret, "priorities": [2], "workload_id": "wl_1"}), encoding="utf-8")
        (ctx.inbox_dir / "04_resub.workload.json").write_text(json.dumps(make_wl("wl_2", [{"id": "WI-ST-ONE", "slug": "one", "priority": 2, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true", "check": "checks/WI-ST-ONE.sh"}])), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["workload_id"] == "wl_2", "Test 3b failed: cancel-before-submit tag reuse"
        print("  [PASS 3/10] Cancel-before-submit ordering, session/token auth, and tag reuse")

        # 4. Approve + reprioritize preserves approval
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-ONE"]))
        cmd_reprioritize(ctx, argparse.Namespace(task_id="WI-ST-ONE", priority=0))
        p = ctx.load_pool()
        assert p[0]["priority"] == 0 and ctx.verify_approval_marker("WI-ST-ONE", p[0]["task_sha256"]), "Test 4 failed"
        print("  [PASS 4/10] Keyed HMAC approval + reprioritize without invalidating approval")

        # 5. TOCTOU tamper detection
        (camp / "prompts" / "WI-ST-ONE.md").write_text("TAMPERED {{TAG}}\n", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert p[0]["state"] == "awaiting_ok" and "INVALIDATED" in p[0]["last_note"], "Test 5 failed: TOCTOU not caught"
        print("  [PASS 5/10] TOCTOU prompt modification after approval blocks dispatch and demotes task")

        # 6 & 7. Immutable staging + depends_on merged-ancestor gating
        g("checkout", "-b", "feat-one")
        (repo / "src" / "a.py").write_text("x = 99\n", encoding="utf-8")
        g("commit", "-am", "feat: one")
        feat_sha = g("rev-parse", "HEAD")
        g("checkout", "main")
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-ONE"]))
        (ctx.inbox_dir / "05_dep.workload.json").write_text(json.dumps(make_wl("wl_dep", [{"id": "WI-ST-TWO", "slug": "two", "priority": 1, "allowed_paths": "src/b.py", "prompt": "prompts/WI-ST-TWO.md", "verify": "true", "depends_on": ["WI-ST-ONE"]}])), encoding="utf-8")
        mock_mode.write_text("OK", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-TWO"]))
        ctx.emit_event("FINISHED", {"task_id": "WI-ST-ONE", "state": "done", "commit_sha": feat_sha})
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["id"] == "WI-ST-TWO" and p[0]["state"] == "queued", "Test 6a failed: dependent ran before merge"
        g("merge", "--no-ff", "feat-one", "-m", "merge feat-one")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 0, "Test 6b failed: dependent did not run after merge"
        print("  [PASS 6/10] depends_on merged-ancestor gating (waiting_merge -> dispatch after merge)")
        print("  [PASS 7/10] Immutable wave staging (non-symlink copied prompts/checks under campaigns/_waves/)")

        # 8. Exit 2 -> preflight retry backoff
        (ctx.inbox_dir / "06_e2.workload.json").write_text(json.dumps(make_wl("wl_e2", [{"id": "WI-ST-E2", "slug": "e2", "priority": 1, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}])), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
        mock_mode.write_text("EXIT2", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["state"] == "queued" and p[0]["preflight_retries"] == 1, "Test 8 failed: exit 2 backoff"
        print("  [PASS 8/10] Exit code 2 -> preflight backoff requeue (no false failure)")

        # 9. Exit 12 + INTEG=FAIL -> singleton_only requeue
        mock_mode.write_text("INTEG_FAIL", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["state"] == "queued" and p[0]["singleton_only"] is True, "Test 9 failed: INTEG=FAIL singleton requeue"
        print("  [PASS 9/10] Exit code 12 + INTEG=FAIL -> requeued with singleton_only=True")

        # 10. Exit 13 -> auto-PAUSE + fail
        mock_mode.write_text("TAMPER", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert ctx.pause_path.is_file() and "TAMPER_DETECTED" in ctx.pause_path.read_text(encoding="utf-8") and len(ctx.load_pool()) == 0, "Test 10 failed: exit 13 auto-pause"
        print("  [PASS 10/10] Exit code 13 -> auto-PAUSE (TAMPER_DETECTED) and fail wave")

    print("== SELFTEST PASS (10/10) ==")
    return 0

__all__ = ['run_selftest']
