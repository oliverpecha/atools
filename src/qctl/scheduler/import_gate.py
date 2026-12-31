"""Root import gate: copy worker artifacts, verify bundles, publish branches."""
from __future__ import annotations

import json, os, shutil, stat, subprocess, tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from qctl.scheduler.core import merged_owner_paths, profile_rules, scope_touches_sensitive
from qctl.scheduler.sandbox_exec import wave_dir_for
MAX_BUNDLE, MAX_TEXT, ZERO = 32 * 1024 * 1024, 8 * 1024 * 1024, "0" * 40
OK_MODES = {"100644", "100755"}
SECRET_PATHS = (Path("/etc/qctl/qrunner.env"), Path("/var/lib/qctl-worker/.grok/auth.json"))
REDACT = "[REDACTED_WORKER_CRED]"


def scrub_secrets(text: str, secrets: Iterable[str]) -> str:
    out = text
    for secret in sorted({s for s in secrets if isinstance(s, str) and len(s) >= 16}, key=len, reverse=True):
        out = out.replace(secret, REDACT)
    return out


def _collect_json_strings(node: Any, found: List[str]) -> None:
    if isinstance(node, str) and len(node) >= 16:
        found.append(node)
    elif isinstance(node, dict):
        for val in node.values():
            _collect_json_strings(val, found)
    elif isinstance(node, list):
        for val in node:
            _collect_json_strings(val, found)


def load_worker_secrets() -> List[str]:
    found, (env_path, auth_path) = [], SECRET_PATHS
    try:
        if env_path.is_file():
            for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = raw.strip()
                if ln and not ln.startswith("#") and "=" in ln and len(v := ln.split("=", 1)[1].strip().strip("'").strip('"')) >= 16:
                    found.append(v)
    except OSError: pass
    try:
        if auth_path.is_file(): _collect_json_strings(json.loads(auth_path.read_text(encoding="utf-8")), found)
    except (OSError, json.JSONDecodeError): pass
    return found

def _clean_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "ATOOLS_ALLOW_"))}
    return {**env, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}

def _git(repo: str, args: List[str], text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=text, env=_clean_env())


def _open_dir(path: Path) -> int:
    return os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


def _read_reg(dir_fd: int, name: str, max_size: int, min_size: int = 0) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError(f"{name} is not a unique regular file")
        if st.st_size < min_size or st.st_size > max_size:
            raise ValueError(f"{name} size {st.st_size} rejected")
        data, total = b"", 0
        while True:
            buf = os.read(fd, 1024 * 1024)
            if not buf:
                break
            total += len(buf)
            if total > max_size:
                raise ValueError(f"{name} exceeded size cap")
            data += buf
        return data
    finally:
        os.close(fd)


def _copy_tree_from_fd(dir_fd: int, dest: Path, secrets: List[str], bad: List[str], depth: int = 0) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name in os.listdir(dir_fd):
        if name in (".", "..") or name.endswith(".sh"): continue
        if stat.S_ISDIR(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode) and depth < 1:
            sfd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            try: _copy_tree_from_fd(sfd, dest / name, secrets, bad, depth + 1)
            finally: os.close(sfd)
            continue
        is_bundle = name.endswith(".bundle")
        try: data = _read_reg(dir_fd, name, MAX_BUNDLE if is_bundle else MAX_TEXT, min_size=0)
        except (OSError, ValueError):
            if not is_bundle: bad.append(f"{name}:unreadable_or_nonregular")
            continue
        target = dest / name
        if is_bundle:
            target.write_bytes(data)
        elif b"\x00" in data:
            bad.append(f"{name}:nul_byte"); continue
        else:
            try:
                target.write_text(scrub_secrets(data.decode("utf-8"), secrets), encoding="utf-8")
            except UnicodeDecodeError:
                bad.append(f"{name}:invalid_utf8"); continue
        os.chmod(target, 0o644)


def _parse_result(text: str) -> Dict[str, Dict[str, str]]:
    rows: Dict[str, Dict[str, str]] = {}
    for ln in text.splitlines()[1:]:
        parts = ln.split("\t")
        if len(parts) >= 3:
            rows[parts[0]] = {"fanout": parts[1], "gate": parts[2], "branch": parts[3] if len(parts) > 3 else "-",
                              "sha": parts[4] if len(parts) > 4 else "-", "reason": parts[5] if len(parts) > 5 else ""}
    return rows


def _path_allowed(path: str, allowed: str, allow_dir: bool) -> bool:
    if not path or path.startswith("/") or ".." in path.split("/"):
        return False
    for entry in allowed.split():
        if entry.endswith("/"):
            if allow_dir and (path == entry[:-1] or path.startswith(entry)):
                return True
        elif path == entry or (allow_dir and path.startswith(entry + "/")):
            return True
    return False


def _parse_raw_z(blob: bytes) -> List[Tuple[str, str, str]]:
    parts, rows, i = blob.split(b"\0"), [], 0
    while i < len(parts):
        rec = parts[i]
        if rec.startswith(b":"):
            bits = rec[1:].decode("utf-8", "replace").split()
            path = parts[i + 1].decode("utf-8", "replace") if i + 1 < len(parts) else ""
            if len(bits) >= 5:
                rows.append((bits[0], bits[1], path))
            i += 2
            continue
        i += 1
    return rows


def _commit_msg_ok(repo: str, sha: str) -> bool:
    msg = _git(repo, ["log", "-1", "--format=%B", sha]).stdout
    hooks = _git(repo, ["config", "--get", "core.hooksPath"]).stdout.strip()
    hook_dir = Path(hooks) if hooks and Path(hooks).is_absolute() else ((Path(repo) / hooks) if hooks else Path(repo) / ".git" / "hooks")
    hook = hook_dir / "commit-msg"
    if not hook.is_file():
        return True
    fd, tmp = tempfile.mkstemp(prefix="qctl-msg-")
    os.write(fd, msg.encode("utf-8"))
    os.close(fd)
    try:
        return subprocess.run(["bash", str(hook), tmp], cwd=repo, capture_output=True, text=True, env=_clean_env()).returncode == 0
    finally:
        os.unlink(tmp)


def _verify_import(ctx: Any, repo: str, import_ref: str, base_sha: str, task: Dict[str, Any], limits: Dict[str, Any]) -> Tuple[bool, str, str, bool]:
    parents = _git(repo, ["rev-list", "--parents", "-n", "1", import_ref]).stdout.strip().split()
    if len(parents) != 2 or parents[1] != base_sha:
        return False, "parent", "", False
    import_sha = parents[0]
    raw = _git(repo, ["diff", "--raw", "--no-renames", "--no-ext-diff", "--no-textconv", "-z", f"{base_sha}..{import_ref}"], text=False)
    rows = _parse_raw_z(raw.stdout or b"")
    if not rows:
        return False, "empty_diff", import_sha, False
    allow_dir = bool(profile_rules(str(task.get("profile") or "python-actl")).get("allow_dir_scope"))
    allowed, lane, owners, tamper = str(task.get("allowed_paths") or ""), str(task.get("lane") or "standard"), merged_owner_paths(limits), False
    vfn = getattr(ctx, "verify_approval_marker", None)
    owner_ok = lane == "strict" and callable(vfn) and (vfn(str(task.get("id") or ""), str(task.get("task_sha256") or "")) is True)
    for old_mode, new_mode, path in rows:
        for mode in (old_mode, new_mode):
            if mode != "000000" and mode not in OK_MODES:
                return False, f"mode_{mode}", import_sha, True
        if not _path_allowed(path, allowed, allow_dir):
            return False, f"scope:{path}", import_sha, False
        if scope_touches_sensitive(path, owners) and not owner_ok:
            tamper = True
    if tamper:
        return False, "owner_path", import_sha, True
    if not _commit_msg_ok(repo, import_sha):
        return False, "commit_msg", import_sha, False
    return True, "ok", import_sha, False


def _write_merge_plan(out_dir: Path, repo: str, base_ref: str, base_sha: str, passed: List[Tuple[str, str]], exit_code: int, integ_fail: bool) -> None:
    blocked = (exit_code not in (0, 10, 11, 12)) or integ_fail or not passed
    lines = ["#!/usr/bin/env bash", "# Root-authored MERGE_PLAN. Review, then run by hand. Nothing here pushes.", f"# canonical repo: {repo}"]
    if blocked:
        lines += ["exit 1", f'# set -e; cd {repo} && test "$(git rev-parse {base_ref})" = {base_sha}']
        lines += [f"# git merge --no-ff {br} -m 'Merge branch {br} into {base_ref} ({tid})'" for tid, br in passed]
    else:
        lines.append(f'set -e; cd {repo} && test "$(git rev-parse {base_ref})" = {base_sha}')
        lines += [f"git merge --no-ff {br} -m 'Merge branch {br} into {base_ref} ({tid})'" for tid, br in passed]
    (out_dir / "MERGE_PLAN.sh").write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(out_dir / "MERGE_PLAN.sh", 0o755)

def send_telegram(
    session: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> bool:
    """Thin stdlib/CLI Telegram send. Monkeypatchable; no-op when notify is disabled."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    payload = dict(extra or {})
    payload.update(kwargs)
    afleet = "/root/atools/bin/afleet"
    if os.path.isfile(afleet) and os.access(afleet, os.X_OK):
        try:
            proc = subprocess.run(
                [afleet, "notify", "send", str(session), str(sha), str(text)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    token = os.environ.get("ATOOLS_TG_BOT_TOKEN") or ""
    chat = os.environ.get("ATOOLS_TG_CHAT_ID") or ""
    if not token or not chat:
        return False
    try:
        import urllib.request

        body = json.dumps(
            {
                "chat_id": chat,
                "text": str(text),
                "disable_notification": bool(payload.get("disable_notification")),
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False

def _emit_summary(wave_id: str, profile: str, exit_code: int, integ: str, rows: Dict[str, Dict[str, str]], base_sha: str, limits: Dict[str, Any]) -> None:
    if str(limits.get("default_campaign_notify", "summary")) != "summary":
        return
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1" or os.environ.get("QCTL_ROOT"):
        return
    try:
        ok_n = sum(1 for row in rows.values() if row.get("fanout") == "APPROVE" and row.get("gate") == "PASS")
        send_telegram("arouter-fleet", base_sha[:8], f"[qctl] {wave_id} exit {exit_code} ({ok_n}/{len(rows)} gated · {profile})\ninteg: {integ} · base: {base_sha[:8]}", extra={"mode": "system", "general_group": "bench_alert"})
    except Exception:
        return


def import_wave_outputs(ctx: Any, wave_id: str, meta: Dict[str, Any], limits: Dict[str, Any], worker_rc: int) -> int:
    secrets, wave_dir, out_dir = load_worker_secrets(), wave_dir_for(wave_id), Path(meta["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    camp_out, bad_files = wave_dir / "camp" / "output" / wave_id, []
    for src, dest in ((camp_out, out_dir), (wave_dir / "camp" / "bundles", out_dir / "bundles"), (wave_dir / "export", out_dir / "export")):
        if src.is_dir() and not src.is_symlink():
            fd = _open_dir(src)
            try:
                _copy_tree_from_fd(fd, dest, secrets, bad_files)
            finally:
                os.close(fd)
    result_path = out_dir / "RESULT.tsv"
    rows = _parse_result(result_path.read_text(encoding="utf-8", errors="replace") if (not bad_files and result_path.is_file()) else "")
    tasks = {t["id"]: t for t in ctx.load_pool() if t.get("wave_id") == wave_id}
    repo, base_sha, exit_code, tamper, passed = str(meta["repo"]), str(meta["base_sha"]), int(worker_rc), bool(bad_files), []
    if bad_files:
        rows = {tid: {"fanout": "ESCALATE", "gate": "FAIL", "branch": f"wip/qctl-{tid}-{t['slug']}", "sha": "-", "reason": f"root_import_rejected: corrupt_artifact({bad_files[0]})"} for tid, t in tasks.items()}
    export_dir, export_fd = wave_dir / "export", None
    if export_dir.is_dir() and not export_dir.is_symlink():
        export_fd = _open_dir(export_dir)
    try:
        salvage_ok = (not bad_files) and exit_code != 13 and not tamper
        for tid, row in list(rows.items()):
            if row.get("fanout") != "APPROVE" or row.get("gate") != "PASS":
                task = tasks.get(tid)
                if salvage_ok and task and not tamper:
                    from qctl.scheduler.salvage import salvage_failed_candidate
                    rows[tid], salv_tamper = salvage_failed_candidate(ctx, repo, wave_id, tid, row, task, limits, export_fd, base_sha)
                    tamper, exit_code = (True, 13) if salv_tamper else (tamper, exit_code)
                continue
            task = tasks.get(tid)
            if not task:
                rows[tid] = {**row, "fanout": "ESCALATE", "gate": "FAIL", "reason": "root_import_rejected: unknown_task"}
                exit_code = 13 if exit_code == 13 else 12
                continue
            branch, reason, import_sha = f"wip/qctl-{tid}-{task['slug']}", "", ""
            try:
                if export_fd is None:
                    raise ValueError("missing_export")
                blob = _read_reg(export_fd, f"{tid}.bundle", MAX_BUNDLE, min_size=1)
                fd, tmp = tempfile.mkstemp(prefix="qctl-bundle-", suffix=".bundle")
                os.write(fd, blob)
                os.close(fd)
                os.chmod(tmp, 0o600)
                try:
                    import_ref = f"refs/qctl-import/{wave_id}/{tid}"
                    if _git(repo, ["check-ref-format", f"refs/heads/{branch}"]).returncode != 0 or _git(repo, ["check-ref-format", import_ref]).returncode != 0:
                        reason, tamper = "bad_ref_format", True
                    elif _git(repo, ["-c", "core.hooksPath=/dev/null", "-c", "fetch.fsckObjects=true", "-c", "safe.bareRepository=explicit", "fetch", "--no-tags", tmp, f"refs/heads/{branch}:{import_ref}"]).returncode != 0:
                        reason = "fetch_failed"
                    else:
                        ok, why, import_sha, is_tamper = _verify_import(ctx, repo, import_ref, base_sha, task, limits)
                        if not ok:
                            reason, tamper = why, tamper or is_tamper
                        elif _git(repo, ["update-ref", f"refs/heads/{branch}", import_sha, ZERO]).returncode != 0:
                            reason, tamper = "existing_branch", True
                        else:
                            passed.append((tid, branch))
                            rows[tid] = {**row, "branch": branch, "sha": import_sha}
                        _git(repo, ["update-ref", "-d", import_ref])
                finally:
                    os.unlink(tmp)
            except (OSError, ValueError) as exc:
                reason = str(exc)
            if reason:
                rows[tid] = {"fanout": "ESCALATE", "gate": "FAIL", "branch": branch, "sha": import_sha or "-", "reason": f"root_import_rejected: {reason}"}
                if tamper or reason.startswith("mode_") or reason in ("owner_path", "existing_branch", "bad_ref_format"):
                    tamper, exit_code = True, 13
                elif exit_code != 13:
                    exit_code = 12
    finally:
        if export_fd is not None:
            os.close(export_fd)
    if tamper:
        exit_code = 13
    lines = ["tag\tfanout\tgate\tbranch\tsha\treason"] + ["\t".join([tid, r["fanout"], r["gate"], r["branch"], r["sha"], r["reason"]]) for tid, r in rows.items()]
    result_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "EXIT_CODE").write_text(f"{exit_code}\n", encoding="utf-8")
    report = (out_dir / "REPORT.txt").read_text(encoding="utf-8", errors="replace") if (out_dir / "REPORT.txt").is_file() else ""
    integ_fail = ("integration: FAIL" in report) or ("== INTEGRATION => FAIL" in report)
    _write_merge_plan(out_dir, repo, str(meta["base_ref"]), base_sha, passed, exit_code, integ_fail)
    _emit_summary(wave_id, str(meta.get("profile", "")), exit_code, "FAIL" if integ_fail else "PASS", rows, base_sha, limits)
    if (wave_dir / "work").exists():
        shutil.rmtree(wave_dir / "work", ignore_errors=True)
    from qctl.scheduler.outbox_telemetry import export_wave_diagnostics_to_outbox
    export_wave_diagnostics_to_outbox(ctx, wave_id, meta, out_dir, rows, exit_code, integ_fail, secrets)
    return exit_code
