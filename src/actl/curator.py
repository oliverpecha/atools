"""Stage 5 curator wiring: contract-tag pin, curator-inputs staging, E1.4–E1.6."""
from __future__ import annotations
import json, os, re, shlex, shutil, subprocess, tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence
from actl.closeout import closeout_sprint
from actl.curation_checks import CheckResult, GraduatedProof, list_plan_pairs, parse_graduated_proofs, run_static_curation_checks
from actl.errors import StateIntegrityError, UsageError
from actl.escalation import emit_escalation
from actl.hashing import canonical_json, file_sha256
from actl.ids import parse_seq_from_name, validate_sprint_tag
from actl.layout import Layout
from actl.qualify import parse_coverage_map
from actl.routing import route
from actl.seq import read_state, update_state
from actl.sprint import load_sprint_toml

_GIT_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "actl",
            "GIT_AUTHOR_EMAIL": "actl@example.test", "GIT_COMMITTER_NAME": "actl", "GIT_COMMITTER_EMAIL": "actl@example.test"}
_DIFF_GIT, _PLUS, _SEQ = re.compile(r"^diff --git a/(.+) b/(.+)$"), re.compile(r"^\+\+\+ (?:b/)?(.+)$"), re.compile(r"-([0-9]{3,})\.json\Z")

def _fail(cid: str, *errors: str, **kw: Any) -> CheckResult: return CheckResult(ok=False, check_id=cid, errors=tuple(errors), **kw)
def _ok(cid: str, **kw: Any) -> CheckResult: return CheckResult(ok=True, check_id=cid, **kw)
def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args],
                          env=_GIT_ENV, capture_output=True, text=True, check=check)
def _is_git(repo: Path) -> bool:
    return repo.is_dir() and _git(repo, "rev-parse", "--git-dir", check=False).returncode == 0
def _read_json(path: Path) -> dict[str, Any] | None:
    try: doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError): return None
    return doc if isinstance(doc, dict) else None
def _seq_of(name: str) -> int:
    seq = parse_seq_from_name(name)
    if seq is not None: return seq
    m = _SEQ.search(name); return int(m.group(1)) if m else 0
def _latest(directory: Path, prefix: str) -> Path | None:
    if not directory.is_dir(): return None
    best: tuple[int, Path] | None = None
    for path in directory.glob(f"{prefix}-*.json"):
        if path.is_file() and not path.name.endswith(".meta.json"):
            seq = _seq_of(path.name)
            if best is None or seq > best[0]: best = (seq, path)
    return None if best is None else best[1]
def _mutant_name(name: str) -> str:
    base = Path(str(name).replace("\\", "/")).name
    return base if base.endswith(".patch") else f"{base}.patch"
def _proof_key(name: str) -> str: return Path(str(name).replace("\\", "/")).name

def contract_tag_ref(sprint_tag: str, contract_sha256: str) -> str:
    return f"actl/{sprint_tag}/{contract_sha256}"

def _contract_path(layout: Layout, tag: str, contract_path: Path | None) -> Path:
    if contract_path is not None: return Path(contract_path)
    name = str(read_state(layout, tag).get("active_contract") or "")
    path = layout.sprint_dir(tag) / name
    if not name or not path.is_file(): raise StateIntegrityError("active contract missing")
    return path

def pin_contract_tag(layout: Layout, tag: str, head_sha: str, contract_path: Path | None = None, worktree: Path | None = None) -> str:
    path = _contract_path(layout, tag, contract_path)
    ref = contract_tag_ref(tag, file_sha256(path))
    repo, sha = layout.target_repo, str(head_sha or "").strip()
    if not _is_git(repo): raise StateIntegrityError("target repo is not a git repository")
    if not re.fullmatch(r"[0-9a-f]{40}", sha): raise StateIntegrityError(f"invalid head sha: {head_sha!r}")
    reachable = _git(repo, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
    if not reachable and worktree is not None and Path(worktree).is_dir():
        _git(repo, "fetch", "--no-tags", str(worktree), sha, check=False)
        reachable = _git(repo, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
    if not reachable: raise StateIntegrityError(f"head sha not reachable in target repo: {sha}")
    proc = _git(repo, "tag", "-f", ref, sha, check=False)
    if proc.returncode != 0: raise StateIntegrityError(proc.stderr.strip() or "git tag failed")
    return ref

def maybe_pin_after_verify(layout: Layout, tag: str, verification: Mapping[str, Any], sprint: Mapping[str, Any], worktree: Path | None = None) -> str | None:
    if verification.get("exit_code") != 0 or verification.get("halt") is not None: return None
    required = "live" if sprint.get("live_run") == "required" else "offline"
    if verification.get("stage") != required: return None
    return pin_contract_tag(layout, tag, str(verification.get("head") or ""), worktree=worktree)

def _required_stage(sprint: Mapping[str, Any]) -> str:
    return "live" if sprint.get("live_run") == "required" else "offline"
def _latest_verification(layout: Layout, tag: str) -> dict[str, Any] | None:
    path = _latest(layout.runs_dir(tag), "verification"); return _read_json(path) if path else None
def _checklist_open(layout: Layout, tag: str) -> list[str]:
    for path in (layout.sprint_dir(tag) / "checklist.md", layout.root / "specs" / tag / "checklist.md",
                 layout.root / "sprints" / layout.repo / tag / "checklist.md"):
        if path.is_file():
            return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.strip().startswith("#") and re.search(r"(?:Status:\s*open|\|\s*open\s*(?:\||$))", ln, re.I)]
    return []
def _phase3_eligible(layout: Layout, tag: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    state, sprint = read_state(layout, tag), load_sprint_toml(layout, tag)
    if not state.get("active_contract"): raise StateIntegrityError("active contract missing")
    ver, required = _latest_verification(layout, tag), _required_stage(sprint)
    if ver is None or ver.get("exit_code") != 0 or ver.get("stage") != required:
        raise StateIntegrityError("latest verification is not green on the required Phase 3 stage")
    if _checklist_open(layout, tag): raise StateIntegrityError("checklist.md still has open rows")
    return state, sprint, ver

def _clone_at(repo: Path, rev: str) -> Path:
    parent = Path(tempfile.mkdtemp(prefix="actl-cur-", dir="/tmp")); dest = parent / "wt"
    proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--quiet", "--no-hardlinks", str(repo), str(dest)],
                          env=_GIT_ENV, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        shutil.rmtree(parent, ignore_errors=True); raise RuntimeError(proc.stderr.strip() or "git clone failed")
    _git(dest, "checkout", "--quiet", "--detach", rev); return dest
def _drop(wt: Path | None) -> None:
    if wt is not None: shutil.rmtree(wt.parent, ignore_errors=True)
def _apply_check(wt: Path, patch: Path) -> bool: return _git(wt, "apply", "--check", str(patch), check=False).returncode == 0
def _apply(wt: Path, patch: Path) -> bool: return _git(wt, "apply", "--whitespace=nowarn", str(patch), check=False).returncode == 0
def _reset(wt: Path) -> None:
    _git(wt, "reset", "--hard", "HEAD", check=False); _git(wt, "clean", "-fd", check=False)
def _patch_paths(patch: Path) -> list[str]:
    paths: list[str] = []
    try: text = patch.read_text(encoding="utf-8", errors="replace")
    except OSError: return paths
    for line in text.splitlines():
        m = _DIFF_GIT.match(line)
        if m: paths.extend([m.group(1), m.group(2)]); continue
        p = _PLUS.match(line)
        if p and p.group(1) != "/dev/null": paths.append(p.group(1))
    return [p for p in paths if p and p != "/dev/null"]
def _touches_test(paths: Sequence[str]) -> bool:
    return any(p == "test" or p.startswith("test/") or p.startswith("tests/") for p in paths)
def _pytest_env(wt: Path, tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ATOOLS_") and k not in
           {"PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"}}
    env.update({"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": os.pathsep.join([str(wt / "src"), str(wt)]),
                "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp), "HOME": str(tmp)})
    return env
def _run_pytest(wt: Path, args: Sequence[str], tmp: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["python3", "-m", "pytest", "-p", "no:cacheprovider", *args], cwd=str(wt),
                          env=_pytest_env(wt, tmp), capture_output=True, text=True)
def _vacuous(proc: subprocess.CompletedProcess[str]) -> bool:
    blob = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode in (2, 3, 4, 5): return True
    if "ERROR collecting" in blob and "0 failed" in blob: return True
    return proc.returncode != 1 and any(t in blob for t in ("ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError"))
def _copy_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dest)
def _mirror_tree(src: Path, dest: Path) -> None:
    if dest.exists(): shutil.rmtree(dest)
    shutil.copytree(src, dest)

def _waived_mutants(layout: Layout, tag: str) -> list[str]:
    waived: list[str] = []
    runs = layout.runs_dir(tag)
    if runs.is_dir():
        for path in sorted(runs.glob("escalation-*.json")):
            res = (_read_json(path) or {}).get("resolution")
            if isinstance(res, dict):
                waived.extend(_mutant_name(str(item)) for item in (res.get("waived_mutants") or []))
    return sorted(set(waived))
def _same_family_pairs(layout: Layout, tag: str) -> list[str]:
    path = layout.sessions_file(tag)
    if not path.is_file(): return []
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(lines) < 2: return []
    header = lines[0].split("\t")
    try: role_i, fam_i = header.index("role"), header.index("model_family")
    except ValueError: return []
    by_role: dict[str, str] = {}
    for line in lines[1:]:
        cols = line.split("\t")
        if len(cols) > max(role_i, fam_i):
            fam = cols[fam_i].strip().lower()
            if fam and fam != "unknown": by_role[cols[role_i]] = fam
    return [f"{a}/{b} ({by_role[a]})" for a, b in (("architect", "challenger"), ("implementer", "curator"))
            if a in by_role and b in by_role and by_role[a] == by_role[b]]
def _closure_lists(layout: Layout, tag: str) -> tuple[list[Any], list[Any]]:
    path = _latest(layout.runs_dir(tag), "closure")
    doc = _read_json(path) if path else None
    if not doc:
        outbox = layout.outbox(tag, "implementer") / "closure.json"
        doc = _read_json(outbox) if outbox.is_file() else None
    return list((doc or {}).get("notes") or []), list((doc or {}).get("backlog") or [])
def _oracle_dir(layout: Layout, tag: str) -> Path:
    oracle = str(read_state(layout, tag).get("active_oracle") or "")
    path = layout.sprint_dir(tag) / oracle
    if not oracle or not path.is_dir(): raise StateIntegrityError("active oracle missing")
    return path
def _killed_mutants(layout: Layout, tag: str, waived: Sequence[str]) -> list[str]:
    names: list[str] = []
    qual_path = _latest(layout.sprint_dir(tag), "qualification") or _latest(layout.runs_dir(tag), "qualification")
    doc = _read_json(qual_path) if qual_path else None
    for row in (doc or {}).get("mutants") or []:
        if isinstance(row, dict) and row.get("killed") is True: names.append(_mutant_name(str(row.get("name") or "")))
    if not names:
        mut_dir = _oracle_dir(layout, tag) / "mutants"
        if mut_dir.is_dir(): names = [p.name for p in sorted(mut_dir.glob("*.patch"))]
    waived_set, out = {_mutant_name(w) for w in waived}, []
    for name in names:
        if name and name not in waived_set and name not in out: out.append(name)
    return out

def stage_curator_inputs(layout: Layout, tag: str, *, init_worktree: bool = True) -> dict[str, Any]:
    if not validate_sprint_tag(tag): raise UsageError(f"Invalid sprint tag: {tag!r}")
    state, sprint, ver = _phase3_eligible(layout, tag)
    contract_path = _contract_path(layout, tag, None)
    digest, repo, head, base = file_sha256(contract_path), layout.target_repo, str(ver.get("head") or ""), str(sprint.get("base_sha") or "")
    ref = contract_tag_ref(tag, digest)
    try: pin_contract_tag(layout, tag, head, contract_path=contract_path)
    except StateIntegrityError:
        if _git(repo, "rev-parse", "--verify", f"refs/tags/{ref}", check=False).returncode != 0: raise
    inbox = layout.inbox(tag, "curator"); inbox.mkdir(parents=True, exist_ok=True); os.chmod(inbox, 0o750)
    for child in list(inbox.iterdir()):
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    spec_name = str(state.get("active_spec") or "spec-001.md")
    spec_src = layout.sprint_dir(tag) / spec_name
    if not spec_src.is_file(): raise StateIntegrityError(f"active spec missing: {spec_name}")
    _copy_file(spec_src, inbox / spec_name); _copy_file(spec_src, inbox / "spec.md")
    (inbox / "approved.diff").write_text(_git(repo, "diff", f"{base}..{ref}", check=False).stdout, encoding="utf-8")
    oracle, proofs_dir = _oracle_dir(layout, tag), inbox / "proofs"
    proofs_dir.mkdir(parents=True, exist_ok=True); proof_names: list[str] = []
    if (oracle / "proofs").is_dir():
        for path in sorted((oracle / "proofs").glob("*.sh")):
            _copy_file(path, proofs_dir / path.name); proof_names.append(f"proofs/{path.name}")
    waived, killed = _waived_mutants(layout, tag), None
    killed = _killed_mutants(layout, tag, waived)
    mutants_dir = inbox / "mutants"; mutants_dir.mkdir(parents=True, exist_ok=True); non_applying: list[str] = []
    wt = None
    try:
        wt = _clone_at(repo, ref)
        for name in killed:
            src = oracle / "mutants" / name
            if src.is_file() and not _apply_check(wt, src):
                _copy_file(src, mutants_dir / name); non_applying.append(name)
    finally: _drop(wt)
    legacy = [p for p in _git(repo, "diff", "--name-only", f"{base}..{ref}", "--", "test/", check=False).stdout.splitlines() if p]
    notes, backlog = _closure_lists(layout, tag)
    contract = _read_json(contract_path) or {}
    spec_id = spec_name[:-3] if spec_name.endswith(".md") else spec_name
    ctx = {"sprint_tag": tag, "base_sha": base, "head_sha": head, "contract_id": str(contract.get("id") or contract_path.stem),
           "contract_sha256": digest, "contract_tag": ref, "spec_id": spec_id, "oracle_id": str(state.get("active_oracle") or ""),
           "oracle_proofs": proof_names, "notes": notes, "backlog": backlog, "waived_mutants": waived,
           "modified_legacy_tests": legacy, "modified_legacy_tests_diff": _git(repo, "diff", f"{base}..{ref}", "--", "test/", check=False).stdout,
           "same_family_pairs": _same_family_pairs(layout, tag), "non_applying_mutants": non_applying}
    (inbox / "context.json").write_bytes(canonical_json(ctx) + b"\n")
    mirror = layout.root / "sprints" / layout.repo / tag / "curator-inputs"
    _mirror_tree(inbox, mirror); os.chmod(mirror, 0o750)
    if init_worktree:
        ws = layout.workspace("curator-worktree", tag)
        if ws.exists(): shutil.rmtree(ws)
        ws.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--quiet", "--no-hardlinks", str(repo), str(ws)],
                              env=_GIT_ENV, capture_output=True, text=True, check=False)
        if proc.returncode != 0: raise StateIntegrityError(proc.stderr.strip() or "curator-worktree clone failed")
        _git(ws, "checkout", "--quiet", "--detach", ref)
    update_state(layout, tag, {"active_stage": "curator", "status": "running"})
    return ctx

def _load_context(layout: Layout, tag: str) -> dict[str, Any]:
    for path in (layout.inbox(tag, "curator") / "context.json", layout.root / "sprints" / layout.repo / tag / "curator-inputs" / "context.json"):
        doc = _read_json(path)
        if doc: return doc
    return {}
def _plan_dir(layout: Layout, tag: str, curation_plan_dir: Path | str | None) -> Path:
    return Path(curation_plan_dir) if curation_plan_dir is not None else layout.outbox(tag, "curator") / "curation-plan"
def _graduate_pair(plan: Path) -> tuple[str, Path, Path]:
    pairs, errors = list_plan_pairs(plan / "plan")
    if errors or not pairs: raise StateIntegrityError("; ".join(errors) or "plan pairs missing")
    return pairs[-1]
def _added_tests(plan: Path) -> list[str]:
    _stem, patch, msg = _graduate_pair(plan); files: list[str] = []
    try: files.extend(g.test_file for g in parse_graduated_proofs(msg))
    except ValueError: pass
    for path in _patch_paths(patch):
        if path.startswith("test/") and path.endswith(".py") and path not in files: files.append(path)
    return files
def _build_commit_n(repo: Path, base: str, plan: Path) -> Path:
    pairs, errors = list_plan_pairs(plan / "plan")
    if errors: raise StateIntegrityError("; ".join(errors))
    wt = _clone_at(repo, base)
    for _stem, patch, _msg in pairs:
        if not _apply(wt, patch):
            _drop(wt); raise StateIntegrityError(f"git apply failed for {patch.name}")
    return wt

def check_e1_4(repo: Path | str, base_sha: str, curation_plan_dir: Path | str, *, oracle_proofs: Sequence[str] = ()) -> CheckResult:
    plan = Path(curation_plan_dir)
    try:
        _stem, patch, msg = _graduate_pair(plan)
        graduated = parse_graduated_proofs(msg, oracle_proofs=list(oracle_proofs) or None)
    except (StateIntegrityError, ValueError) as exc: return _fail("E1.4", str(exc))
    wt, tmp = None, Path(tempfile.mkdtemp(prefix="actl-e14-", dir="/tmp"))
    try:
        wt = _clone_at(Path(repo), base_sha)
        if not _apply(wt, patch): return _fail("E1.4", "NN-graduate-tests.patch failed to apply on base_sha")
        outcomes, green, red = {}, [], 0
        for row in graduated:
            proc = _run_pytest(wt, ["-q", row.node_id], tmp)
            if proc.returncode == 0: outcomes[row.node_id] = "green"; green.append(row.node_id)
            else: outcomes[row.node_id] = "red"; red += 1
        if red < 1: return _fail("E1.4", "no graduated test is red at base_sha", details={"outcomes": outcomes, "green": green})
        return _ok("E1.4", details={"outcomes": outcomes, "green": green, "graduated": graduated})
    finally:
        _drop(wt); shutil.rmtree(tmp, ignore_errors=True)

def _coverage_for(oracle: Path) -> dict[str, list[str]]:
    cov = oracle / "coverage.md"
    if not cov.is_file(): return {}
    try: return parse_coverage_map(cov)
    except Exception: return {}
def _mapped_proofs(coverage: Mapping[str, Sequence[str]], mutant: str) -> set[str]:
    return {_proof_key(k) for k in (coverage.get(mutant) or coverage.get(_mutant_name(mutant)) or [])}

def check_e1_5(repo: Path | str, base_sha: str, curation_plan_dir: Path | str, *, oracle_dir: Path | str,
               mutants: Sequence[str] | None = None, waived_mutants: Sequence[str] = (),
               green_at_base: Sequence[str] = (), graduated: Sequence[GraduatedProof] = ()) -> CheckResult:
    plan, oracle = Path(curation_plan_dir), Path(oracle_dir)
    added = _added_tests(plan)
    if not added: return _fail("E1.5", "no graduated test files")
    coverage = _coverage_for(oracle)
    names = [_mutant_name(m) for m in (mutants or [])]
    if not names and (oracle / "mutants").is_dir(): names = [p.name for p in sorted((oracle / "mutants").glob("*.patch"))]
    names = [n for n in names if n not in {_mutant_name(w) for w in waived_mutants}]
    wt, tmp = None, Path(tempfile.mkdtemp(prefix="actl-e15-", dir="/tmp"))
    killed_by: dict[str, list[str]] = {node: [] for node in green_at_base}
    try:
        wt = _build_commit_n(Path(repo), base_sha, plan)
        _git(wt, "add", "-A", check=False); _git(wt, "commit", "-q", "-m", "commit-n", check=False)
        if _run_pytest(wt, ["--collect-only", "-q", *added], tmp).returncode != 0:
            return _fail("E1.5", "unmutated Commit N failed collection", details={"reason": "baseline_collect"})
        if _run_pytest(wt, ["-q", *added], tmp).returncode != 0:
            return _fail("E1.5", "unmutated Commit N tests failed", details={"reason": "baseline_fail"})
        for name in names:
            original, chosen = oracle / "mutants" / name, None
            if original.is_file() and _apply_check(wt, original): chosen = original
            else:
                rebased = plan / "mutants-rebased" / name
                if not rebased.is_file(): return _fail("E1.5", f"missing mutants-rebased/{name}")
                if _touches_test(_patch_paths(rebased)): return _fail("E1.5", f"rebased mutant touches test/: {name}")
                if not _apply_check(wt, rebased): return _fail("E1.5", f"rebased mutant does not apply: {name}")
                chosen = rebased
            _reset(wt)
            if not _apply(wt, chosen): return _fail("E1.5", f"failed to apply mutant {name}")
            collect = _run_pytest(wt, ["--collect-only", "-q", *added], tmp)
            if collect.returncode != 0 or _vacuous(collect):
                return _fail("E1.5", f"vacuous_collection_error: {name}", details={"reason": "vacuous_collection_error", "mutant": name})
            run = _run_pytest(wt, ["-q", "--tb=short", *added], tmp)
            if run.returncode == 0: return _fail("E1.5", f"surviving mutant: {name}", details={"reason": "surviving", "mutant": name})
            if run.returncode != 1 or _vacuous(run):
                return _fail("E1.5", f"vacuous_collection_error: {name}", details={"reason": "vacuous_collection_error", "mutant": name})
            for node in green_at_base:
                proof = next((g for g in graduated if g.node_id == node), None)
                mapped = _mapped_proofs(coverage, name)
                if proof is None or (mapped and _proof_key(proof.proof_script) not in mapped): continue
                node_run = _run_pytest(wt, ["-q", "--tb=short", node], tmp)
                if node_run.returncode == 1 and not _vacuous(node_run): killed_by[node].append(name)
            _reset(wt)
        missing = [node for node in green_at_base if not killed_by.get(node)]
        if missing:
            return _fail("E1.5", "base-green graduated test killed zero mapped mutants: " + ", ".join(missing),
                         details={"reason": "mapped_kill_missing", "nodes": missing})
        return _ok("E1.5", details={"killed_by": killed_by, "mutants": names})
    except StateIntegrityError as exc: return _fail("E1.5", str(exc))
    finally:
        _drop(wt); shutil.rmtree(tmp, ignore_errors=True)

def check_e1_6(repo: Path | str, base_sha: str, curation_plan_dir: Path | str, *, repo_test_cmd: str | None = None) -> CheckResult:
    cmd, wt, tmp = repo_test_cmd or "python3 -m pytest test -q -rf", None, Path(tempfile.mkdtemp(prefix="actl-e16-", dir="/tmp"))
    try:
        wt = _build_commit_n(Path(repo), base_sha, Path(curation_plan_dir))
        proc = subprocess.run(shlex.split(cmd), cwd=str(wt), env=_pytest_env(wt, tmp), capture_output=True, text=True)
        if proc.returncode != 0:
            line = (proc.stdout or proc.stderr or "repo test suite failed").strip().splitlines()
            return _fail("E1.6", line[-1] if line else "repo test suite failed", details={"returncode": proc.returncode})
        return _ok("E1.6")
    except StateIntegrityError as exc: return _fail("E1.6", str(exc))
    finally:
        _drop(wt); shutil.rmtree(tmp, ignore_errors=True)

def verify_curation_plan(layout: Layout, tag: str, curation_plan_dir: Path | str | None = None) -> dict[str, Any]:
    ctx, plan = _load_context(layout, tag), _plan_dir(layout, tag, curation_plan_dir)
    sprint, state, repo = load_sprint_toml(layout, tag), read_state(layout, tag), layout.target_repo
    base = str(ctx.get("base_sha") or sprint.get("base_sha") or "")
    contract_tag = str(ctx.get("contract_tag") or contract_tag_ref(tag, file_sha256(_contract_path(layout, tag, None))))
    static = run_static_curation_checks(plan, repo, base, contract_tag, spec_id=ctx.get("spec_id"), oracle_id=ctx.get("oracle_id"),
                                        oracle_proofs=list(ctx.get("oracle_proofs") or []), context=ctx)
    report: dict[str, Any] = {"ok": False, "e1_1": static.e1_1, "e1_2": static.e1_2, "e1_3": static.e1_3,
                              "e1_4": None, "e1_5": None, "e1_6": None, "graduated": static.graduated}
    if not static.ok: return report
    e14 = check_e1_4(repo, base, plan, oracle_proofs=list(ctx.get("oracle_proofs") or []))
    report["e1_4"] = e14
    if not e14.ok: return report
    green = list((e14.details or {}).get("green") or [])
    graduated = tuple((e14.details or {}).get("graduated") or static.graduated)
    waived = list(ctx.get("waived_mutants") or _waived_mutants(layout, tag))
    e15 = check_e1_5(repo, base, plan, oracle_dir=_oracle_dir(layout, tag), mutants=_killed_mutants(layout, tag, waived),
                     waived_mutants=waived, green_at_base=green, graduated=graduated)
    report["e1_5"] = e15
    if not e15.ok: return report
    e16 = check_e1_6(repo, base, plan, repo_test_cmd=sprint.get("repo_test_cmd"))
    report["e1_6"] = e16; report["ok"] = bool(e16.ok); report["contract"] = state.get("active_contract")
    return report

def _budget(sprint: Mapping[str, Any], state: Mapping[str, Any]) -> int:
    return int((sprint.get("max_attempts") or {}).get("curator", 2)) + int((state.get("grants") or {}).get("curator", 0))
def _write_receipt(layout: Layout, tag: str, report: Mapping[str, Any]) -> Path:
    seq = 1
    runs = layout.runs_dir(tag)
    if runs.is_dir():
        for path in runs.glob("curation-verification-*.json"): seq = max(seq, _seq_of(path.name) + 1)
    def _ser(item: Any) -> Any:
        return {"ok": item.ok, "check_id": item.check_id, "errors": list(item.errors)} if isinstance(item, CheckResult) else item
    dest = runs / f"curation-verification-{seq:03d}.json"
    dest.write_text(json.dumps({"kind": "curation-verification", "seq": seq, "id": f"curation-verification-{seq:03d}",
                                "ok": bool(report.get("ok")), "checks": {k: _ser(report.get(k)) for k in
                                ("e1_1", "e1_2", "e1_3", "e1_4", "e1_5", "e1_6")}}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest
def _reject_details(report: Mapping[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    for key in ("e1_1", "e1_2", "e1_3", "e1_4", "e1_5", "e1_6"):
        item = report.get(key)
        if isinstance(item, CheckResult) and not item.ok: errors.extend(f"{item.check_id}: {e}" for e in item.errors)
    return {"ok": False, "errors": errors}

def apply_curation_plan(layout: Layout, tag: str, curation_plan_dir: Path | str | None = None) -> list[str]:
    plan = _plan_dir(layout, tag, curation_plan_dir)
    pairs, errors = list_plan_pairs(plan / "plan")
    if errors: raise StateIntegrityError("; ".join(errors))
    repo, base = layout.target_repo, str(load_sprint_toml(layout, tag).get("base_sha") or "")
    _git(repo, "checkout", "--quiet", "--detach", base); shas: list[str] = []
    for _stem, patch, msg in pairs:
        if _git(repo, "apply", "--index", "--whitespace=nowarn", str(patch), check=False).returncode != 0:
            raise StateIntegrityError(f"git apply failed for {patch.name}")
        c_env = {**_GIT_ENV, **{k: os.environ[k] for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL") if os.environ.get(k)}}
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(repo), "commit", "-F", str(msg)], env=c_env, capture_output=True, text=True, check=False)
        if proc.returncode != 0: raise StateIntegrityError(proc.stderr.strip() or f"commit failed for {msg.name}")
        shas.append(_git(repo, "rev-parse", "HEAD").stdout.strip())
    return shas

def curate_sprint(layout: Layout, tag: str, *, stage: bool = False, verify: bool = False, apply: bool = False,
                  closeout: bool = False, curation_plan: Path | str | None = None) -> dict[str, Any]:
    if not validate_sprint_tag(tag): raise UsageError(f"Invalid sprint tag: {tag!r}")
    if closeout: return closeout_sprint(layout, tag)
    if apply: return {"ok": True, "action": "apply", "commits": apply_curation_plan(layout, tag, curation_plan)}
    plan = _plan_dir(layout, tag, curation_plan)
    do_verify = verify or (curation_plan is not None) or (plan.is_dir() and not stage)
    if stage or not do_verify:
        ctx = stage_curator_inputs(layout, tag, init_worktree=True)
        if not do_verify: return {"ok": True, "action": "stage", "context": ctx}
    report = verify_curation_plan(layout, tag, plan)
    receipt = _write_receipt(layout, tag, report)
    sprint, state = load_sprint_toml(layout, tag), read_state(layout, tag)
    if report.get("ok"):
        update_state(layout, tag, {"status": "hold", "active_stage": "curator"})
        return {"ok": True, "action": "verify", "receipt": str(receipt), "report": report}
    attempts = dict(state.get("attempts") or {}); attempts["curator"] = int(attempts.get("curator", 0)) + 1
    update_state(layout, tag, {"attempts": attempts, "active_stage": "curator"})
    state = read_state(layout, tag); details = _reject_details(report)
    inbox = layout.inbox(tag, "curator"); inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "prior_curation_rejection.json").write_text(json.dumps(details, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    mirror = layout.root / "sprints" / layout.repo / tag / "curator-inputs"
    if mirror.is_dir(): shutil.copy2(inbox / "prior_curation_rejection.json", mirror / "prior_curation_rejection.json")
    if int(attempts["curator"]) >= _budget(sprint, state):
        route("attempts_exhausted", "curator", sprint, state)
        emit_escalation(layout, tag, "attempts_exhausted", "curator", evidence=[receipt.name])
        update_state(layout, tag, {"status": "hold", "active_stage": "curator"})
        return {"ok": False, "action": "verify", "escalated": True, "receipt": str(receipt), "report": report}
    update_state(layout, tag, {"status": "running", "active_stage": "curator"})
    return {"ok": False, "action": "verify", "receipt": str(receipt), "report": report, "rejection": details}
