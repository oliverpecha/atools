"""M0: coding.agraph registry, semantic guard names, forbidden-token scanner."""
from __future__ import annotations

from pathlib import Path

import pytest

from actl.agraphs import AgraphSpec, resolve_agraph
from actl.agraphs.coding import guards_named
from actl.forbidden_tokens import scan_repo_forbidden_tokens
from actl.guards.g1_oracle_hash import run_g1
from actl.guards.g2_closure import run_g2_precheck
from actl.guards.g3_scope import run_g3
from actl.guards.g4_tests import run_g4
from actl.guards.g5_secrets import run_g5
from actl.guards.g6_forbidden import run_g6

# Retired tokens assembled so this file is not a live-repo scan fixture.
_W1 = "w1" + "-probe"
_CURSOR = "cursor" + "-agent"
_SESS = "ATOOLS_" + "SESSION_DIR"
_LEGACY = "ATOOLS_" + "LEGACY_META_DIRS"
_LOG_SESS = "/var/log/atools/" + "sessions"
_QCTL_SESS = "/var/lib/qctl-worker/" + "sessions"
_TMUX = "atools" + "-tmux"

_GUARD_PAIRS = (
    ("oracle_hash", run_g1),
    ("closure", run_g2_precheck),
    ("scope", run_g3),
    ("tests", run_g4),
    ("secrets", run_g5),
    ("forbidden", run_g6),
)


def test_resolve_agraph_coding_is_canonical_domain() -> None:
    spec = resolve_agraph("coding")
    assert spec.name == "coding"
    assert spec.domain == "coding.agraph"
    assert isinstance(spec, AgraphSpec)
    same = resolve_agraph("coding.agraph")
    assert same is spec or (same.name == spec.name and same.domain == spec.domain)


def test_resolve_agraph_unknown_raises() -> None:
    with pytest.raises(KeyError):
        resolve_agraph("not-a-registered-agraph")


def test_coding_agraph_wraps_actl_workflow() -> None:
    spec = resolve_agraph("coding")
    workflow = spec.workflow()
    assert hasattr(workflow, "check_guards")
    assert hasattr(workflow, "verify_impl")


@pytest.mark.parametrize("semantic,impl", _GUARD_PAIRS)
def test_semantic_guard_bindings(semantic: str, impl: object) -> None:
    bound = getattr(guards_named, semantic)
    assert bound is impl
    assert guards_named.GUARD_BINDINGS[semantic] is impl


def test_all_six_semantic_guards_are_bound() -> None:
    names = [name for name, _impl in _GUARD_PAIRS]
    assert names == [
        "oracle_hash",
        "closure",
        "scope",
        "tests",
        "secrets",
        "forbidden",
    ]
    for name, impl in _GUARD_PAIRS:
        assert getattr(guards_named, name) is impl


def test_clean_terminology_helpers_are_callable() -> None:
    assert callable(guards_named.oracle_lock)
    assert callable(guards_named.model_resolver)
    assert callable(guards_named.sandbox)


def _write(root: Path, rel: str, body: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_scan_detects_retired_tokens_in_synthetic_tree(tmp_path: Path) -> None:
    _write(tmp_path, "src/live.py", f"MARKER = {_W1!r}\n")
    _write(tmp_path, "notes.txt", f"uses {_CURSOR} and {_SESS}\n")
    _write(tmp_path, "cfg.toml", f'legacy = "{_LEGACY}"\npath = "{_LOG_SESS}"\n')
    _write(tmp_path, "worker.env", f"ROOT={_QCTL_SESS}\n")
    hits = scan_repo_forbidden_tokens(tmp_path, armed_m2=False)
    tokens = {row["token"] for row in hits}
    assert _W1 in tokens
    assert _CURSOR in tokens
    assert _SESS in tokens
    assert _LEGACY in tokens
    assert _LOG_SESS in tokens
    assert _QCTL_SESS in tokens
    paths = {row["path"] for row in hits}
    assert "src/live.py" in paths
    assert "notes.txt" in paths


def test_scan_allowlists_historical_docs_and_signoffs(tmp_path: Path) -> None:
    _write(tmp_path, "docs/plan/signoffs/old.md", f"retired {_W1} {_CURSOR}\n")
    _write(tmp_path, "docs/guide/legacy.md", f"{_SESS} {_LOG_SESS}\n")
    _write(tmp_path, "src/clean.py", "VALUE = 1\n")
    hits = scan_repo_forbidden_tokens(tmp_path, armed_m2=False)
    assert hits == []


def test_scan_armed_m2_toggles_atools_tmux(tmp_path: Path) -> None:
    _write(tmp_path, "bin/launch.sh", f"exec {_TMUX} attach\n")
    off = scan_repo_forbidden_tokens(tmp_path, armed_m2=False)
    assert all(row["token"] != _TMUX for row in off)
    on = scan_repo_forbidden_tokens(tmp_path, armed_m2=True)
    assert any(row["token"] == _TMUX for row in on)


def test_scan_clean_tree_is_empty(tmp_path: Path) -> None:
    _write(tmp_path, "src/ok.py", "def ready() -> int:\n    return 1\n")
    _write(tmp_path, "README.md", "coding.agraph taxonomy\n")
    assert scan_repo_forbidden_tokens(tmp_path) == []
    assert scan_repo_forbidden_tokens(tmp_path, armed_m2=True) == []


def test_scan_python_ast_finds_string_constant(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "pkg/mod.py",
        "def label() -> str:\n    return " + repr(_W1) + "\n",
    )
    hits = scan_repo_forbidden_tokens(tmp_path)
    assert any(row["token"] == _W1 and row["path"] == "pkg/mod.py" for row in hits)
