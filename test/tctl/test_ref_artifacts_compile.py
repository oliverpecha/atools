"""Compile dogfood artifacts through tctl.compiler and assert the 75/25 shell."""
from __future__ import annotations

import os
import re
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
from tctl.compiler import compile_view  # noqa: E402
from tctl.csp_lint import lint_text  # noqa: E402
from tctl.protocol import EXIT_OK  # noqa: E402
from tctl.ref_artifacts import DRIFT_BOARD_SOURCE, WATCHDOG_MATRIX_SOURCE  # noqa: E402
from tctl.web_shell import CHROME_FRACTION, STAGE_FRACTION, render_shell  # noqa: E402
from tctl.web_shell.shell_assets import SHELL_JS  # noqa: E402

import pytest  # noqa: E402

ARTIFACTS = (
    ("drift_board", DRIFT_BOARD_SOURCE),
    ("watchdog_matrix", WATCHDOG_MATRIX_SOURCE),
)

_JS_ID_RE = re.compile(r"""\$\(\s*["']([^"']+)["']\s*\)""")
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*["']([^"']+)["']""")
_NESTED_BUTTON_RE = re.compile(
    r"<button\b[^>]*>(?:(?!</button>)[\s\S])*<button\b",
    re.IGNORECASE,
)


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
    assert DRIFT_BOARD_SOURCE.is_file()
    assert WATCHDOG_MATRIX_SOURCE.is_file()


@pytest.mark.parametrize("aid,source", ARTIFACTS)
def test_ref_artifact_compiles_through_csp_gate(tctl_root: Path, aid: str, source: Path) -> None:
    raw = source.read_text(encoding="utf-8")
    assert lint_text(raw, str(source)) == []
    result = compile_view(aid, source, root=tctl_root)
    assert result.exit_code == EXIT_OK
    assert result.dist_hash
    assert result.index_html is not None
    index = result.index_html
    assert index.is_file()
    assert index.name == "index.html"
    assert index.parent.name == result.dist_hash
    assert index.parent.parent.name == "dist"
    html = index.read_text(encoding="utf-8")
    assert html.strip()
    dist_files = list(index.parent.iterdir())
    assert dist_files == [index]
    assert lint_text(html, "index.html") == []
    assert "<script>" in html
    assert 'id="root"' in html
    lowered = raw.lower() + html.lower()
    assert "window.webkit" not in lowered
    assert "localstorage" not in lowered
    assert "document.cookie" not in lowered
    assert "https://" not in raw
    assert "postPatch" in raw or "persistPatch" in raw
    assert "expect_rev" in raw
    assert "schema_ver" in raw
    assert "/v1/actions" in raw


def test_workspace_shell_renders_75_25_layout() -> None:
    html = render_shell()
    assert html.strip()
    assert lint_text(html, "shell.html") == []
    assert STAGE_FRACTION == 0.75
    assert CHROME_FRACTION == 0.25
    assert 'data-fraction="0.75"' in html
    assert 'data-fraction="0.25"' in html
    assert "height: 75%" in html
    assert "height: 25%" in html
    assert 'sandbox="allow-scripts"' in html
    assert "<iframe" in html
    assert "/v1/artifacts/" in html
    assert "/state" in html
    assert "HttpOnly" in html
    assert "★" in html
    assert "Approve Once" in html
    assert ">Reject<" in html
    assert "Allow Always" not in html
    assert "tctl ask" in html
    assert "EventSource" in html
    assert "apple-mobile-web-app-capable" in html
    assert "localhost:8787" in html
    assert "document.cookie" not in html
    assert "localStorage" not in html
    assert "window.webkit" not in html


def test_shell_js_dom_ids_match_rendered_html() -> None:
    html = render_shell()
    html_ids = set(_HTML_ID_RE.findall(html))
    js_ids = set(_JS_ID_RE.findall(SHELL_JS))
    assert js_ids, "SHELL_JS must reference DOM ids via $()"
    missing = sorted(js_ids - html_ids)
    assert missing == [], f"SHELL_JS ids missing from rendered HTML: {missing}"
    assert "steer-bar" in js_ids
    assert "steer-bar" in html_ids
    assert 'id="steer-bar"' in html
    assert '$("steer-bar")' in SHELL_JS
    assert '$("steer-form")' not in SHELL_JS
    assert 'createElement("div")' in SHELL_JS
    assert "star-toggle" in SHELL_JS
    switcher_js = SHELL_JS.split("function renderSwitcher", 1)[1].split("function persistStar", 1)[0]
    assert 'createElement("button")' in switcher_js
    assert 'chip = document.createElement("div")' in switcher_js
    assert _NESTED_BUTTON_RE.search(html) is None
