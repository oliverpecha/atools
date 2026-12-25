"""Stage 3 oracle qualification (Q1–Q5) and lock."""
from __future__ import annotations
import ast, json, os, re, shutil, subprocess, tempfile
from pathlib import Path
from typing import Any
from actl import schemas
from actl.errors import StateIntegrityError, UsageError
from actl.guards import g3_scope, g4_tests, g5_secrets, g6_forbidden
from actl.hashing import canonical_json, file_sha256, manifest_sha256
from actl.ids import format_artifact_filename, format_artifact_id, parse_seq_from_name
from actl.layout import Layout
from actl.promote import _copy_tree_modes, _write_sprint_toml
from actl.scope import match as scope_match, parse as scope_parse
from actl.seq import read_state, reserve, update_state
from actl.sprint import load_sprint_toml
from actl.verify.runners import run_o1, run_o2
_NEEDED = ("active_spec", "active_solution_key", "active_oracle_draft")
_COV_ROW = re.compile(r"^(R[0-9]+|(?:mutants/)?[A-Za-z0-9_.-]+\.patch)\s*(?:->|→|:)\s*(.+)\Z")
_GIT_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "actl",
    "GIT_AUTHOR_EMAIL": "actl@example.test", "GIT_COMMITTER_NAME": "actl", "GIT_COMMITTER_EMAIL": "actl@example.test",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
}
def parse_coverage_map(coverage_path: Path) -> dict[str, list[str]]:
    """Parse coverage.md §3.6 maps (`->`/`→`/`:`; optional `mutants/`)."""
    out: dict[str, list[str]] = {}; seen: set[str] = set()
    for raw in Path(coverage_path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"): continue
        m = _COV_ROW.match(line)
        if not m: raise StateIntegrityError("coverage.md row rejected")
        name, proofs = m.group(1).split("/", 1)[-1], [p.strip() for p in m.group(2).split(",") if p.strip()]
        if name in seen or not proofs: raise StateIntegrityError("coverage.md row rejected")
        seen.add(name)
        if name.endswith(".patch"): out[name] = proofs
    return out
def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args]
    return subprocess.run(cmd, env=_GIT_ENV, capture_output=True, check=check)
def _require(state: dict[str, Any]) -> None:
    missing = [key for key in _NEEDED if not state.get(key)]
    if missing:
        raise StateIntegrityError("missing " + ", ".join(missing))
def _atomic_json(path: Path, doc: dict[str, Any], mode: int) -> None:
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as handle:
            handle.write(canonical_json(doc) + b"\n"); handle.flush(); os.fsync(handle.fileno())
        os.chmod(tmp, mode); os.replace(tmp, path); os.chmod(path, mode)
    finally:
        if tmp.exists():
            tmp.unlink()
def _add_worktree(repo: Path, base_sha: str) -> Path:
    parent = Path("/tmp") / f"actl-qwt-{os.getpid()}-{os.urandom(4).hex()}"; parent.mkdir()
    wt = parent / "wt"
    proc = _git(repo, "worktree", "add", "--detach", str(wt), base_sha, check=False)
    if proc.returncode != 0:
        shutil.rmtree(parent, ignore_errors=True)
        raise StateIntegrityError("worktree add failed: " + proc.stderr.decode("utf-8", errors="replace")[:400])
    return wt
def _drop_worktree(repo: Path, wt: Path) -> None:
    _git(repo, "worktree", "remove", "--force", str(wt), check=False); shutil.rmtree(wt.parent, ignore_errors=True); _git(repo, "worktree", "prune", check=False)
def _apply(wt: Path, patch: Path) -> bool:
    return _git(wt, "apply", str(patch), check=False).returncode == 0
def _verdict(rules: list[Any], path: str) -> str:
    try:
        return scope_match(rules, path)
    except ValueError:
        return "denied"
def _guards_green(wt: Path, base: str, scope_path: Path) -> bool:
    rules = scope_parse(scope_path.read_text(encoding="utf-8"))
    for _status, mode, path in g3_scope._diff_raw_paths(wt, base):
        if mode not in {"100644", "100755", "000000"} or _verdict(rules, path) in ("denied", "frozen"):
            return False
    touched = set(g4_tests._touched_test_paths(wt, base))
    cands = {rel for rel in touched if rel.endswith(".py") and (rel.startswith(("test/", "tests/")) or "/test/" in rel or "/tests/" in rel)}
    for path in (p for d in ("test", "tests") if (wt / d).is_dir() for p in (wt / d).rglob("*.py")):
        rel = path.relative_to(wt).as_posix()
        if _verdict(rules, rel) == "allowed" or rel in touched:
            cands.add(rel)
    for rel in sorted(cands):
        cand = wt / rel
        if not cand.is_file():
            return False
        try:
            tree = ast.parse(cand.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            return False
        base_text = g4_tests._git_show(wt, base, rel)
        try:
            base_count = len(g4_tests._collect_test_fns(ast.parse(base_text, filename=rel))) if base_text is not None else 0
        except SyntaxError:
            base_count = 0
        fns = g4_tests._collect_test_fns(tree)
        if len(fns) < base_count or any(g4_tests._is_hollow(fn) for fn in fns):
            return False
    cfg5 = g5_secrets.load_secrets_config()
    rules5, allows5 = list(cfg5.get("rules") or []), g5_secrets._allow_set(cfg5)
    if any(g5_secrets._scan_line(text, rules5, allows5, path or "<diff>", num) for path, num, text in g5_secrets._added_lines(wt, base)):
        return False
    cfg6 = g6_forbidden.load_forbidden_config()
    rules6, allows6 = list(cfg6.get("rules") or []), g6_forbidden._allow_rows(cfg6)
    regex_rules = [rule for rule in rules6 if rule.get("kind") == "regex"]
    ast_rules = [rule for rule in rules6 if rule.get("kind") == "ast_call"]
    for path, lines in sorted(g6_forbidden._added_by_file(wt, base).items()):
        if _verdict(rules, path) == "frozen":
            continue
        if g6_forbidden._added_regex_hit(wt, path, lines, regex_rules, allows6) is not None:
            return False
        full = wt / path
        if not path.endswith(".py") or not full.is_file():
            continue
        try:
            tree = ast.parse(full.read_text(encoding="utf-8"), filename=path)
        except SyntaxError:
            continue
        aliases, added = g6_forbidden._build_aliases(tree), set(lines)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or getattr(node, "lineno", None) is None:
                continue
            start, end = node.lineno, getattr(node, "end_lineno", node.lineno) or node.lineno
            if not (set(range(start, end + 1)) & added):
                continue
            cname = g6_forbidden._call_name(node.func, aliases)
            line_text = next((lines[n] for n in range(start, end + 1) if n in lines), "")
            if cname and any(g6_forbidden._ast_match_rule(cname, rule["id"]) and (rule["id"], path, line_text) not in allows6 for rule in ast_rules):
                return False
    return True
def _locate_proof(draft: Path, token: str) -> Path | None:
    token = token.strip().lstrip("./")
    if re.fullmatch(r"[0-9]{2}", token):
        hits = [p for p in (draft / "proofs").glob(f"{token}_*.sh") if p.is_file()]
        return hits[0] if len(hits) == 1 else None
    return next((p for p in (draft / token, draft / "proofs" / Path(token).name, draft / Path(token).name) if p.is_file()), None)
def _run_mapped(draft: Path, wt: Path, names: list[str], target_cmd: str | None = None) -> list[Any]:
    with tempfile.TemporaryDirectory(prefix="actl-q5-", dir="/tmp") as tmp:
        oracle = Path(tmp)
        (oracle / "proofs").mkdir()
        found = False
        for name in names:
            src = _locate_proof(draft, name)
            if src is None:
                return []
            found = True
            dest = oracle / "probe.sh" if src.name == "probe.sh" else oracle / "proofs" / src.name
            shutil.copy(src, dest)
        return run_o1(oracle, wt, target_cmd=target_cmd) if found else []
def _mutant_rows(wt: Path, base: str, key: Path, draft: Path, run: bool, target_cmd: str | None = None) -> list[dict[str, Any]]:
    coverage = parse_coverage_map(draft / "coverage.md") if (draft / "coverage.md").is_file() else {}
    mutant_dir = draft / "mutants"
    patches = sorted(mutant_dir.glob("*.patch")) if mutant_dir.is_dir() else []
    rows: list[dict[str, Any]] = []
    for patch in patches:
        row = {"name": patch.name, "killed": False, "apply_error": False}
        if run:
            _git(wt, "reset", "--hard", base); _git(wt, "clean", "-fd")
            if not (_apply(wt, key) and _apply(wt, patch)):
                row["apply_error"] = True
            elif coverage.get(patch.name):
                steps = _run_mapped(draft, wt, coverage[patch.name], target_cmd=target_cmd)
                row["killed"] = any(int(getattr(step, "exit_code", 0)) == 1 for step in steps)
        rows.append(row)
    return rows
def _o1_passed(steps: list[Any]) -> bool:
    return bool(steps) and all(int(step.exit_code) == 0 for step in steps)
def qualify_oracle(layout: Layout, tag: str) -> dict[str, Any]:
    state = read_state(layout, tag)
    _require(state)
    sprint = load_sprint_toml(layout, tag)
    base, sdir = str(sprint["base_sha"]), layout.sprint_dir(tag)
    draft, key = sdir / str(state["active_oracle_draft"]), sdir / str(state["active_solution_key"])
    if not draft.is_dir() or not key.is_file() or not (draft / "scope.txt").is_file():
        raise StateIntegrityError("oracle draft, solution key, or scope.txt missing")
    repo, wt = layout.target_repo, _add_worktree(layout.target_repo, base)
    try:
        null_base = "red" if any(int(step.exit_code) != 0 for step in run_o1(draft, wt, target_cmd=sprint.get("target_cmd") or None)) else "green"
        if not _apply(wt, key):
            raise StateIntegrityError("solution_key failed to apply")
        _git(wt, "add", "-A"); _git(wt, "commit", "-m", "solution_key")
        guards = "green" if _guards_green(wt, base, draft / "scope.txt") else "red"
        passed_runs = sum(_o1_passed(run_o1(draft, wt, target_cmd=sprint.get("target_cmd") or None)) for _ in range(3))
        solution_key_green = f"{passed_runs}/3"
        q4 = run_o2(wt, repo_test_cmd=sprint.get("repo_test_cmd"))
        repo_test = "green" if all(int(step.exit_code) == 0 for step in q4) else "red"
        mutants = _mutant_rows(wt, base, key, draft, guards == "green" and solution_key_green == "3/3", target_cmd=sprint.get("target_cmd") or None)
    finally:
        _drop_worktree(repo, wt)
    diagnostic = "solution_key_conflict" if guards != "green" or solution_key_green != "3/3" or repo_test != "green" else "pure_oracle_failure" if null_base != "red" or any(not row["killed"] for row in mutants) else "none"
    seq = reserve(layout, tag, "qualification")
    doc = {
        "kind": "qualification", "seq": seq, "parent": None, "id": format_artifact_id("qualification", seq),
        "oracle": str(state["active_oracle_draft"]), "spec": str(state["active_spec"]),
        "base_sha": base, "manifest_sha256": manifest_sha256(draft), "null_base": null_base,
        "solution_key_guards": guards, "solution_key_green": solution_key_green,
        "solution_key_repo_test": repo_test, "mutants": mutants, "diagnostic_case": diagnostic,
    }
    errs = schemas.validate("qualification", doc)
    if errs:
        raise StateIntegrityError(f"qualification schema: {errs}")
    _atomic_json(sdir / format_artifact_filename("qualification", seq), doc, 0o440)
    _atomic_json(sdir / f".{doc['id']}.key.json", {"sha256": file_sha256(key)}, 0o440)
    update_state(layout, tag, {"attempts": {"oracle": int(read_state(layout, tag)["attempts"]["oracle"]) + 1}})
    return doc
def _fresh_qual(sdir: Path, draft: Path, active_spec: str, base: str, key: Path) -> dict[str, Any] | None:
    best: tuple[int, Path] | None = None
    for path in sdir.glob("qualification-*.json"):
        if path.is_file(): best = max(best or (-1, path), (parse_seq_from_name(path.name) or -1, path))
    if best is None: return None
    try:
        doc = json.loads(best[1].read_text(encoding="utf-8"))
        kpath = sdir / f".{best[1].stem}.key.json"
        meta = json.loads(kpath.read_text(encoding="utf-8")) if kpath.is_file() else {}
        key_sha = file_sha256(key)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    dspec = str(doc.get("spec") or "") if isinstance(doc, dict) else ""
    dstem, astem = dspec[:-3] if dspec.endswith(".md") else dspec, active_spec[:-3] if active_spec.endswith(".md") else active_spec
    if not isinstance(doc, dict) or dstem != astem or doc.get("base_sha") != base or meta.get("sha256") != key_sha:
        return None
    if doc.get("manifest_sha256") != manifest_sha256(draft) or schemas.validate("qualification", doc):
        return None
    return doc
def lock_oracle(layout: Layout, tag: str) -> dict[str, Any]:
    decision_path = layout.outbox(tag, "architect") / "oracle-decision.json"
    if decision_path.is_file():
        try: decision = json.loads(decision_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc: raise UsageError(f"invalid oracle-decision.json: {exc}") from exc
        if isinstance(decision, dict) and decision.get("decision") == "revise_oracle":
            raise UsageError("architect decision is revise_oracle")
    state = read_state(layout, tag); _require(state)
    sdir, sprint = layout.sprint_dir(tag), load_sprint_toml(layout, tag)
    draft, key = sdir / str(state["active_oracle_draft"]), sdir / str(state["active_solution_key"])
    if not draft.is_dir():
        raise StateIntegrityError("oracle draft missing")
    qual = _fresh_qual(sdir, draft, str(state["active_spec"]), str(sprint["base_sha"]), key)
    if qual is None:
        qual = qualify_oracle(layout, tag)
        state = read_state(layout, tag)
    if qual.get("diagnostic_case") != "none":
        return {"locked": False, "route": "architect_review", "qualification": qual}
    sprint.setdefault("live_run", "none"); sprint["status"] = "frozen"
    if (errs := schemas.validate("sprint", sprint)):
        raise StateIntegrityError(f"sprint schema: {errs}")
    oseq = reserve(layout, tag, "oracle")
    oid, dest = format_artifact_id("oracle", oseq), sdir / format_artifact_id("oracle", oseq)
    _copy_tree_modes(draft, dest)
    _write_sprint_toml(layout.sprint_toml(tag), sprint)
    cseq = reserve(layout, tag, "contract")
    cid, spec_name = format_artifact_id("contract", cseq), str(state["active_spec"])
    spec_id = spec_name[:-3] if spec_name.endswith(".md") else spec_name
    contract = {
        "kind": "contract", "seq": cseq, "parent": None, "id": cid,
        "epoch": int(state.get("epoch") or 1), "base_sha": str(sprint["base_sha"]),
        "spec": {"seq": parse_seq_from_name(spec_name) or 1, "id": spec_id, "sha256": file_sha256(sdir / spec_name)},
        "oracle": {"seq": oseq, "id": oid, "manifest_sha256": manifest_sha256(dest)},
        "qual": {"seq": int(qual["seq"]), "id": str(qual["id"]), "sha256": file_sha256(sdir / f"{qual['id']}.json")},
        "sprint_sha256": file_sha256(layout.sprint_toml(tag)),
        "scope": {"path": f"{oid}/scope.txt", "sha256": file_sha256(dest / "scope.txt")},
    }
    errs = schemas.validate("contract", contract)
    if errs:
        raise StateIntegrityError(f"contract schema: {errs}")
    _atomic_json(sdir / format_artifact_filename("contract", cseq), contract, 0o440)
    update_state(layout, tag, {"active_oracle": oid, "active_oracle_draft": None, "active_contract": f"{cid}.json", "status": "running", "active_stage": "implementer"})
    return {"locked": True, "oracle": oid, "contract": contract}
