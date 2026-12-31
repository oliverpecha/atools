"""tctl CAS engine, CSP/esbuild exit-code-2 compiler, and import guard."""
from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src"
for _path in (str(_REPO_ROOT), str(_SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
_pp = os.environ.get("PYTHONPATH", "")
_parts = [p for p in _pp.split(os.pathsep) if p]
for _path in (str(_SRC), str(_REPO_ROOT)):
    if _path not in _parts:
        _parts.insert(0, _path)
os.environ["PYTHONPATH"] = os.pathsep.join(_parts)

import tctl  # noqa: E402
import src.tctl  # noqa: E402
from tctl.cas_state import CasConflictError, patch_state, read_meta, read_state  # noqa: E402
from tctl.compiler import compile_view  # noqa: E402
from tctl.protocol import (  # noqa: E402
    EXIT_CAS_CONFLICT,
    EXIT_OK,
    EXIT_SELF_REPAIR,
    AskRequest,
    StatePatchRequest,
    ViewPublishRequest,
    encode_ndjson,
    parse_request,
)

import pytest  # noqa: E402

VALID_TSX = """\
const title: string = "tctl";
const view = <div className="app">{title}</div>;
document.body.setAttribute("data-title", title);
void view;
"""

BROKEN_TSX = """\
const title: string = "tctl";
const view = <div className="app">{title}</div>
const oops = <span>
"""

WEBKIT_TSX = """\
const view = <div>bridge</div>;
window.webkit.messageHandlers.tctl.postMessage("x");
void view;
"""

EXTERNAL_HTML = """\
<!DOCTYPE html>
<html><body>
<script src="https://cdn.example.invalid/app.js"></script>
</body></html>
"""

FIXED_TSX = """\
const title: string = "repaired";
const view = <main>{title}</main>;
document.body.setAttribute("data-title", title);
void view;
"""


@pytest.fixture
def tctl_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lock = tmp_path / "heavy.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_HEAVY_LOCK", str(lock))
    monkeypatch.setenv("TCTL_ROOT", str(tmp_path))
    return tmp_path


def test_clean_env_imports_resolve() -> None:
    assert tctl.EXIT_OK == 0
    assert src.tctl.EXIT_SELF_REPAIR == 2
    assert tctl.EXIT_CAS_CONFLICT == 3
    frame = encode_ndjson(AskRequest(prompt="ready?"))
    parsed = parse_request(frame)
    assert isinstance(parsed, AskRequest)
    patch = parse_request(
        encode_ndjson(
            StatePatchRequest(aid="a1", expect_rev=0, schema_ver=1, patch={"k": 1})
        )
    )
    assert isinstance(patch, StatePatchRequest)
    pub = parse_request(encode_ndjson(ViewPublishRequest(aid="a1", source="view.tsx")))
    assert isinstance(pub, ViewPublishRequest)


def test_valid_tsx_publish(tctl_root: Path, tmp_path: Path) -> None:
    src_path = tmp_path / "view.tsx"
    src_path.write_text(VALID_TSX, encoding="utf-8")
    result = compile_view("demo", src_path, root=tctl_root)
    assert result.exit_code == EXIT_OK
    assert result.index_html is not None and result.index_html.is_file()
    html = result.index_html.read_text(encoding="utf-8")
    assert "<script>" in html
    assert result.dist_hash
    meta = read_meta("demo", root=tctl_root)
    assert meta["dist_hash"] == result.dist_hash
    assert meta["schema_ver"] == 1


def test_broken_jsx_returns_exit_2_with_line(tctl_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src_path = tmp_path / "broken.tsx"
    src_path.write_text(BROKEN_TSX, encoding="utf-8")
    result = compile_view("broken", src_path, root=tctl_root)
    captured = capsys.readouterr()
    err = result.stderr + captured.err
    assert result.exit_code == EXIT_SELF_REPAIR
    assert any(ch.isdigit() for ch in err)
    assert ":2:" in err or ":3:" in err or "broken.tsx:" in err


def test_csp_rejects_webkit_and_external_script(
    tctl_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    webkit = tmp_path / "webkit.tsx"
    webkit.write_text(WEBKIT_TSX, encoding="utf-8")
    webkit_result = compile_view("csp1", webkit, root=tctl_root)
    webkit_err = webkit_result.stderr + capsys.readouterr().err
    assert webkit_result.exit_code == EXIT_SELF_REPAIR
    assert "window.webkit" in webkit_err or "messageHandlers" in webkit_err
    assert ":" in webkit_err

    external = tmp_path / "ext.html"
    external.write_text(EXTERNAL_HTML, encoding="utf-8")
    ext_result = compile_view("csp2", external, root=tctl_root)
    ext_err = ext_result.stderr + capsys.readouterr().err
    assert ext_result.exit_code == EXIT_SELF_REPAIR
    assert "3:" in ext_err or "script" in ext_err.lower() or "external" in ext_err


def test_broken_then_fixed_self_repair_loop(tctl_root: Path, tmp_path: Path) -> None:
    src_path = tmp_path / "loop.tsx"
    src_path.write_text(BROKEN_TSX, encoding="utf-8")
    first = compile_view("loop", src_path, root=tctl_root)
    assert first.exit_code == EXIT_SELF_REPAIR
    src_path.write_text(FIXED_TSX, encoding="utf-8")
    second = compile_view("loop", src_path, root=tctl_root)
    assert second.exit_code == EXIT_OK
    assert second.index_html is not None and second.index_html.is_file()


def test_cas_disjoint_merge_and_conflicts(tctl_root: Path) -> None:
    first = patch_state("cas", {"alpha": 1}, expect_rev=0, schema_ver=1, root=tctl_root)
    assert first["rev"] == 1
    second = patch_state("cas", {"beta": 2}, expect_rev=1, schema_ver=1, root=tctl_root)
    assert second["rev"] == 2
    rebased = patch_state("cas", {"gamma": 3}, expect_rev=1, schema_ver=1, root=tctl_root)
    assert rebased["rev"] == 3
    assert rebased["data"] == {"alpha": 1, "beta": 2, "gamma": 3}

    with pytest.raises(CasConflictError) as same_key:
        patch_state("cas", {"beta": 9}, expect_rev=1, schema_ver=1, root=tctl_root)
    assert same_key.value.exit_code == EXIT_CAS_CONFLICT

    with pytest.raises(CasConflictError) as schema:
        patch_state("cas", {"delta": 4}, expect_rev=3, schema_ver=99, root=tctl_root)
    assert schema.value.exit_code == EXIT_CAS_CONFLICT

    state = read_state("cas", root=tctl_root)
    assert state["rev"] == 3
    assert state["data"]["beta"] == 2
