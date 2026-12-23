"""Mechanical parity between arouter CLI flags, runtime defaults, and guides."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "docs" / "guide" / "doc_coupling.json"
FLAG_RE = re.compile(r"--[a-z0-9-]+")
STIGMERGY = {
    "bin/arouter": "# STIGMERGY [doc-coupling: arouter-cli-options / arouter-runtime-defaults]:",
    "src/router/cli.py": "# STIGMERGY [doc-coupling: arouter-cli-options]:",
    "src/router/config.py": "# STIGMERGY [doc-coupling: arouter-runtime-defaults]:",
}


def _load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _has_flag(text: str, flag: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", text) is not None


def _maybe_in_tree_arouter(env: dict) -> None:
    """Point bin/arouter at rust/target/debug/arouter only if install lacks --worktree-mode."""
    installed = Path("/usr/local/libexec/atools/arouter")
    rust_bin = REPO_ROOT / "rust" / "target" / "debug" / "arouter"
    installed_has = False
    if installed.is_file() and os.access(installed, os.X_OK):
        proc = subprocess.run([str(installed), "--help"], capture_output=True, text=True, check=False)
        installed_has = "--worktree-mode" in (proc.stdout or "")
    if not installed_has and rust_bin.is_file() and os.access(rust_bin, os.X_OK):
        env["ATOOLS_AROUTER_BIN"] = str(rust_bin)


def test_doc_coupling_sources_and_docs_exist() -> None:
    manifest = _load_manifest()
    assert manifest["version"] == 1
    assert manifest["trailer_convention"] == "Docs: <repo-relative-doc-path> | none"
    ids = {item["id"] for item in manifest["couplings"]}
    assert {"arouter-cli-options", "arouter-runtime-defaults"}.issubset(ids)
    for item in manifest["couplings"]:
        for rel in item["sources"] + item["docs"]:
            assert (REPO_ROOT / rel).exists(), rel
    runtime = next(item for item in manifest["couplings"] if item["id"] == "arouter-runtime-defaults")
    assert runtime["symbol"] == "router.config:resolve_runtime_defaults"
    assert runtime["enforced_keys"] == [
        "default_engine",
        "default_tier",
        "default_turns",
        "default_timeout",
    ]


def test_enforced_flags_match_bin_help_and_guides(tmp_path: Path) -> None:
    manifest = _load_manifest()
    cli = next(item for item in manifest["couplings"] if item["id"] == "arouter-cli-options")
    bin_text = (REPO_ROOT / "bin" / "arouter").read_text(encoding="utf-8")
    guide = (REPO_ROOT / "docs" / "guide" / "arouter_guide.md").read_text(encoding="utf-8")
    readme = (REPO_ROOT / "docs" / "guide" / "arouter_readme.md").read_text(encoding="utf-8")
    env = os.environ.copy()
    env["ATOOLS_CONFIG"] = str(tmp_path / "missing-config.json")
    env.pop("ATOOLS_ROUTER_CONFIG", None)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    _maybe_in_tree_arouter(env)
    proc = subprocess.run(
        [sys.executable, "-m", "router.cli", "--help"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    help_text = proc.stdout
    bin_flags = set(FLAG_RE.findall(bin_text))
    help_flags = set(FLAG_RE.findall(help_text))
    rust_help = (REPO_ROOT / "rust" / "crates" / "arouter" / "src" / "cli" / "help.rs").read_text(encoding="utf-8")
    py_env = env.copy()
    py_env["ATOOLS_USE_PY"] = "1"
    bin_py = subprocess.run(
        ["bash", str(REPO_ROOT / "bin" / "arouter"), "--help"],
        cwd=REPO_ROOT,
        env=py_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bin_py.returncode == 0, bin_py.stderr
    for flag in cli["enforced_flags"]:
        assert flag in bin_flags, flag
        assert flag in help_flags, flag
        assert _has_flag(bin_text, flag), flag
        assert _has_flag(help_text, flag), flag
        assert _has_flag(guide, flag) or _has_flag(readme, flag), flag
        assert _has_flag(rust_help, flag), f"rust help.rs missing {flag}"
        assert _has_flag(bin_py.stdout, flag), f"ATOOLS_USE_PY=1 --help missing {flag}"


def test_runtime_defaults_match_bin_config_and_guide(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "missing-config.json"
    monkeypatch.setenv("ATOOLS_CONFIG", str(missing))
    monkeypatch.delenv("ATOOLS_ROUTER_CONFIG", raising=False)
    from router.config import resolve_runtime_defaults

    defaults = resolve_runtime_defaults()
    assert defaults == {
        "default_engine": "goose",
        "default_tier": "auto",
        "default_turns": 50,
        "default_timeout": "30m",
    }
    bin_text = (REPO_ROOT / "bin" / "arouter").read_text(encoding="utf-8")
    engine = re.search(r'ENGINE="\$\{ATOOLS_ENGINE:-([^}]+)\}"', bin_text)
    assert engine is not None
    # Default-Rust cutover: bin/libexec fallback is grok; Python ATOOLS_USE_PY=1 keeps goose.
    assert engine.group(1) == "grok"
    config_src = (REPO_ROOT / "src" / "router" / "config.py").read_text(encoding="utf-8")
    turns = re.search(
        r'def configure_interactive[\s\S]*?curr_turns = int\(cfg\.get\("default_turns", (\d+)\)\)',
        config_src,
    )
    assert turns is not None
    assert int(turns.group(1)) == defaults["default_turns"]
    guide = (REPO_ROOT / "docs" / "guide" / "arouter_guide.md").read_text(encoding="utf-8")
    for token in ("goose", "50", "30m", "default_engine", "default_tier", "default_turns", "default_timeout"):
        assert token in guide, token


def test_stigmergy_markers_present() -> None:
    for rel, marker in STIGMERGY.items():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert marker in text, rel
    bin_text = (REPO_ROOT / "bin" / "arouter").read_text(encoding="utf-8")
    assert bin_text.count(STIGMERGY["bin/arouter"]) == 2
