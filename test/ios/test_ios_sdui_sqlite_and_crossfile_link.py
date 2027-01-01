"""SQLite3 WAL cache, native SDUI catalog, extractor protocol, and SwiftPM cross-file audit."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "ios" / "AtoolsMobile" / "Sources" / "AtoolsMobile"
STORE = SRC / "Storage" / "LocalArtifactSQLiteStore.swift"
CATALOG = SRC / "SDUI" / "DeclarativeWidgetCatalog.swift"
EXTRACTOR = SRC / "Intelligence" / "LocalExtractorProtocol.swift"

CORE_FILES = (
    SRC / "Models" / "DomainModels.swift",
    SRC / "Networking" / "MobileApiClient.swift",
    SRC / "Networking" / "RunSSEStream.swift",
    SRC / "WebView" / "ZeroBridgeTaskWebView.swift",
    SRC / "WebView" / "WebViewLRUPool.swift",
)
DECK_FILES = (
    SRC / "AtoolsMobileApp.swift",
    SRC / "Views" / "ParadigmADeckView.swift",
    SRC / "Views" / "BirdsEyeGridView.swift",
    SRC / "Views" / "ModularBottomBar.swift",
    SRC / "Views" / "ElicitationAndGateSheets.swift",
    SRC / "Views" / "ConsentAndReportSheet.swift",
)
SQLITE_SDUI_FILES = (STORE, CATALOG, EXTRACTOR)

CORE_MODELS = (
    "LifecycleState",
    "JSONValue",
    "SessionSummary",
    "ArtifactMeta",
    "ArtifactStateEnvelope",
    "RunEventFrame",
    "ElicitationField",
    "ElicitationSchema",
    "HumanGatePrompt",
    "MobileActionRequest",
)
DECK_TYPES = (
    "DeckSessionStore",
    "AtoolsMobileApp",
    "ParadigmADeckView",
    "BirdsEyeGridView",
    "ModularBottomBar",
    "ConsentAndReportSheet",
)
SQLITE_SDUI_TYPES = (
    "LocalArtifactSQLiteStore",
    "CachedArtifactState",
    "DeclarativeWidgetCatalog",
    "MetricCard",
    "ComparisonTable",
    "BoundSliderControl",
    "StatusToggleRow",
    "AlertBanner",
    "LocalExtractorProtocol",
    "LocalStructuredExtractor",
    "FallbackRuleExtractor",
)

ALLOWED_IMPORTS = {
    "Foundation",
    "SwiftUI",
    "WebKit",
    "Combine",
    "SQLite3",
    "FoundationModels",
}
FORBIDDEN_MACROS = ("SwiftData", "@Model", "@Observable")
TYPE_DECL = re.compile(
    r"^(?:(?:public|internal|private|fileprivate|open|final|indirect)\s+)*"
    r"(?:struct|class|enum|protocol|actor)\s+(\w+)",
    re.MULTILINE,
)
IMPORT_RE = re.compile(r"^\s*import\s+(\w+)\s*$", re.MULTILINE)


def _read(path: Path) -> str:
    assert path.is_file(), f"missing required source: {path.relative_to(REPO)}"
    return path.read_text(encoding="utf-8")


def _all_swift_files() -> list[Path]:
    files = sorted(SRC.rglob("*.swift"))
    assert files, f"no Swift sources under {SRC.relative_to(REPO)}"
    return files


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
            assert opener == pairs[ch], f"{path.name}: mismatched {opener!r}/{ch!r} at {idx}"
    assert not stack, f"{path.name}: unclosed {stack!r}"
    if_count = len(re.findall(r"#if\b", stripped))
    endif_count = len(re.findall(r"#endif\b", stripped))
    assert if_count == endif_count, (
        f"{path.name}: #if/#endif imbalance ({if_count} vs {endif_count})"
    )


def test_required_sqlite_sdui_files_exist() -> None:
    for path in SQLITE_SDUI_FILES:
        assert path.is_file(), f"missing {path.relative_to(REPO)}"


def test_sqlite3_wal_schema_without_swiftdata() -> None:
    text = _read(STORE)
    assert re.search(r"^\s*import SQLite3\s*$", text, re.MULTILINE)
    assert "sqlite3_open" in text
    assert "PRAGMA journal_mode=WAL" in text
    assert "WAL" in text
    for token in ("SessionSummary", "ArtifactMeta", "ArtifactStateEnvelope"):
        assert token in text, f"store missing model {token}"
    for column in ("rev", "schema_ver", "starred", "lifecycle", "expires_at"):
        assert column in text, f"WAL schema missing {column}"
    assert "snapshot" in text.lower()
    assert "png" in text.lower()
    for token in FORBIDDEN_MACROS:
        assert token not in text, f"store contains forbidden token {token}"
    assert "import SwiftData" not in text


def test_closed_sdui_catalog_state_patching() -> None:
    text = _read(CATALOG)
    assert "import SwiftUI" in text
    for name in (
        "MetricCard",
        "ComparisonTable",
        "BoundSliderControl",
        "StatusToggleRow",
        "AlertBanner",
    ):
        assert f"struct {name}" in text, f"closed catalog missing {name}"
    assert "ArtifactStateEnvelope" in text
    assert "envelope.data" in text or ".data" in text
    assert "MobileActionRequest.statePatch" in text
    assert "expect_rev" in text
    assert "schema_ver" in text
    assert "$0" in text
    for token in FORBIDDEN_MACROS:
        assert token not in text, f"catalog contains forbidden token {token}"


def test_local_extractor_protocol_without_foundation_models() -> None:
    text = _read(EXTRACTOR)
    assert "protocol LocalExtractorProtocol" in text
    assert "LocalStructuredExtractor" in text
    assert "FallbackRuleExtractor" in text
    assert "normalizeVoiceNoteReceipt" in text
    assert "#if canImport(FoundationModels)" in text
    assert "#endif" in text
    unguarded = []
    in_guard = 0
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#if canImport(FoundationModels)"):
            in_guard += 1
            continue
        if stripped.startswith("#endif") and in_guard:
            in_guard -= 1
            continue
        if re.match(r"import\s+FoundationModels\b", stripped) and in_guard == 0:
            unguarded.append(stripped)
    assert unguarded == [], "FoundationModels must stay behind canImport"
    for token in FORBIDDEN_MACROS:
        assert token not in text, f"extractor contains forbidden token {token}"
    _assert_balanced(EXTRACTOR)


def test_crossfile_swiftpm_tree_consistency() -> None:
    swift_files = _all_swift_files()
    required = (*CORE_FILES, *DECK_FILES, *SQLITE_SDUI_FILES)
    missing = [str(path.relative_to(REPO)) for path in required if not path.is_file()]
    assert missing == [], f"missing SwiftPM sources: {missing}"

    joined = "\n".join(_read(path) for path in swift_files)
    for name in (*CORE_MODELS, *DECK_TYPES, *SQLITE_SDUI_TYPES):
        assert name in joined, f"missing cross-file symbol {name}"

    models = _read(SRC / "Models" / "DomainModels.swift")
    store = _read(STORE)
    catalog = _read(CATALOG)
    for name in ("SessionSummary", "ArtifactMeta", "ArtifactStateEnvelope", "MobileActionRequest"):
        assert name in models
        if name != "MobileActionRequest":
            assert name in store
        else:
            assert name in catalog
    assert "ArtifactStateEnvelope" in catalog

    declarations: dict[str, list[str]] = defaultdict(list)
    for path in swift_files:
        _assert_balanced(path)
        source = _read(path)
        for module in IMPORT_RE.findall(source):
            assert module in ALLOWED_IMPORTS, f"{path.name}: forbidden import {module}"
        if module_is_foundation_models_unguarded(source):
            raise AssertionError(f"{path.name}: unguarded FoundationModels import")
        for token in ("SwiftData", "@Model"):
            assert token not in source, f"{path.name} contains forbidden token {token}"
        stripped = _strip_swift_noise(source)
        for match in TYPE_DECL.finditer(stripped):
            declarations[match.group(1)].append(str(path.relative_to(REPO)))

    duplicates = {
        name: files for name, files in declarations.items() if len(files) > 1
    }
    assert duplicates == {}, f"duplicate top-level types: {duplicates}"


def module_is_foundation_models_unguarded(source: str) -> bool:
    in_guard = 0
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("#if canImport(FoundationModels)"):
            in_guard += 1
            continue
        if stripped.startswith("#endif") and in_guard:
            in_guard -= 1
            continue
        if re.match(r"import\s+FoundationModels\b", stripped) and in_guard == 0:
            return True
    return False
