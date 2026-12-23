# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for unpack.py CENSUS rows assigned to r1j (seed 20261102)."""
from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from actl.envelope import FileBlock, PatchBlock
from actl.layout import Layout
from actl.seq import reconstruct


TAG = "2026-11-02_r1j"


def _ns_proxy(mod: Any, **overrides: Any) -> SimpleNamespace:
    data = {k: getattr(mod, k) for k in dir(mod)}
    data.update(overrides)
    return SimpleNamespace(**data)


def _sprint(tmp_path: Path) -> tuple[Layout, str]:
    layout = Layout(tmp_path / "actl-root")
    layout.ensure_sprint_tree(TAG)
    reconstruct(layout, TAG)
    return layout, TAG


def _bundle_doc(purpose: str, turn_id: str, prefix: str = "abcd1234") -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "role": "architect" if purpose.startswith("architect") else "challenger",
        "purpose": purpose,
        "base_sha": "0" * 40,
        "solution_key_sha256": None,
        "files": [],
        "bundle_sha256": prefix + ("0" * 56),
        "created": "1970-01-01T00:00:00+00:00",
        "model_hint": "unknown",
    }


def _write_turn(layout: Layout, tag: str, turn_id: str, purpose: str, prefix: str = "abcd1234") -> Path:
    turn_dir = layout.turns_dir(tag) / turn_id
    turn_dir.mkdir(parents=True, exist_ok=True)
    (turn_dir / "bundle.json").write_text(
        json.dumps(_bundle_doc(purpose, turn_id, prefix), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return turn_dir


def _envelope(files: dict[str, str], prefix: str = "abcd1234") -> bytes:
    chunks: list[str] = []
    for path, body in files.items():
        chunks.append(f'<<<FILE path="{path}">>>\n{body}\n<<<END_FILE>>>\n')
    chunks.append(f'<<<END_RESPONSE bundle="{prefix}">>>\n')
    return "".join(chunks).encode("utf-8")


def test_ensure_turn_bundle_mkdir_parents_true_when_turns_parent_absent(
    tmp_path: Path,
) -> None:
    """Line 83 parents=True: parent of turn_dir can be absent (unpack --turn before tree)."""
    from actl.unpack import _ensure_turn_bundle

    layout, tag = _sprint(tmp_path)
    shutil.rmtree(layout.runs_dir(tag))
    raw = b'<<<END_RESPONSE bundle="00000000">>>\n'
    turn_dir = _ensure_turn_bundle(layout, tag, "architect-intake", "architect-9", raw)
    assert turn_dir.is_dir()
    assert (turn_dir / "bundle.json").is_file()
    meta = json.loads((turn_dir / "bundle.json").read_text(encoding="utf-8"))
    assert meta["turn_id"] == "architect-9"
    assert meta["purpose"] == "architect-intake"


def test_resolve_unpack_turn_sorts_by_numeric_suffix_not_name(
    tmp_path: Path,
) -> None:
    """S2-R4.2: highest-numbered {role}-{n}, so sort key is int suffix (x[0])."""
    from actl.unpack import resolve_unpack_turn

    layout, tag = _sprint(tmp_path)
    _write_turn(layout, tag, "architect-2", "architect-intake")
    _write_turn(layout, tag, "architect-10", "architect-intake")
    tid, tdir = resolve_unpack_turn(layout, tag, "architect-intake", None)
    assert tid == "architect-10"
    assert tdir.name == "architect-10"


def test_fold_blocks_later_file_supersedes_patch_by_out_path() -> None:
    """S2-R4.8: FILE solution_key.patch supersedes PATCH blocks whose out equals that path."""
    from actl.unpack import _fold_blocks

    patch = PatchBlock(out="solution_key.patch", file="README", body="PATCH-BODY")
    file_b = FileBlock(path="solution_key.patch", body="FILE-BODY")
    files, patches = _fold_blocks([[patch], [file_b]])
    assert [fb.body for fb in files] == ["FILE-BODY"]
    assert patches == []


def test_check_shell_file_syntax_error_writes_json_serializable_shell_error(
    tmp_path: Path,
) -> None:
    """First bash -n (check=False, text=True): E_SHELL_SYNTAX must serialize into unpack.json."""
    from actl.unpack import _check_shell

    script = tmp_path / "probe.sh"
    script.write_text("#!/bin/bash\nif then\n", encoding="utf-8")
    err, _warnings = _check_shell(script)
    assert err is not None
    payload = json.dumps(err.as_dict())
    doc = json.loads(payload)
    assert doc["code"] == "E_SHELL_SYNTAX"
    assert doc["message"] == "bash -n failed"
    assert isinstance(doc["detail"], str)
    assert doc["detail"] != ""


def test_check_shell_parameter_expansion_default_captures_bash_n_output(
    tmp_path: Path,
) -> None:
    """Second bash -n (capture_output=True) must keep the default-fragment diagnostic."""
    from actl.unpack import _check_shell

    script = tmp_path / "probe.sh"
    script.write_text(
        "#!/bin/bash\nset -euo pipefail\nCMD=\"${ACTL_TARGET_CMD:-if [[ then}\"\necho ok\n",
        encoding="utf-8",
    )
    err, _warnings = _check_shell(script)
    assert err is not None
    payload = json.dumps(err.as_dict())
    doc = json.loads(payload)
    assert doc["code"] == "E_SHELL_SYNTAX"
    assert "parameter-expansion" in doc["message"]
    assert isinstance(doc["detail"], str)
    assert doc["detail"] != ""


def test_postparse_schema_message_is_first_sorted_validator_error(
    tmp_path: Path,
) -> None:
    """E_SCHEMA message is verrs[0] after schemas.validate sort; a second error must not be selected."""
    from actl import schemas
    from actl.unpack import _postparse

    layout, tag = _sprint(tmp_path)
    staging = tmp_path / "staging-schema"
    staging.mkdir()
    (staging / "sprint.toml").write_text(
        'live_run = "bogus"\nmax_epochs = 0\n',
        encoding="utf-8",
    )
    doc = {"live_run": "bogus", "max_epochs": 0}
    verrs = schemas.validate("sprint-proposal", doc)
    assert len(verrs) >= 2
    errs, _warnings = _postparse("architect-intake", staging, layout, tag)
    assert errs
    assert errs[0].code == "E_SCHEMA"
    assert errs[0].message == verrs[0]["message"]


def test_atomic_swap_chmod_outbox_770(tmp_path: Path) -> None:
    """S2-R4.7 step 3: after rename, outbox mode is 0o770."""
    from actl.unpack import _atomic_swap

    layout, tag = _sprint(tmp_path)
    role = "architect"
    outbox = layout.outbox(tag, role)
    (outbox / "old.txt").write_text("old\n", encoding="utf-8")
    os.chmod(outbox, 0o700)
    staging = layout.mailboxes(tag) / f".{role}-staging-r1j"
    staging.mkdir()
    (staging / "new.txt").write_text("new\n", encoding="utf-8")
    os.chmod(staging, 0o700)
    _atomic_swap(layout, tag, role, staging)
    swapped = layout.outbox(tag, role)
    assert (swapped / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert stat.S_IMODE(os.lstat(swapped).st_mode) == 0o770


def test_atomic_swap_rollback_rmtree_ignore_errors_still_reraises_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Line 689: ignore_errors hides prev-rmtree failure so the swap OSError is re-raised after restore."""
    import actl.unpack as unpack_mod
    from actl.unpack import _atomic_swap

    layout, tag = _sprint(tmp_path)
    role = "architect"
    outbox = layout.outbox(tag, role)
    (outbox / "preserved.txt").write_text("prior_valid_state\n", encoding="utf-8")
    staging = layout.mailboxes(tag) / f".{role}-staging-r1j"
    staging.mkdir()
    (staging / "new.txt").write_text("staged\n", encoding="utf-8")
    prev = layout.mailboxes(tag) / f".{role}-outbox.prev"

    real_rename = os.rename

    def rename(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst).resolve() == outbox.resolve():
            raise OSError(28, "injected rename ENOSPC")
        return real_rename(src, dst)

    real_rmtree = shutil.rmtree
    destructive: list[str] = []

    def rmtree(path: str | os.PathLike[str], ignore_errors: bool = False, *a: Any, **k: Any) -> None:
        p = Path(path)
        destructive.append(str(p.resolve()))
        if p.resolve() == prev.resolve() or p.name.endswith("-outbox.prev"):
            if ignore_errors:
                return
            raise OSError(13, "injected rmtree EACCES")
        return real_rmtree(path, ignore_errors=ignore_errors, *a, **k)

    monkeypatch.setattr(unpack_mod, "os", _ns_proxy(os, rename=rename))
    monkeypatch.setattr(unpack_mod, "shutil", _ns_proxy(shutil, rmtree=rmtree))

    caught: OSError | None = None
    try:
        _atomic_swap(layout, tag, role, staging)
    except OSError as e:
        caught = e
    assert caught is not None
    assert caught.errno == 28
    assert (outbox / "preserved.txt").read_text(encoding="utf-8") == "prior_valid_state\n"
    root = tmp_path.resolve()
    for p in destructive:
        assert Path(p) == root or root in Path(p).parents


def test_evaluate_parts_staging_mode_770(tmp_path: Path) -> None:
    """S2-R4.7 / D-46: staging is created with mode 0o770 (chmod after mkdir)."""
    from actl.unpack import evaluate_parts

    layout, tag = _sprint(tmp_path)
    staging = layout.mailboxes(tag) / ".architect-staging-r1j"
    prefix = "abcd1234"
    parts = [_envelope({"spec-draft.md": "# draft\n"}, prefix)]
    result = evaluate_parts(
        layout,
        tag,
        "architect-intake",
        expected_prefix=prefix,
        base_sha="0" * 40,
        solution_key_sha256=None,
        parts=parts,
        staging=staging,
    )
    assert result["ok"] is False
    assert staging.is_dir()
    assert stat.S_IMODE(os.lstat(staging).st_mode) == 0o770


def test_unpack_role_mailbox_mode_755(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """unpack chmod of mailboxes/{role} is layout's 0o755, not 0o756."""
    from actl.unpack import unpack

    layout, tag = _sprint(tmp_path)
    _write_turn(layout, tag, "architect-1", "architect-intake")
    role_mb = layout.mailboxes(tag) / "architect"
    os.chmod(role_mb, 0o700)
    payload = tmp_path / "resp.txt"
    payload.write_bytes(_envelope({"spec-draft.md": "# draft\n"}))
    monkeypatch.chdir(tmp_path)
    unpack(
        layout,
        tag,
        "architect-intake",
        turn_id="architect-1",
        file_path=str(payload),
    )
    assert stat.S_IMODE(os.lstat(role_mb).st_mode) == 0o755


def test_unpack_failed_staging_rmtree_ignore_errors_still_writes_unpack_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Line 964: rmtree failure on leftover staging must not skip unpack.json (S2-R4.7 error path)."""
    import actl.unpack as unpack_mod
    from actl.unpack import unpack

    layout, tag = _sprint(tmp_path)
    turn_dir = _write_turn(layout, tag, "architect-1", "architect-intake")
    payload = tmp_path / "resp.txt"
    payload.write_bytes(_envelope({"spec-draft.md": "# draft\n"}))

    real_rmtree = shutil.rmtree
    destructive: list[str] = []

    def rmtree(path: str | os.PathLike[str], ignore_errors: bool = False, *a: Any, **k: Any) -> None:
        p = Path(path)
        destructive.append(str(p.resolve()))
        name = p.name
        if name.startswith(".architect-staging-") or name.startswith(".challenger-staging-"):
            if ignore_errors:
                return
            raise OSError(13, "injected staging rmtree EACCES")
        return real_rmtree(path, ignore_errors=ignore_errors, *a, **k)

    monkeypatch.setattr(unpack_mod, "shutil", _ns_proxy(shutil, rmtree=rmtree))
    monkeypatch.chdir(tmp_path)
    doc = unpack(
        layout,
        tag,
        "architect-intake",
        turn_id="architect-1",
        file_path=str(payload),
    )
    assert doc["ok"] is False
    unpack_path = turn_dir / "unpack.json"
    assert unpack_path.is_file()
    stored = json.loads(unpack_path.read_text(encoding="utf-8"))
    assert stored["ok"] is False
    assert stored["errors"]
    root = tmp_path.resolve()
    for p in destructive:
        assert Path(p) == root or root in Path(p).parents
