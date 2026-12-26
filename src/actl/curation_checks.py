"""Stage 5 curator validators E1.1–E1.3 and Graduated-Proof parser (actl_Design.md §5.6)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

_GIT_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "LC_ALL": "C",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "actl",
    "GIT_AUTHOR_EMAIL": "actl@example.test",
    "GIT_COMMITTER_NAME": "actl",
    "GIT_COMMITTER_EMAIL": "actl@example.test",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
}
_PAIR_RE = re.compile(r"^(\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)\.(patch|msg)$")
_TRAILER_RE = re.compile(
    r"^Graduated-Proof:\s+(\S+)\s+(?:->|→)\s+(\S+)\s*$"
)
_SPEC_RE = re.compile(r"^Spec:\s+(\S+)\s*$")
_ORACLE_RE = re.compile(r"^Oracle:\s+(\S+)\s*$")
_SUBJECT_RE = re.compile(
    r"^(?:feat|fix|docs|test|chore|refactor|perf|proof|audit|eval|spec)"
    r"(?:\([a-z0-9._-]+\))?: \S.{0,118}$"
)
_NODE_RE = re.compile(
    r"^(test/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+\.py)"
    r"::(?:([A-Za-z_][A-Za-z0-9_]*)::)?(test_[A-Za-z0-9_]+)$"
)
_PROOF_RE = re.compile(r"^(?:proofs/)?[A-Za-z0-9._-]+\.sh$")
_META_RE = re.compile(r"""[\s;&|$`<>(){}\[\]!*?~\\'"#]""")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")


@dataclass(frozen=True)
class GraduatedProof:
    proof_script: str
    test_file: str
    node_id: str
    test_name: str


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    check_id: str
    errors: tuple[str, ...] = ()
    failing_patch: str | None = None
    expected_tree: str | None = None
    actual_tree: str | None = None
    diff_paths: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CurationCheckReport:
    ok: bool
    e1_1: CheckResult
    e1_2: CheckResult
    e1_3: CheckResult
    graduated: tuple[GraduatedProof, ...] = ()


def _fail(check_id: str, *errors: str, **kwargs: Any) -> CheckResult:
    return CheckResult(ok=False, check_id=check_id, errors=tuple(errors), **kwargs)


def _ok(check_id: str, **kwargs: Any) -> CheckResult:
    return CheckResult(ok=True, check_id=check_id, **kwargs)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args]
    return subprocess.run(cmd, env=_GIT_ENV, capture_output=True, text=True, check=check)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _nonempty_file(path: Path) -> bool:
    return path.is_file() and bool(_read(path).strip())


def _seq(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [str(value)]
    return [str(item) for item in value]


def _ctx_list(context: Mapping[str, Any] | None, key: str, override: Sequence[Any] | None) -> list[str]:
    if override is not None:
        return _seq(override)
    if context and key in context:
        return _seq(context.get(key))
    return []


def _mutant_patch_name(name: str) -> str:
    base = Path(str(name).replace("\\", "/")).name
    return base if base.endswith(".patch") else f"{base}.patch"


def _proof_key(name: str) -> str:
    return Path(str(name).replace("\\", "/")).name


def _unsafe_token(token: str) -> bool:
    return (not token) or bool(_META_RE.search(token)) or ".." in token or token.startswith("/")


def _validate_node_id(node_id: str) -> tuple[str, str]:
    if _unsafe_token(node_id) or node_id.startswith("test/") is False:
        raise ValueError(f"malformed pytest node id: {node_id!r}")
    if not node_id.startswith("test/") or "/../" in f"/{node_id}/" or node_id.endswith("/.."):
        raise ValueError(f"node id outside test/: {node_id!r}")
    match = _NODE_RE.match(node_id)
    if not match:
        raise ValueError(f"missing or empty ::test_ node id: {node_id!r}")
    return match.group(1), match.group(3)


def _validate_proof_script(script: str) -> str:
    if _unsafe_token(script) or not _PROOF_RE.match(script):
        raise ValueError(f"malformed proof script: {script!r}")
    return script


def parse_graduated_proofs(
    source: str | Path,
    *,
    oracle_proofs: Sequence[str] | None = None,
) -> tuple[GraduatedProof, ...]:
    """Parse Graduated-Proof trailers (`->` or `→`) and reject unsafe node IDs."""
    text = _read(Path(source)) if isinstance(source, Path) or (
        isinstance(source, str) and "\n" not in source and Path(source).is_file()
    ) else str(source)
    found: list[GraduatedProof] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("Graduated-Proof:"):
            continue
        match = _TRAILER_RE.match(line)
        if not match:
            raise ValueError(f"malformed Graduated-Proof trailer: {line!r}")
        script = _validate_proof_script(match.group(1))
        node_id = match.group(2)
        test_file, test_name = _validate_node_id(node_id)
        key = _proof_key(script)
        if key in seen:
            raise ValueError(f"duplicate Graduated-Proof mapping for {key}")
        seen.add(key)
        found.append(GraduatedProof(script, test_file, node_id, test_name))
    if oracle_proofs is not None:
        expected = {_proof_key(p) for p in oracle_proofs}
        unknown = sorted(seen - expected)
        missing = sorted(expected - seen)
        if unknown:
            raise ValueError("unmapped oracle proof(s): " + ", ".join(unknown))
        if missing:
            raise ValueError("missing Graduated-Proof for: " + ", ".join(missing))
        if expected and not found:
            raise ValueError("missing Graduated-Proof trailers")
    return tuple(found)


def _section_body(text: str, title: str) -> str | None:
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        heading = _HEADING_RE.match(line)
        if heading and heading.group(1).strip() == title:
            start = i + 1
            break
        if line.strip() == title:
            start = i + 1
            break
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start:]:
        if _HEADING_RE.match(line):
            break
        body.append(line)
    return "\n".join(body)


def _msg_fields(text: str) -> tuple[str, str | None, str | None]:
    lines = text.splitlines()
    subject = lines[0].strip() if lines else ""
    spec = oracle = None
    for line in lines:
        sm = _SPEC_RE.match(line.strip())
        om = _ORACLE_RE.match(line.strip())
        if sm:
            spec = sm.group(1)
        if om:
            oracle = om.group(1)
    return subject, spec, oracle


def list_plan_pairs(plan_dir: Path) -> tuple[list[tuple[str, Path, Path]], list[str]]:
    errors: list[str] = []
    if not plan_dir.is_dir():
        return [], ["plan/ directory missing"]
    patches: dict[str, Path] = {}
    msgs: dict[str, Path] = {}
    for entry in sorted(plan_dir.iterdir()):
        if not entry.is_file():
            continue
        match = _PAIR_RE.match(entry.name)
        if not match:
            if entry.suffix in {".patch", ".msg"}:
                errors.append(f"orphan or malformed plan file: {entry.name}")
            continue
        stem = f"{match.group(1)}-{match.group(2)}"
        (patches if match.group(3) == "patch" else msgs)[stem] = entry
    for stem in sorted(set(patches) | set(msgs)):
        if stem not in patches or stem not in msgs:
            errors.append(f"orphan plan pair member: {stem}")
    stems = sorted(set(patches) & set(msgs))
    pairs = [(stem, patches[stem], msgs[stem]) for stem in stems]
    numbers = [int(stem[:2]) for stem, _, _ in pairs]
    if numbers != list(range(1, len(numbers) + 1)):
        errors.append("plan numbering is not contiguous from 01")
    if len(pairs) < 2:
        errors.append("plan/ needs >= 1 feature pair plus final NN-graduate-tests")
    elif not pairs[-1][0].endswith("-graduate-tests"):
        errors.append("final plan pair must be NN-graduate-tests")
    elif any(stem.endswith("-graduate-tests") for stem, _, _ in pairs[:-1]):
        errors.append("graduate-tests pair must be last")
    return pairs, errors


def check_e1_1(
    curation_plan_dir: Path | str,
    *,
    spec_id: str | None = None,
    oracle_id: str | None = None,
    oracle_proofs: Sequence[str] = (),
    context: Mapping[str, Any] | None = None,
    waived_mutants: Sequence[str] | None = None,
    modified_legacy_tests: Sequence[str] | None = None,
    modified_legacy_tests_diff: str | None = None,
    same_family_pairs: Sequence[Any] | None = None,
    non_applying_mutants: Sequence[str] | None = None,
) -> CheckResult:
    root = Path(curation_plan_dir)
    errors: list[str] = []
    review = root / "diff-risk-review.md"
    backlog = root / "backlog-proposal.md"
    if not _nonempty_file(review):
        errors.append("diff-risk-review.md missing or empty")
        review_text = ""
    else:
        review_text = _read(review)
    if not _nonempty_file(backlog):
        errors.append("backlog-proposal.md missing or empty")
    pairs, plan_errors = list_plan_pairs(root / "plan")
    errors.extend(plan_errors)
    for stem, _patch, msg in pairs:
        subject, spec, oracle = _msg_fields(_read(msg))
        if not subject or not _SUBJECT_RE.match(subject):
            errors.append(f"{stem}.msg has blank or invalid subject")
        if not spec:
            errors.append(f"{stem}.msg missing Spec: trailer")
        elif spec_id and spec != spec_id:
            errors.append(f"{stem}.msg Spec: {spec!r} != {spec_id!r}")
        if not oracle:
            errors.append(f"{stem}.msg missing Oracle: trailer")
        elif oracle_id and oracle != oracle_id:
            errors.append(f"{stem}.msg Oracle: {oracle!r} != {oracle_id!r}")
    graduated: tuple[GraduatedProof, ...] = ()
    if pairs and pairs[-1][0].endswith("-graduate-tests"):
        try:
            graduated = parse_graduated_proofs(pairs[-1][2], oracle_proofs=list(oracle_proofs))
        except ValueError as exc:
            errors.append(str(exc))
    waived = _ctx_list(context, "waived_mutants", waived_mutants)
    legacy = _ctx_list(context, "modified_legacy_tests", modified_legacy_tests)
    legacy_diff = modified_legacy_tests_diff
    if legacy_diff is None and context:
        raw_diff = context.get("modified_legacy_tests_diff")
        legacy_diff = str(raw_diff) if raw_diff else None
    families = same_family_pairs if same_family_pairs is not None else (
        list(context.get("same_family_pairs") or []) if context else []
    )
    rebase = _ctx_list(context, "non_applying_mutants", non_applying_mutants)
    if waived:
        body = _section_body(review_text, "Waived Mutants & Residual Risk")
        if body is None:
            errors.append("missing Waived Mutants & Residual Risk section")
        else:
            for name in waived:
                token = Path(str(name)).name
                if token not in body and str(name) not in body:
                    errors.append(f"waived mutant not named: {name}")
    if legacy or (legacy_diff and legacy_diff.strip()):
        body = _section_body(review_text, "Modified Legacy Tests")
        if body is None:
            errors.append("missing Modified Legacy Tests section")
        else:
            if legacy_diff and legacy_diff not in review_text:
                errors.append("Modified Legacy Tests section missing verbatim diff extract")
            for name in legacy:
                if str(name) not in body and Path(str(name)).name not in body:
                    errors.append(f"modified legacy test not disclosed: {name}")
    if families:
        body = _section_body(review_text, "Same-Family Pairs")
        if body is None:
            errors.append("missing Same-Family Pairs section")
        else:
            for pair in families:
                label = pair if isinstance(pair, str) else " ".join(str(x) for x in pair)
                if str(label) not in body and str(pair) not in body:
                    errors.append(f"same-family pair not disclosed: {pair}")
    for name in rebase:
        patch = root / "mutants-rebased" / _mutant_patch_name(name)
        if not _nonempty_file(patch):
            errors.append(f"missing mutants-rebased/{_mutant_patch_name(name)}")
    details = {"pairs": tuple(stem for stem, _, _ in pairs), "graduated": graduated}
    if errors:
        return _fail("E1.1", *errors, details=details)
    return _ok("E1.1", details=details)


def _clone_at(repo: Path, sha: str) -> Path:
    parent = Path(tempfile.mkdtemp(prefix="actl-e1-", dir="/tmp"))
    dest = parent / "wt"
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "clone", "--quiet", "--no-hardlinks", str(repo), str(dest)],
        env=_GIT_ENV, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        shutil.rmtree(parent, ignore_errors=True)
        raise RuntimeError(proc.stderr.strip() or "git clone failed")
    _git(dest, "checkout", "--quiet", "--detach", sha)
    return dest


def _drop_clone(wt: Path) -> None:
    shutil.rmtree(wt.parent, ignore_errors=True)


def _tree_of(repo: Path, rev: str) -> str:
    proc = _git(repo, "rev-parse", f"{rev}^{{tree}}", check=False)
    if proc.returncode == 0:
        return proc.stdout.strip()
    kind = _git(repo, "cat-file", "-t", rev, check=False)
    if kind.returncode == 0 and kind.stdout.strip() == "tree":
        return _git(repo, "rev-parse", rev).stdout.strip()
    raise ValueError(f"cannot resolve tree for {rev}")


def _apply_patch(wt: Path, patch: Path) -> bool:
    return _git(wt, "apply", "--index", "--whitespace=nowarn", str(patch), check=False).returncode == 0


def _write_tree(wt: Path) -> str:
    return _git(wt, "write-tree").stdout.strip()


def _diff_paths(wt: Path, expected: str, actual: str) -> tuple[str, ...]:
    proc = _git(wt, "diff-tree", "-r", "--name-only", "--no-renames", expected, actual, check=False)
    return tuple(p for p in proc.stdout.splitlines() if p)


def _feature_and_final(plan_dir: Path) -> tuple[list[tuple[str, Path, Path]], tuple[str, Path, Path] | None, list[str]]:
    pairs, errors = list_plan_pairs(plan_dir)
    if errors or not pairs:
        return [], None, errors or ["plan/ pairs unavailable"]
    return pairs[:-1], pairs[-1], []


def check_e1_2(
    repo: Path | str,
    base_sha: str,
    contract_tag: str,
    curation_plan_dir: Path | str,
) -> CheckResult:
    repo_path = Path(repo)
    features, _final, errors = _feature_and_final(Path(curation_plan_dir) / "plan")
    if errors:
        return _fail("E1.2", *errors)
    try:
        expected = _tree_of(repo_path, contract_tag)
    except ValueError as exc:
        return _fail("E1.2", str(exc))
    wt = None
    try:
        wt = _clone_at(repo_path, base_sha)
        for stem, patch, _msg in features:
            if not _apply_patch(wt, patch):
                return _fail(
                    "E1.2",
                    f"git apply failed for {patch.name}",
                    failing_patch=patch.name,
                    expected_tree=expected,
                )
        actual = _write_tree(wt)
        if actual != expected:
            return _fail(
                "E1.2",
                "feature tree diverges from contract tag",
                expected_tree=expected,
                actual_tree=actual,
                diff_paths=_diff_paths(wt, expected, actual),
            )
        return _ok("E1.2", expected_tree=expected, actual_tree=actual)
    finally:
        if wt is not None:
            _drop_clone(wt)


def check_e1_3(
    repo: Path | str,
    base_sha: str,
    contract_tag: str,
    curation_plan_dir: Path | str,
    *,
    oracle_proofs: Sequence[str] = (),
) -> CheckResult:
    repo_path = Path(repo)
    features, final, errors = _feature_and_final(Path(curation_plan_dir) / "plan")
    if errors or final is None:
        return _fail("E1.3", *(errors or ["missing NN-graduate-tests pair"]))
    try:
        expected = _tree_of(repo_path, contract_tag)
        graduated = parse_graduated_proofs(final[2], oracle_proofs=list(oracle_proofs) or None)
    except ValueError as exc:
        return _fail("E1.3", str(exc))
    wt = None
    try:
        wt = _clone_at(repo_path, base_sha)
        for _stem, patch, _msg in features:
            if not _apply_patch(wt, patch):
                return _fail("E1.3", f"feature patch failed: {patch.name}", failing_patch=patch.name)
        feature_tree = _write_tree(wt)
        if feature_tree != expected:
            return _fail(
                "E1.3",
                "01..N-1 tree does not match contract tag",
                expected_tree=expected,
                actual_tree=feature_tree,
                diff_paths=_diff_paths(wt, expected, feature_tree),
            )
        if not _apply_patch(wt, final[1]):
            return _fail("E1.3", f"git apply failed for {final[1].name}", failing_patch=final[1].name)
        actual = _write_tree(wt)
        status = _git(wt, "diff-tree", "-r", "--no-renames", "--name-status", expected, actual, check=False)
        added: list[str] = []
        bad: list[str] = []
        for line in status.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            code, path = parts[0], parts[-1]
            if code != "A":
                bad.append(path)
            elif not path.startswith("test/"):
                bad.append(path)
            else:
                added.append(path)
        non_added = _git(
            wt, "diff-tree", "-r", "--no-renames", "--diff-filter=a", "--name-only", expected, actual, check=False
        )
        extra = tuple(p for p in non_added.stdout.splitlines() if p)
        if extra:
            bad.extend(extra)
        if bad:
            paths = tuple(dict.fromkeys(bad))
            return _fail(
                "E1.3",
                "Commit N touched a non-new or non-test path: " + ", ".join(paths),
                actual_tree=actual,
                expected_tree=expected,
                diff_paths=paths,
            )
        if not added:
            return _fail("E1.3", "NN-graduate-tests.patch adds no new test/** file", actual_tree=actual)
        missing_refs = [g.test_file for g in graduated if g.test_file not in added]
        if missing_refs:
            return _fail("E1.3", "Graduated-Proof test file not added: " + ", ".join(missing_refs))
        return _ok("E1.3", expected_tree=expected, actual_tree=actual, details={"added": tuple(added)})
    finally:
        if wt is not None:
            _drop_clone(wt)


def run_static_curation_checks(
    curation_plan_dir: Path | str,
    repo: Path | str,
    base_sha: str,
    contract_tag: str,
    *,
    spec_id: str | None = None,
    oracle_id: str | None = None,
    oracle_proofs: Sequence[str] = (),
    context: Mapping[str, Any] | None = None,
    waived_mutants: Sequence[str] | None = None,
    modified_legacy_tests: Sequence[str] | None = None,
    modified_legacy_tests_diff: str | None = None,
    same_family_pairs: Sequence[Any] | None = None,
    non_applying_mutants: Sequence[str] | None = None,
) -> CurationCheckReport:
    e1_1 = check_e1_1(
        curation_plan_dir,
        spec_id=spec_id,
        oracle_id=oracle_id,
        oracle_proofs=oracle_proofs,
        context=context,
        waived_mutants=waived_mutants,
        modified_legacy_tests=modified_legacy_tests,
        modified_legacy_tests_diff=modified_legacy_tests_diff,
        same_family_pairs=same_family_pairs,
        non_applying_mutants=non_applying_mutants,
    )
    e1_2 = check_e1_2(repo, base_sha, contract_tag, curation_plan_dir)
    e1_3 = check_e1_3(repo, base_sha, contract_tag, curation_plan_dir, oracle_proofs=oracle_proofs)
    graduated = tuple(e1_1.details.get("graduated") or ())
    return CurationCheckReport(e1_1.ok and e1_2.ok and e1_3.ok, e1_1, e1_2, e1_3, graduated)
