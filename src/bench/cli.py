"""CLI entrypoint for abench (validate, probe, run, status, stop, index)."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from .adapters import ADAPTER_REGISTRY
from .indexer import build_suite_index, default_index_path
from .probe import run_probe
from .runner import BenchmarkRunner, utc_now
from .schema import load_manifest, sha256_file, validate_suite_schema

REPO_DIR = Path(__file__).resolve().parents[2]


def _print_doc(filename: str) -> int:
    doc = REPO_DIR / "docs" / "guide" / filename
    if not doc.is_file():
        print(f"ERROR: documentation file not found: {doc}", file=sys.stderr)
        return 1
    print(doc.read_text(encoding="utf-8", errors="replace"))
    return 0


def _tmux_session_alive(sess: str) -> bool:
    if not shutil.which("tmux"):
        return False
    return (
        subprocess.run(
            ["tmux", "has-session", "-t", sess],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def _discover_suite_ids() -> List[str]:
    found = set()
    if shutil.which("tmux"):
        res = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            for ln in res.stdout.splitlines():
                ln = ln.strip()
                if ln.startswith("abench-"):
                    found.add(ln[len("abench-"):])
    for cand in Path("/tmp").glob("abench-*"):
        if cand.is_dir():
            found.add(cand.name[len("abench-"):])
    return sorted(found)


def _resolve_work_and_out_dirs(suite_ref: str) -> tuple[str, Path, Optional[Path]]:
    p = Path(suite_ref)
    if p.is_file():
        suite = load_manifest(p)
        return suite.suite_id, Path(suite.work_dir), Path(suite.output_dir)
    suite_id = suite_ref[len("abench-"):] if suite_ref.startswith("abench-") else suite_ref
    work = Path(f"/tmp/abench-{suite_id}")
    out_dir: Optional[Path] = None
    meta_file = work / "suite_meta.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("output_dir"):
                out_dir = Path(str(meta["output_dir"]))
        except Exception:
            pass
    return suite_id, work, out_dir


def _kill_descendant_pids(root_pids: List[int]) -> None:
    """Terminate all descendant processes of root_pids using /proc (Linux) or pgrep."""
    if not root_pids:
        return
    children: Dict[int, List[int]] = {}
    proc_root = Path("/proc")
    if proc_root.is_dir():
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat_txt = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                rparen = stat_txt.rfind(")")
                if rparen == -1:
                    continue
                fields = stat_txt[rparen + 2 :].split()
                ppid = int(fields[1])
                children.setdefault(ppid, []).append(pid)
            except Exception:
                continue
    to_kill: List[int] = []
    stack = list(root_pids)
    seen = set(root_pids)
    while stack:
        cur = stack.pop()
        for ch in children.get(cur, ()):
            if ch not in seen:
                seen.add(ch)
                to_kill.append(ch)
                stack.append(ch)
    to_kill.extend(root_pids)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in to_kill:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                pass
        if sig == signal.SIGTERM:
            time.sleep(0.3)


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        suite = load_manifest(Path(args.suite))
    except Exception as exc:
        print(f"ERROR: failed to load manifest: {exc}", file=sys.stderr)
        return 1

    errors = validate_suite_schema(suite)
    if suite.artifact:
        ap = Path(suite.artifact.path)
        if not ap.exists():
            errors.append(f"Missing artifact: {ap}")
        elif suite.artifact.expected_sha256:
            got = sha256_file(ap)
            if got != suite.artifact.expected_sha256:
                errors.append(f"SHA mismatch: got={got} expected={suite.artifact.expected_sha256}")
            else:
                print(f"  [OK] artifact SHA-256 verified: {ap} ({got[:12]}...)")
    for spec in suite.runs:
        cls = ADAPTER_REGISTRY.get(spec.adapter)
        if not cls:
            errors.append(f"{spec.slug}: unknown adapter '{spec.adapter}'")
            continue
        ok, msg = cls().preflight(spec)
        print(f"  [{'OK' if ok else 'WARN'}] {spec.slug} ({spec.adapter}): {msg}")
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Suite '{suite.suite_id}' validated ({len(suite.runs)} runs).")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    suite = load_manifest(Path(args.suite))
    only = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    rc, lines = run_probe(suite, only_slugs=only, live_ping=bool(args.ping))
    for ln in lines:
        print(ln)
    return rc


def cmd_run(args: argparse.Namespace) -> int:
    suite_path = Path(args.suite).resolve()
    suite = load_manifest(suite_path)
    schema_errs = validate_suite_schema(suite)
    if schema_errs:
        for e in schema_errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    only = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    if only:
        known = {r.slug for r in suite.runs}
        unknown = sorted(set(only) - known)
        if unknown:
            print(
                f"ERROR: unknown --only slug(s): {', '.join(unknown)} "
                f"(available: {', '.join(sorted(known))})",
                file=sys.stderr,
            )
            return 1
    selected = [r for r in suite.runs if not only or r.slug in only]

    if args.dry_run:
        print(
            f"DRY-RUN suite={suite.suite_id} output_dir={suite.output_dir} "
            f"work_dir={suite.work_dir} selected={len(selected)}/{len(suite.runs)}"
        )
        for i, r in enumerate(selected, 1):
            pre = f" [PRE-FILTERED {r.pre_filtered_status}]" if r.pre_filtered_status else ""
            print(f"  {i}. {r.slug} | {r.adapter} | {r.model} | mode={r.mode} | params={r.params}{pre}")
        return 0

    if args.detach:
        sess = f"abench-{suite.suite_id}"
        if not shutil.which("tmux"):
            print("ERROR: tmux required for --detach", file=sys.stderr)
            return 1
        if _tmux_session_alive(sess):
            print(f"ERROR: tmux session '{sess}' is already running (use `abench status {suite.suite_id}` or `abench stop {suite.suite_id}`)", file=sys.stderr)
            return 1
        work = Path(suite.work_dir)
        work.mkdir(parents=True, exist_ok=True)
        log_file = work / "queue.log"
        src_dir = str(REPO_DIR / "src")
        inner = [sys.executable, "-m", "bench.cli", "run", str(suite_path)]
        if args.only:
            inner.extend(["--only", args.only])
        if args.force:
            inner.append("--force")
        quoted_cmd = " ".join(shlex.quote(x) for x in inner)
        shell_cmd = (
            f"PYTHONPATH={shlex.quote(src_dir)}:${{PYTHONPATH:-}} "
            f"{quoted_cmd} 2>&1 | tee -a {shlex.quote(str(log_file))}"
        )
        subprocess.run(["tmux", "new-session", "-d", "-s", sess, "bash", "-lc", shell_cmd], check=True)
        print(f"Launched detached tmux session: {sess} (log: {log_file})")
        return 0

    return BenchmarkRunner(suite).run(only_slugs=only, force=args.force)


def _print_single_status(suite_ref: str) -> int:
    suite_id, work, out_dir = _resolve_work_and_out_dirs(suite_ref)
    sess = f"abench-{suite_id}"
    alive = _tmux_session_alive(sess)
    print(f"=== QUEUE ({sess}): {'ALIVE' if alive else 'DONE'} ===")

    stop_candidates = [work / "BENCH_STOPPED.md"]
    if out_dir:
        stop_candidates.insert(0, out_dir / "BENCH_STOPPED.md")
    for sf in stop_candidates:
        if sf.is_file():
            print("!" * 64)
            print(f"!!! SYSTEMIC HARD STOP DETECTED: {sf}")
            print("!" * 64)
            print(sf.read_text(encoding="utf-8", errors="replace").strip())
            print("!" * 64)
            break

    state = work / "state.txt"
    if state.is_file():
        print("--- STATE ---")
        print(state.read_text(encoding="utf-8", errors="replace").strip())
    else:
        print(f"No state.txt found in {work}")

    jsonl = work / "results.jsonl"
    if jsonl.is_file():
        latest: Dict[str, dict] = {}
        for ln in jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                rec = json.loads(ln)
                if isinstance(rec, dict) and rec.get("slug"):
                    latest[str(rec["slug"])] = rec
            except json.JSONDecodeError:
                continue
        if latest:
            pass_n = sum(1 for r in latest.values() if r.get("status") == "PASS" or (r.get("passed") and r.get("status") != "SKIP"))
            skip_n = sum(1 for r in latest.values() if r.get("status") == "SKIP")
            fail_n = sum(1 for r in latest.values() if r.get("status") == "FAIL" or (not r.get("passed") and r.get("status") not in ("404", "SKIP")))
            pre_n = sum(1 for r in latest.values() if r.get("status") == "404")
            print(f"--- RESULTS SUMMARY ({pass_n} PASS, {skip_n} SKIP, {fail_n} FAIL, {pre_n} 404) ---")
            for slug, rec in latest.items():
                st = rec.get("status") or ("PASS" if rec.get("passed") else "FAIL")
                el = rec.get("elapsed_sec", 0)
                rsn = rec.get("reason", "")
                print(f"  {slug}: {st} ({el}s) {rsn}")

    log = work / "queue.log"
    if log.is_file():
        print("--- LAST 15 LOG LINES ---")
        print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    if args.suite_id:
        return _print_single_status(args.suite_id)
    suites = _discover_suite_ids()
    if not suites:
        print("No active or recent abench suites found.")
        return 0
    for sid in suites:
        _print_single_status(sid)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    suite_id, work, _ = _resolve_work_and_out_dirs(args.suite_id)
    sess = f"abench-{suite_id}"
    if not shutil.which("tmux"):
        print("ERROR: tmux not found on PATH", file=sys.stderr)
        return 1
    if not _tmux_session_alive(sess):
        print(f"Session '{sess}' is not running.")
        return 0

    pane_res = subprocess.run(
        ["tmux", "list-panes", "-t", sess, "-F", "#{pane_pid}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    pane_pids = [int(p.strip()) for p in (pane_res.stdout or "").splitlines() if p.strip().isdigit()]
    _kill_descendant_pids(pane_pids)
    subprocess.run(["tmux", "kill-session", "-t", sess], check=False)

    work.mkdir(parents=True, exist_ok=True)
    (work / "state.txt").write_text(
        f"UPDATED_UTC={utc_now()}\nSTATE=STOPPED_BY_USER\nSTAGE=STOPPED_BY_USER\n",
        encoding="utf-8",
    )
    print(f"Stopped detached benchmark session: {sess}")
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    suite = load_manifest(Path(args.suite))
    out_md = None if args.dry_run else (Path(args.out) if args.out else default_index_path(suite))
    out_jsonl = None if args.dry_run else (Path(suite.work_dir) / "index_results.jsonl")
    md_text, rows, written = build_suite_index(suite, out_md_path=out_md, write_jsonl_path=out_jsonl)
    if args.dry_run:
        print(md_text)
    else:
        print(f"Wrote index ({len(rows)} runs): {written}")
        if out_jsonl:
            print(f"Wrote machine-readable summary: {out_jsonl}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("--guide", "guide") for a in raw_argv):
        return _print_doc("abench_guide.md")
    if any(a in ("--readme", "readme") for a in raw_argv):
        return _print_doc("abench_readme.md")

    p = argparse.ArgumentParser(
        prog="abench",
        description="Extensible multi-engine LLM & agent benchmarking CLI (zero orchestrator tokens)",
    )
    p.add_argument("--guide", action="store_true", help="Print operator guide (docs/guide/abench_guide.md)")
    p.add_argument("--readme", action="store_true", help="Print maintainer contract (docs/guide/abench_readme.md)")
    sub = p.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("validate", help="Validate suite manifest, artifact SHA, and adapter preflight")
    pv.add_argument("suite", help="Path to suite .yaml or .json manifest")
    pv.set_defaults(func=cmd_validate)

    pp = sub.add_parser("probe", help="Preflight SHA/404/adapter checks + optional live arithmetic ping")
    pp.add_argument("suite", help="Path to suite .yaml or .json manifest")
    pp.add_argument("--only", default="", help="Comma-separated run slugs")
    pp.add_argument("--ping", action="store_true", help="Run live lightweight arithmetic ping per model")
    pp.set_defaults(func=cmd_probe)

    pr = sub.add_parser("run", help="Run benchmark suite sequentially (auto-resumes on PASS)")
    pr.add_argument("suite", help="Path to suite .yaml or .json manifest")
    pr.add_argument("--detach", action="store_true", help="Launch inside detached tmux session abench-<suite_id>")
    pr.add_argument("--only", default="", help="Comma-separated run slugs")
    pr.add_argument("--force", action="store_true", help="Re-run even if PASS report exists")
    pr.add_argument("--dry-run", action="store_true", help="Print execution plan with zero side effects")
    pr.set_defaults(func=cmd_run)

    ps = sub.add_parser("status", help="Show queue liveness, state, stop banner, results summary, and log tail")
    ps.add_argument("suite_id", nargs="?", default=None, help="Suite ID or manifest path (optional: discovers active suites)")
    ps.set_defaults(func=cmd_status)

    pst = sub.add_parser("stop", help="Terminate detached tmux benchmark session and child processes")
    pst.add_argument("suite_id", help="Suite ID or manifest path")
    pst.set_defaults(func=cmd_stop)

    pi = sub.add_parser("index", help="Regenerate Markdown batch index and JSONL summary from output_dir")
    pi.add_argument("suite", help="Path to suite .yaml or .json manifest")
    pi.add_argument("--out", default="", help="Custom output path for Markdown index")
    pi.add_argument("--dry-run", action="store_true", help="Print index to stdout without writing files")
    pi.set_defaults(func=cmd_index)

    args = p.parse_args(raw_argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
