"""Centralized doc parity checks driven by docs/guide/doc_coupling.json."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "docs" / "guide" / "doc_coupling.json"


def _load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _extract_bash_case_subcmds(source_rel: str, ignore: set[str]) -> list[str]:
    text = (REPO_ROOT / source_rel).read_text(encoding="utf-8")
    m = re.search(r"abash_main\(\)\s*\{[\s\S]*?case\s+\"\$subcmd\"\s+in([\s\S]*?)\n  esac", text)
    assert m is not None, f"Could not locate abash_main case block in {source_rel}"
    subcmds: list[str] = []
    for line in m.group(1).splitlines():
        cm = re.match(r"^    ([A-Za-z0-9_|*-]+)\)$", line)
        if not cm:
            continue
        pat = cm.group(1)
        if pat in ("*", '""', "-[0-9]*") or pat.startswith("__"):
            continue
        for token in pat.split("|"):
            token = token.strip()
            if not token or token in ignore or token.startswith("__"):
                continue
            if token not in subcmds:
                subcmds.append(token)
    return subcmds


def _has_token(text: str, token: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None


def test_manifest_paths_exist() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        for rel in item.get("sources", []) + item.get("docs", []):
            assert (REPO_ROOT / rel).exists(), f"{item['id']}: missing {rel}"


def test_bash_cli_parity() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        ext = item.get("extract") or {}
        if ext.get("type") != "bash_case_subcmds":
            continue
        subcmds = _extract_bash_case_subcmds(ext["source"], set(ext.get("ignore", [])))
        assert subcmds, f"{item['id']}: extracted 0 subcommands"
        help_cmd = [str(REPO_ROOT / item["help_cmd"][0]), *item["help_cmd"][1:]]
        proc = subprocess.run(help_cmd, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
        help_text = proc.stdout
        docs_text = {rel: (REPO_ROOT / rel).read_text(encoding="utf-8") for rel in item["docs"]}
        for cmd in subcmds:
            assert _has_token(help_text, cmd), f"{item['id']}: '{cmd}' missing from --help"
            for rel, text in docs_text.items():
                assert _has_token(text, cmd), f"{item['id']}: '{cmd}' missing from {rel}"
        for rel, marker in (item.get("stigmergy_markers") or {}).items():
            assert marker in (REPO_ROOT / rel).read_text(encoding="utf-8"), f"{item['id']}: missing marker in {rel}"


def test_dir_module_parity() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        ext = item.get("extract") or {}
        if ext.get("type") != "dir_globs":
            continue
        mod_dir = REPO_ROOT / ext["dir"]
        files = sorted(p.name for p in mod_dir.glob(ext["glob"]) if p.is_file())
        assert files, f"{item['id']}: no files matched in {ext['dir']}"
        for rel in item["docs"]:
            doc_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for fname in files:
                assert fname in doc_text, f"{item['id']}: module '{fname}' missing from {rel}"


def test_binary_help_and_doc_parity() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        if "help_cmd" not in item:
            continue
        tokens = list(item.get("enforced_flags") or []) + list(item.get("enforced_subcmds") or [])
        if not tokens:
            continue
        help_cmd = [str(REPO_ROOT / item["help_cmd"][0]), *item["help_cmd"][1:]]
        proc = subprocess.run(help_cmd, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"{item['id']}: --help failed: {proc.stderr}"
        help_text = proc.stdout + "\n" + proc.stderr
        docs_text = {rel: (REPO_ROOT / rel).read_text(encoding="utf-8") for rel in (item.get("help_docs") or [d for d in item["docs"] if not d.endswith("_readme.md")])}
        for tok in tokens:
            assert _has_token(help_text, tok), f"{item['id']}: '{tok}' missing from --help"
            for rel, text in docs_text.items():
                assert _has_token(text, tok), f"{item['id']}: '{tok}' missing from {rel}"


def test_enforced_tokens_and_source_regex_sync() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        enforced = item.get("enforced_tokens") or {}
        for rel, tokens in enforced.items():
            doc_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for tok in tokens:
                assert tok in doc_text, f"{item['id']}: required contract token {tok!r} missing from {rel}"
        for rule in item.get("source_regex_sync") or []:
            src_rel = rule["source"]
            src_text = (REPO_ROOT / src_rel).read_text(encoding="utf-8")
            m = re.search(rule["pattern"], src_text)
            assert m is not None, f"{item['id']}: pattern {rule['pattern']!r} not found in {src_rel}"
            live_val = m.group(1) if m.groups() else m.group(0)
            for doc_rel in rule["docs"]:
                doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
                assert live_val in doc_text, (
                    f"{item['id']}: live value {live_val!r} from {src_rel} missing from {doc_rel}"
                )


def test_forbidden_doc_tokens_absent() -> None:
    manifest = _load_manifest()
    for item in manifest["couplings"]:
        forbidden = item.get("forbidden_tokens") or []
        if not forbidden:
            continue
        for rel in item.get("docs", []):
            doc_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for tok in forbidden:
                if " " in tok:
                    assert tok not in doc_text, f"{item['id']}: retired/invalid phrase {tok!r} found in {rel}"
                else:
                    assert not _has_token(doc_text, tok), f"{item['id']}: retired/invalid token {tok!r} found in {rel}"
