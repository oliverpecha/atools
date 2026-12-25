"""Sprint lifecycle: graph defaults, target init, create_sprint."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import tomllib

from actl.hashing import file_sha256
from actl.ids import mint_sprint_tag, validate_slug
from actl.layout import Layout
from actl import seq

REPO_ROOT = Path(__file__).resolve().parents[2]

SESSIONS_HEADER = (
    "seq\tsession\trole\tengine\tmodel\tmodel_family\tturns\ttool_calls\ttokens\t"
    "cost_usd\texit_code\taccepted_items\tescalation_alerts_sent\n"
)


def load_graph_defaults(config_path: Path | str | None = None) -> dict[str, Any]:
    if config_path is None:
        config_path = REPO_ROOT / "config" / "graph.toml"
    p = Path(config_path)
    if not p.is_file():
        raise FileNotFoundError(str(p))
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid graph.toml: {exc}") from exc


def load_sprint_toml(layout: Layout, tag: str) -> dict[str, Any]:
    from actl.errors import StateIntegrityError

    p = layout.sprint_toml(tag)
    if not p.is_file():
        raise FileNotFoundError(str(p))
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid sprint.toml: {exc}") from exc
    if "repo" in data and data["repo"] != layout.repo:
        raise StateIntegrityError(
            f"sprint.repo {data['repo']!r} != layout.repo {layout.repo!r}"
        )
    return data


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_SYSTEM"] = "/dev/null"
    return env


def _is_git_repo(target: str) -> bool:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            cwd=target if Path(target).exists() else None,
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=30,
        )
        if r.returncode == 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        r = subprocess.run(
            ["git", "ls-remote", target],
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=60,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _origin_url(repo: Path) -> str | None:
    r = subprocess.run(
        ["git", "-C", str(repo), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def init_target(layout: Layout, target: str) -> Path:
    if not isinstance(target, str) or not target or "\x00" in target:
        raise ValueError("Invalid target")
    if not _is_git_repo(target):
        raise ValueError("Not a git repository")
    target_norm = str(Path(target).resolve()) if Path(target).exists() else target
    if layout.target_repo.exists():
        git_dir = layout.target_repo / ".git"
        if git_dir.exists():
            origin = _origin_url(layout.target_repo)
            if origin is not None:
                try:
                    origin_resolved = str(Path(origin).resolve()) if Path(origin).exists() else origin
                except OSError:
                    origin_resolved = origin
                if origin_resolved == target_norm or origin == target_norm:
                    return layout.target_repo
                # also compare resolved paths
                if Path(target).exists() and Path(origin).exists():
                    if Path(origin).resolve() == Path(target).resolve():
                        return layout.target_repo
        raise ValueError("target_repo already exists with a different origin")
    layout.ensure_base_tree()
    if Path(target).exists():
        cmd = [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "clone",
            "-q",
            "--local",
            "--no-hardlinks",
            target_norm,
            str(layout.target_repo),
        ]
    else:
        cmd = [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "clone",
            "-q",
            target,
            str(layout.target_repo),
        ]
    r = subprocess.run(cmd, capture_output=True, text=True, env=_git_env())
    if r.returncode != 0:
        raise ValueError(f"git clone failed: {r.stderr.strip()}")
    return layout.target_repo


def _format_sprint_toml(
    tag: str,
    base_sha: str,
    status: str,
    spec_source: str,
    defaults: dict[str, Any],
    live_run_line: str = "",
    repo: str = "target-repo",
) -> str:
    ma = defaults["max_attempts"]
    hc = defaults.get("hard_cap", {}).get("implementer", {})
    ort = defaults.get("owner_review_triggers", [])
    if ort:
        # rare in Stage 0A draft path; keep simple empty-list formatting for defaults
        items = ", ".join(f'"{x}"' for x in ort)
        ort_line = f"owner_review_triggers = [{items}]"
    else:
        ort_line = "owner_review_triggers = []"
    return (
        f'sprint_tag = "{tag}"\n'
        f'base_sha = "{base_sha}"\n'
        f'repo = "{repo}"\n'
        f'status = "{status}"\n'
        f'spec_source = "{spec_source}"\n'
        f"after = []\n"
        f"{live_run_line}"
        f'approval_live_run = "{defaults["approval_live_run"]}"\n'
        f'solution_key_exposure = "{defaults["solution_key_exposure"]}"\n'
        f"{ort_line}\n"
        f"min_attempts_before_block = {defaults['min_attempts_before_block']}\n"
        f"max_epochs = {defaults['max_epochs']}\n"
        f'repo_test_cmd = "{defaults["repo_test_cmd"]}"\n'
        f"\n"
        f"[max_attempts]\n"
        f"oracle = {ma['oracle']}\n"
        f"implementer = {ma['implementer']}\n"
        f"live = {ma['live']}\n"
        f"curator = {ma['curator']}\n"
        f"\n"
        f"[hard_cap.implementer]\n"
        f'wall_clock = "{hc.get("wall_clock", "45m")}"\n'
        + (f"turns = {hc['turns']}\n" if "turns" in hc else "")
    )


def create_sprint(
    layout: Layout, slug: str, spec_path: Path | str | None = None
) -> dict[str, Any]:
    if not validate_slug(slug):
        raise ValueError(f"Invalid slug: {slug!r}")
    sp: Path | None = None
    if spec_path is not None:
        sp = Path(spec_path)
        if not sp.is_file():
            raise FileNotFoundError(f"Spec file not found: {spec_path}")
    if not (layout.target_repo / ".git").exists():
        raise FileNotFoundError("Target repo not initialized")
    tag = mint_sprint_tag(slug)
    if layout.sprint_dir(tag).exists():
        raise ValueError(f"Sprint already exists: {tag}")
    target = str(layout.target_repo)
    default_ref = None
    r_sym = subprocess.run(
        ["git", "-C", target, "symbolic-ref", "refs/remotes/origin/HEAD"],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if r_sym.returncode == 0 and r_sym.stdout.strip():
        default_ref = r_sym.stdout.strip()
    else:
        for candidate in ("refs/heads/main", "refs/heads/master"):
            r_cand = subprocess.run(
                ["git", "-C", target, "rev-parse", "--verify", candidate],
                capture_output=True,
                text=True,
                env=_git_env(),
            )
            if r_cand.returncode == 0 and r_cand.stdout.strip():
                default_ref = candidate
                break

    ref_to_resolve = default_ref if default_ref else "HEAD"
    r = subprocess.run(
        ["git", "-C", target, "rev-parse", ref_to_resolve],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if r.returncode != 0:
        raise ValueError("Failed to resolve base_sha")
    base_sha = r.stdout.strip()
    defaults = dict(load_graph_defaults())
    defaults["repo_test_cmd"] = _detect_repo_test_cmd(
        target, base_sha, str(defaults["repo_test_cmd"])
    )
    layout.ensure_sprint_tree(tag)
    layout.sessions_file(tag).write_text(SESSIONS_HEADER, encoding="utf-8")
    run_id = "run-" + hashlib.sha256(tag.encode("utf-8")).hexdigest()[:12]
    state: dict[str, Any] = {
        "active_contract": None,
        "active_oracle": None,
        "active_oracle_draft": None,
        "active_solution_key": None,
        "active_spec": None,
        "active_stage": None,
        "attempts": {"curator": 0, "implementer": 0, "live": 0, "oracle": 0},
        "closures_submitted": 0,
        "epoch": 1,
        "grants": {"curator": 0, "implementer": 0, "live": 0, "oracle": 0},
        "hard_caps_tripped": 0,
        "repo": layout.repo,
        "run_id": run_id,
        "seq": 0,
        "sprint_tag": tag,
        "status": "draft",
        "tmux_sessions": [],
    }
    from actl.hashing import canonical_json

    layout.state_file(tag).write_bytes(canonical_json(state) + b"\n")

    if sp is not None:
        seq_num = seq.reserve(layout, tag, "spec")
        dest = layout.sprint_dir(tag) / "spec-001.md"
        dest.write_bytes(sp.read_bytes())
        meta = {
            "kind": "spec",
            "seq": 1,
            "parent": None,
            "sha256": file_sha256(sp),
        }
        (layout.sprint_dir(tag) / "spec-001.md.meta.json").write_text(
            json.dumps(meta, indent=2) + "\n", encoding="utf-8"
        )
        state = seq.update_state(
            layout,
            tag,
            {
                "active_spec": "spec-001.md",
            },
        )
        # note: update_state cannot set seq; reserve already set it
        spec_source = "imported"
        active_spec: str | None = "spec-001.md"
    else:
        spec_source = "architect_qna"
        active_spec = None
        seq_num = 0

    toml_text = _format_sprint_toml(
        tag,
        base_sha,
        "draft",
        spec_source,
        defaults,
        live_run_line="",
        repo=layout.repo,
    )
    layout.sprint_toml(tag).write_text(toml_text, encoding="utf-8")

    return {
        "sprint_tag": tag,
        "slug": slug,
        "base_sha": base_sha,
        "sprint_dir": str(layout.sprint_dir(tag)),
        "mailboxes_dir": str(layout.mailboxes(tag)),
        "spec_source": spec_source,
        "active_spec": active_spec,
        "seq": seq_num,
    }


def _detect_repo_test_cmd(target: str, base_sha: str, default: str) -> str:
    r = subprocess.run(
        ["git", "-C", target, "ls-tree", "--name-only", base_sha],
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if r.returncode != 0:
        return default
    names = {ln.strip() for ln in r.stdout.splitlines() if ln.strip()}
    if "tests" in names and "test" not in names:
        if "src" in names:
            return "python3 -m pytest -o pythonpath=src tests -q -rf"
        return "python3 -m pytest tests -q -rf"
    return default


def _tmux_session_alive(name: str) -> bool:
    try:
        proc = subprocess.run(
            ["tmux", "has-session", "-t", name],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _has_green_verification(layout: Layout, tag: str) -> bool:
    runs = layout.runs_dir(tag)
    if not runs.is_dir():
        return False
    for path in runs.glob("verification-*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            continue
        if isinstance(doc, dict) and doc.get("exit_code") == 0:
            return True
    return False


def close_sprint(
    layout: Layout, tag: str, *, force: bool = False, prune_workspaces: bool = False
) -> dict[str, Any]:
    with seq.state_lock(layout, tag):
        state = seq.read_state(layout, tag)
        for sess in list(state.get("tmux_sessions") or []):
            if _tmux_session_alive(str(sess)):
                raise ValueError(f"tmux session still alive: {sess}")
        if not force and state.get("status") != "done" and not _has_green_verification(
            layout, tag
        ):
            raise ValueError(
                "sprint is not done and has no green verification; pass force=True"
            )
        state = seq.update_state(
            layout,
            tag,
            {"status": "done", "active_stage": "closeout", "tmux_sessions": []},
        )
        if prune_workspaces:
            ws_root = layout.runs_dir(tag).parent / "workspaces"
            if ws_root.is_dir():
                for child in ws_root.iterdir():
                    if child.is_dir() and child.name.startswith("implementer-"):
                        shutil.rmtree(child)
        return state
