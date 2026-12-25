"""actl dispatch-impl subcommand (S1-R9)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from actl.errors import EnvError, StateIntegrityError, UsageError
from actl.hashing import file_sha256
from actl.ids import format_session_name, slug_from_tag, validate_session_name
from actl.layout import Layout
from actl.schemas import validate
from actl.seq import read_state, reserve, update_state
from actl.session import (
    _sprint_session_dir,
    archive_session_log,
    compute_wait_timeout,
    session_is_active,
    session_meta,
    start_session,
    wait_session,
)
from actl.sprint import load_sprint_toml
from actl.verify import verify_impl

REPO_ROOT = Path(__file__).resolve().parents[2]


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("dispatch-impl", help="Dispatch an implementer attempt")
    p.add_argument("--sprint", required=True)
    p.add_argument("--mode", choices=("detach", "foreground"), default="detach")
    p.add_argument("--tier", choices=("cheap", "balanced", "smart"), default="balanced")
    p.add_argument("--engine", default="")
    p.add_argument("--no-run", action="store_true")
    p.add_argument("--strict-tripwire", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=handler)


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_SYSTEM"] = "/dev/null"
    return env


def _stage_inbox_file(src: Path, dst: Path) -> None:
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    shutil.copy2(src, dst)
    os.chmod(dst, 0o440)


def handler(args: argparse.Namespace, layout: Layout) -> int:
    tag = args.sprint
    state = read_state(layout, tag)
    sprint = load_sprint_toml(layout, tag)

    # Active session guard (Option C: systemd / tmux / ledger)
    for sess in state.get("tmux_sessions") or []:
        if session_is_active(sess):
            raise UsageError(f"live tmux session already recorded for sprint: {sess}")

    contract_name = state["active_contract"]
    contract = json.loads((layout.sprint_dir(tag) / contract_name).read_text(encoding="utf-8"))
    base_sha = contract["base_sha"]

    seq = reserve(layout, tag, "implementer")
    ws = layout.workspace(f"implementer-{seq:03d}", tag)
    if ws.exists():
        shutil.rmtree(ws)
    ws.parent.mkdir(parents=True, exist_ok=True)

    env = _git_env()
    subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "clone",
            "-q",
            "--local",
            "--no-hardlinks",
            str(layout.target_repo),
            str(ws),
        ],
        check=True,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(ws),
            "-c",
            "core.hooksPath=/dev/null",
            "checkout",
            "-q",
            "-B",
            f"wip/{seq:03d}",
            base_sha,
        ],
        check=True,
        env=env,
        stdin=subprocess.DEVNULL,
    )

    # Install hooks (S1A-15).
    hooks_src = REPO_ROOT / "hooks"
    hooks_dst = ws / ".git" / "hooks"
    hooks_dst.mkdir(parents=True, exist_ok=True)
    for hname in ("pre-commit", "commit-msg"):
        src = hooks_src / hname
        dst = hooks_dst / hname
        if src.is_file():
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755)
    # Candidate workspaces enforce WI header only (P-S1-16 one-liner commits).
    wi_only = (
        "#!/usr/bin/env bash\n"
        "set -u\n"
        "MSG_FILE=\"${1:-}\"\n"
        "if [[ -z \"$MSG_FILE\" || ! -f \"$MSG_FILE\" ]]; then\n"
        "  echo \"COMMIT_REJECTED errors=1\" >&2\n"
        "  exit 1\n"
        "fi\n"
        "FIRST_LINE=$(head -n 1 \"$MSG_FILE\" | tr -d '\\r')\n"
        "if [[ \"$FIRST_LINE\" =~ ^Merge\\  || \"$FIRST_LINE\" =~ ^Revert\\ \\\" ]]; then\n"
        "  exit 0\n"
        "fi\n"
        "HEADER_RE='^([a-z]+)\\(([a-z0-9_-]+)\\): ([^ ].*) \\((WI-[A-Za-z0-9_-]+)\\)$'\n"
        "if [[ ! \"$FIRST_LINE\" =~ $HEADER_RE ]]; then\n"
        "  echo \"COMMIT_REJECTED errors=1\" >&2\n"
        "  echo \"E_HEADER: Header must match <type>(<scope>): <summary> (WI-<id>)\" >&2\n"
        "  exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    (hooks_dst / "commit-msg").write_text(wi_only, encoding="utf-8")
    os.chmod(hooks_dst / "commit-msg", 0o755)
    subprocess.run(
        ["git", "-C", str(ws), "config", "--unset-all", "core.hooksPath"],
        check=False,
        env=env,
        capture_output=True,
    )

    inbox = layout.inbox(tag, "implementer")
    inbox.mkdir(parents=True, exist_ok=True)
    outbox = layout.outbox(tag, "implementer")
    outbox.mkdir(parents=True, exist_ok=True)

    sprint_dir = layout.sprint_dir(tag)
    _stage_inbox_file(sprint_dir / state["active_spec"], inbox / state["active_spec"])
    # Also stage common names expected by proofs
    if state["active_spec"] != "spec-001.md" and (sprint_dir / "spec-001.md").is_file():
        pass
    # proofs look for spec-001.md specifically
    spec_src = sprint_dir / state["active_spec"]
    _stage_inbox_file(spec_src, inbox / Path(state["active_spec"]).name)
    if Path(state["active_spec"]).name != "spec-001.md":
        _stage_inbox_file(spec_src, inbox / "spec-001.md")

    _stage_inbox_file(sprint_dir / contract_name, inbox / contract_name)
    if contract_name != "contract-005.json":
        _stage_inbox_file(sprint_dir / contract_name, inbox / "contract-005.json")

    if sprint.get("solution_key_exposure") == "full" and state.get("active_solution_key"):
        sk_name = state["active_solution_key"]
        sk_src = sprint_dir / sk_name
        if not sk_src.is_file():
            # solution_key may live as oracle solution_key.patch or records copy
            alt = sprint_dir / "solution_key.patch"
            sk_src = alt if alt.is_file() else sk_src
        if sk_src.is_file():
            _stage_inbox_file(sk_src, inbox / "solution_key.patch")

    attempt = {
        "seq": seq,
        "branch": f"wip/{seq:03d}",
        "sprint_tag": tag,
        "contract": contract_name,
        "spec": state["active_spec"],
    }
    if validate("attempt", attempt):
        raise UsageError(f"invalid attempt.json: {attempt}")
    attempt_path = inbox / "attempt.json"
    if attempt_path.exists():
        attempt_path.unlink()
    attempt_path.write_text(json.dumps(attempt, indent=2) + "\n", encoding="utf-8")
    os.chmod(attempt_path, 0o440)

    slug = slug_from_tag(tag)
    session_name = format_session_name("impl", slug, seq, tag)
    if not validate_session_name(session_name):
        raise UsageError(f"generated invalid session name: {session_name}")

    closure_path = outbox / "closure.json"
    result = {
        "sprint_tag": tag,
        "seq": seq,
        "session_name": session_name,
        "worktree": str(ws),
        "inputs_dir": str(inbox),
        "closure_path": str(closure_path),
        "mode": args.mode,
        "no_run": bool(args.no_run),
        "verification_id": None,
        "exit_code": 0,
    }

    if args.no_run:
        if args.json:
            print(json.dumps(result, indent=2))
        return 0

    instruction = (
        "Read ../../mailboxes/implementer/inbox/ for attempt.json, spec, contract, "
        "optional solution_key.patch and prior_attempt.json. "
        "Commit on branch wip/NNN, verify git status, and write "
        "../../mailboxes/implementer/outbox/closure.json."
    )
    wall = ((sprint.get("hard_cap") or {}).get("implementer") or {}).get("wall_clock", "45m")

    # Parent+child lockstep: router.process readers (wait/archive/verify) still
    # honor the parent os.environ until S4-E1a. Bind the sprint ledger for the
    # whole start->wait->archive->verify window, then restore (pytest tripwire).
    ledger = _sprint_session_dir(ws)
    if ledger is None:
        ledger = layout.runs_dir(tag).parent / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    _had_session_dir = "ATOOLS_SESSION_DIR" in os.environ
    _prev_session_dir = os.environ.get("ATOOLS_SESSION_DIR")
    os.environ["ATOOLS_SESSION_DIR"] = str(ledger)
    try:
        try:
            start_session(
                session_name,
                ws,
                instruction,
                mode=args.mode,
                tier=args.tier,
                engine=args.engine,
                wall_clock=wall,
            )
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        except RuntimeError as exc:
            raise EnvError(str(exc)) from exc

        update_state(
            layout,
            tag,
            {"tmux_sessions": list(state.get("tmux_sessions") or []) + [session_name]},
        )

        timeout_s = compute_wait_timeout(sprint)
        try:
            info = wait_session(session_name, timeout_s=timeout_s)
        except RuntimeError as exc:
            raise EnvError(str(exc)) from exc

        log_sha = archive_session_log(layout, tag, seq, session_name)
        if log_sha:
            info["log_sha256"] = log_sha

        try:
            from actl.escalation import enforce_family_diversity, record_session_row

            row = record_session_row(
                layout,
                tag,
                seq=seq,
                session=session_name,
                role="implementer",
                exit_code=info.get("exit_code") if isinstance(info.get("exit_code"), int) else None,
            )
            if row.get("model_family"):
                enforce_family_diversity(layout, tag, "implementer", row["model_family"])
        except StateIntegrityError:
            raise
        except Exception:
            pass

        # Remove from tmux_sessions
        st = read_state(layout, tag)
        sessions = [s for s in (st.get("tmux_sessions") or []) if s != session_name]
        update_state(layout, tag, {"tmux_sessions": sessions})

        # Closure from outbox only (D-42)
        cpath = closure_path if closure_path.is_file() else None
        ver = verify_impl(
            layout,
            tag,
            closure_path=cpath,
            worktree=ws,
            session_info=info,
            strict_tripwire=bool(args.strict_tripwire),
        )
        result["verification_id"] = ver.get("id")
        if ver.get("halt") is not None:
            result["exit_code"] = 3
            cli_rc = 3
        else:
            result["exit_code"] = ver.get("exit_code") or 0
            cli_rc = 0 if ver.get("exit_code") == 0 else 1

        if args.json:
            print(json.dumps(result, indent=2))
        return cli_rc
    finally:
        if _had_session_dir:
            os.environ["ATOOLS_SESSION_DIR"] = _prev_session_dir or ""
        else:
            os.environ.pop("ATOOLS_SESSION_DIR", None)
