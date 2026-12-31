"""App Store contract checks for the AtoolsMobile SwiftPM core."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
IOS_ROOT = REPO_ROOT / "ios" / "AtoolsMobile"
PACKAGE = IOS_ROOT / "Package.swift"
XTOOL = IOS_ROOT / "xtool.yml"
MODELS = IOS_ROOT / "Sources" / "AtoolsMobile" / "Models" / "DomainModels.swift"
CLIENT = IOS_ROOT / "Sources" / "AtoolsMobile" / "Networking" / "MobileApiClient.swift"
SSE = IOS_ROOT / "Sources" / "AtoolsMobile" / "Networking" / "RunSSEStream.swift"
WEBVIEW = IOS_ROOT / "Sources" / "AtoolsMobile" / "WebView" / "ZeroBridgeTaskWebView.swift"
POOL = IOS_ROOT / "Sources" / "AtoolsMobile" / "WebView" / "WebViewLRUPool.swift"

SWIFT_FILES = (PACKAGE, MODELS, CLIENT, SSE, WEBVIEW, POOL)
APP_SWIFT_FILES = (MODELS, CLIENT, SSE, WEBVIEW, POOL)
FORBIDDEN = (
    "WKScriptMessageHandler",
    "SwiftData",
    "@Observable",
    "#Preview",
    "evaluateJavaScript",
)
ALLOWED_IMPORTS = {"Foundation", "SwiftUI", "WebKit", "PackageDescription"}


def _read(path: Path) -> str:
    assert path.is_file(), f"missing required file: {path.relative_to(REPO_ROOT)}"
    return path.read_text(encoding="utf-8")


def _strip_swift_noise(source: str) -> str:
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        if source.startswith("//", i):
            while i < n and source[i] != "\n":
                i += 1
            continue
        if source.startswith("/*", i):
            depth = 1
            i += 2
            while i < n and depth:
                if source.startswith("/*", i):
                    depth += 1
                    i += 2
                elif source.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue
        if source.startswith('"""', i):
            i += 3
            while i < n and not source.startswith('"""', i):
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                i += 1
            i = min(n, i + 3)
            out.append('""')
            continue
        if source[i] == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            out.append('""')
            continue
        out.append(source[i])
        i += 1
    return "".join(out)


def _assert_balanced(path: Path) -> None:
    stripped = _strip_swift_noise(_read(path))
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    for idx, ch in enumerate(stripped):
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            assert stack, f"{path.name}: unmatched closer {ch!r} at {idx}"
            opener = stack.pop()
            assert opener == pairs[ch], (
                f"{path.name}: mismatched {opener!r}/{ch!r} at {idx}"
            )
    assert not stack, f"{path.name}: unclosed {stack!r}"

    if_count = len(re.findall(r"#if\b", stripped))
    endif_count = len(re.findall(r"#endif\b", stripped))
    assert if_count == endif_count, (
        f"{path.name}: #if/#endif imbalance ({if_count} vs {endif_count})"
    )


def test_required_core_files_exist() -> None:
    for path in (*SWIFT_FILES, XTOOL):
        assert path.is_file(), f"missing {path.relative_to(REPO_ROOT)}"


def test_package_and_xtool_identity() -> None:
    package = _read(PACKAGE)
    xtool = _read(XTOOL)
    assert ".iOS(.v17)" in package
    assert 'name: "AtoolsMobile"' in package
    assert "com.atools.mobile" in xtool
    assert re.search(r"^version:\s*1\s*$", xtool, re.MULTILINE)


def test_swift_syntax_is_balanced() -> None:
    for path in SWIFT_FILES:
        _assert_balanced(path)


def test_imports_are_foundation_swiftui_webkit_only() -> None:
    import_re = re.compile(r"^\s*import\s+(\w+)\s*$", re.MULTILINE)
    for path in SWIFT_FILES:
        for module in import_re.findall(_read(path)):
            assert module in ALLOWED_IMPORTS, f"{path.name}: forbidden import {module}"


def test_zero_forbidden_macros_and_bridges() -> None:
    for path in APP_SWIFT_FILES:
        text = _read(path)
        for token in FORBIDDEN:
            assert token not in text, f"{path.name} contains forbidden token {token}"


def test_nonpersistent_datastore() -> None:
    combined = _read(WEBVIEW) + "\n" + _read(POOL)
    assert "WKWebsiteDataStore.nonPersistent()" in combined
    assert "nonPersistent()" in combined


def test_debug_localhost_guard_and_widget_origin() -> None:
    client = _read(CLIENT)
    webview = _read(WEBVIEW)
    combined = client + "\n" + _read(SSE) + "\n" + webview
    assert "#if DEBUG" in combined
    assert "localhost:8787" in combined
    assert "#else" in client
    assert "https" in client
    assert "widgets" in client
    assert re.search(r"#if DEBUG[\s\S]*localhost:8787[\s\S]*#endif", client)


def test_cookie_exchange_conflict_and_sse_cursor() -> None:
    client = _read(CLIENT)
    sse = _read(SSE)
    assert 'POST' in client or 'httpMethod = "POST"' in client
    assert "/v1/auth/cookie" in client
    assert "/v1/actions" in client
    assert "409" in client
    assert "conflictHotReload" in client or "Conflict" in client
    assert "after_seq" in sse
    assert "lastSeq" in sse
    assert "reconnect" in sse.lower() or "pump" in sse


def test_webview_deny_all_and_cookie_bootstrap() -> None:
    text = _read(WEBVIEW)
    assert "WKNavigationDelegate" in text
    assert "WKUIDelegate" in text
    assert "createWebViewWith" in text
    assert "decisionHandler(.cancel)" in text
    assert ".deny" in text
    assert "httpCookieStore" in text
    assert "setCookie" in text
    assert "bootstrapCookies" in text


def test_lru_pool_limit_snapshot_and_memory_flush() -> None:
    pool = _read(POOL)
    assert "maxLiveWebViews = 2" in pool
    assert "takeSnapshot" in pool
    assert "didReceiveMemoryWarningNotification" in pool
    assert "flushForMemoryWarning" in pool
    assert re.search(r"memoryWarningLiveLimit\s*=\s*1", pool)
    assert "liveLimit" in pool


def test_model_parity_starred_lifecycle_cas_keys() -> None:
    models = _read(MODELS)
    required_types = (
        "LifecycleState",
        "SessionSummary",
        "ArtifactMeta",
        "ArtifactStateEnvelope",
        "RunEventFrame",
        "ElicitationSchema",
        "HumanGatePrompt",
        "MobileActionRequest",
    )
    for name in required_types:
        assert name in models, f"missing model {name}"
    for case in ("ephemeral", "active", "archived"):
        assert case in models
    for field in (
        "artifactId",
        "role",
        "lifecycle",
        "expiresAt",
        "starred",
        "schemaVer",
        "rev",
        "distHash",
        "distUrl",
        "seq",
        "tsMs",
        "kind",
        "payload",
    ):
        assert field in models, f"missing field {field}"
    for wire in ("starred", "lifecycle", "expect_rev", "schema_ver"):
        assert wire in models, f"missing wire key {wire}"
    assert "allow_always" in models
    assert "strippingAllowAlways" in models
    assert "Approve Once" in models
    assert "Reject & Steer" in models
