"""S3-PRE WI-1 regressions: coverage.md §3.6, _fresh_qual binding, lock_oracle schema."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "fixtures" / "golden"
TAG = "2026-10-16_public-profiles"
BASE40 = "01d880bc3176cdd8f31d72e67bb3eba54d634378"


def _install(tmp_path: Path):
    from actl.layout import Layout
    from actl.seq import update_state

    root = tmp_path / "root"
    proc = subprocess.run(
        ["bash", str(GOLDEN / "build_golden.sh"), "--install-sprint", str(root), "--tag", TAG],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    layout = Layout(root)
    sdir = layout.sprint_dir(TAG)
    shutil.copytree(sdir / "oracle-003", sdir / "oracle-draft-003")
    update_state(
        layout,
        TAG,
        {
            "active_oracle": None,
            "active_contract": None,
            "active_oracle_draft": "oracle-draft-003",
            "active_stage": "oracle",
            "status": "draft",
        },
    )
    return layout


def _write_cov(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_coverage_map_accepts_arrow_unicode_colon_and_optional_prefix(tmp_path):
    from actl.qualify import parse_coverage_map

    cov = _write_cov(
        tmp_path / "coverage.md",
        "\n".join(
            [
                "# heading ignored",
                "",
                "  # also a heading",
                "R1 -> 01_public.sh, probe.sh",
                "mutants/contact_leak.patch -> 02_no_email.sh",
                "avatar_drop.patch → 01_public.sh",
                "private_200.patch: 03_private_404.sh, 02",
            ]
        )
        + "\n",
    )
    mapped = parse_coverage_map(cov)
    assert mapped == {
        "contact_leak.patch": ["02_no_email.sh"],
        "avatar_drop.patch": ["01_public.sh"],
        "private_200.patch": ["03_private_404.sh", "02"],
    }
    assert "R1" not in mapped


def test_parse_coverage_map_golden_still_maps_mutants():
    from actl.qualify import parse_coverage_map

    mapped = parse_coverage_map(GOLDEN / "sprint" / "oracle" / "coverage.md")
    assert mapped["contact_leak.patch"] == ["02_no_email.sh"]
    assert mapped["avatar_drop.patch"] == ["01_public.sh"]


def test_parse_coverage_map_rejects_malformed_and_duplicate(tmp_path):
    from actl.errors import StateIntegrityError
    from actl.qualify import parse_coverage_map

    bad = tmp_path / "bad.md"
    _write_cov(bad, "this is not a mapping line\n")
    with pytest.raises(StateIntegrityError, match="coverage.md"):
        parse_coverage_map(bad)
    dup = tmp_path / "dup.md"
    _write_cov(dup, "foo.patch -> a.sh\nmutants/foo.patch → b.sh\n")
    with pytest.raises(StateIntegrityError, match="coverage.md"):
        parse_coverage_map(dup)
    empty_rhs = tmp_path / "empty.md"
    _write_cov(empty_rhs, "foo.patch -> ,,,\n")
    with pytest.raises(StateIntegrityError, match="coverage.md"):
        parse_coverage_map(empty_rhs)
    empty_r = tmp_path / "empty_r.md"
    _write_cov(empty_r, "R1 -> ,,,\n")
    with pytest.raises(StateIntegrityError, match="coverage.md"):
        parse_coverage_map(empty_r)


def test_locate_proof_two_digit_unique_zero_and_ambiguous(tmp_path):
    from actl.qualify import _locate_proof

    draft = tmp_path / "draft"
    proofs = draft / "proofs"
    proofs.mkdir(parents=True)
    unique = proofs / "07_no_email.sh"
    unique.write_text("#!/bin/sh\n", encoding="utf-8")
    (proofs / "01_public.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (proofs / "01_extra.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (draft / "probe.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    assert _locate_proof(draft, "07") == unique
    assert _locate_proof(draft, "01") is None
    assert _locate_proof(draft, "99") is None
    assert _locate_proof(draft, "01_public.sh") == proofs / "01_public.sh"
    assert _locate_proof(draft, "probe.sh") == draft / "probe.sh"
    assert _locate_proof(draft, "proofs/07_no_email.sh") == unique


def _bind_qual(tmp_path: Path, *, base: str = BASE40, key_bytes: bytes = b"key-a"):
    from actl.hashing import file_sha256, manifest_sha256
    from actl.qualify import _fresh_qual

    sdir = tmp_path / "sprint"
    draft = sdir / "oracle-draft-003"
    draft.mkdir(parents=True)
    (draft / "scope.txt").write_text("ALLOW: src/\n", encoding="utf-8")
    key = sdir / "solution_key-002.patch"
    key.write_bytes(key_bytes)
    doc = json.loads((GOLDEN / "artifacts" / "valid" / "qualification" / "qualification_base.json").read_text(encoding="utf-8"))
    doc["manifest_sha256"] = manifest_sha256(draft)
    doc["base_sha"] = base
    doc["spec"] = "spec-001.md"
    (sdir / "qualification-004.json").write_text(json.dumps(doc), encoding="utf-8")
    (sdir / f".{doc['id']}.key.json").write_text(json.dumps({"sha256": file_sha256(key)}), encoding="utf-8")
    return _fresh_qual, sdir, draft, key, doc


def test_fresh_qual_binds_base_sha_and_solution_key_digest(tmp_path):
    _fresh_qual, sdir, draft, key, doc = _bind_qual(tmp_path)
    assert _fresh_qual(sdir, draft, "spec-001.md", BASE40, key) == doc
    assert _fresh_qual(sdir, draft, "spec-001", BASE40, key) == doc
    other_base = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert _fresh_qual(sdir, draft, "spec-001.md", other_base, key) is None
    key.write_bytes(b"key-b")
    assert _fresh_qual(sdir, draft, "spec-001.md", BASE40, key) is None


def test_fresh_qual_stale_without_sidecar_or_on_draft_edit(tmp_path):
    _fresh_qual, sdir, draft, key, _doc = _bind_qual(tmp_path)
    (sdir / ".qualification-004.key.json").unlink()
    assert _fresh_qual(sdir, draft, "spec-001.md", BASE40, key) is None
    _fresh_qual2, sdir2, draft2, key2, _ = _bind_qual(tmp_path / "edit")
    (draft2 / "extra.txt").write_text("touched\n", encoding="utf-8")
    assert _fresh_qual2(sdir2, draft2, "spec-001.md", BASE40, key2) is None


def test_lock_oracle_defaults_live_run_none_when_missing(tmp_path):
    import tomllib

    from actl import qualify as q

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    (draft / "mutants" / "avatar_drop.patch").unlink()
    path = layout.sprint_toml(TAG)
    path.write_text(re.sub(r"^live_run\s*=.*\n", "", path.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")
    assert re.search(r"^live_run\s*=", path.read_text(encoding="utf-8"), flags=re.M) is None
    result = q.lock_oracle(layout, TAG)
    assert result["locked"] is True
    sprint = tomllib.loads(layout.sprint_toml(TAG).read_text(encoding="utf-8"))
    assert sprint["status"] == "frozen"
    assert sprint["live_run"] == "none"


def test_lock_oracle_validates_schema_before_write(tmp_path):
    from actl import qualify as q
    from actl.errors import StateIntegrityError

    layout = _install(tmp_path)
    draft = layout.sprint_dir(TAG) / "oracle-draft-003"
    (draft / "mutants" / "avatar_drop.patch").unlink()
    path = layout.sprint_toml(TAG)
    body = path.read_text(encoding="utf-8")
    if re.search(r"^live_run\s*=", body, flags=re.M):
        body = re.sub(r"^live_run\s*=.*$", 'live_run = "bogus"', body, flags=re.M)
    else:
        body += 'live_run = "bogus"\n'
    path.write_text(body + "# canary-no-rewrite\n", encoding="utf-8")
    sdir = layout.sprint_dir(TAG)
    before_oracles = {p.name for p in sdir.glob("oracle-*") if p.is_dir()}
    with pytest.raises(StateIntegrityError, match="sprint schema"):
        q.lock_oracle(layout, TAG)
    after = path.read_text(encoding="utf-8")
    assert 'live_run = "bogus"' in after
    assert "# canary-no-rewrite" in after
    assert {p.name for p in sdir.glob("oracle-*") if p.is_dir()} == before_oracles


def test_lock_oracle_requalifies_when_solution_key_bytes_change(tmp_path, monkeypatch):
    from actl import qualify as q

    layout = _install(tmp_path)
    sdir = layout.sprint_dir(TAG)
    (sdir / "oracle-draft-003" / "mutants" / "avatar_drop.patch").unlink()
    first = q.qualify_oracle(layout, TAG)
    assert first["diagnostic_case"] == "none"
    key = sdir / "solution_key-002.patch"
    payload = key.read_bytes()
    key.unlink()
    key.write_bytes(payload + b"\n")
    calls = {"n": 0}
    real = q.qualify_oracle

    def _wrapped(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(q, "qualify_oracle", _wrapped)
    routed = q.lock_oracle(layout, TAG)
    assert calls["n"] == 1
    assert routed["locked"] is True
