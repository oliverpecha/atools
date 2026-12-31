"""Contract checks for the native SwiftUI Paradigm-A deck and App Store sheets."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "ios" / "AtoolsMobile" / "Sources" / "AtoolsMobile"
VIEWS = SRC / "Views"

APP = SRC / "AtoolsMobileApp.swift"
DECK = VIEWS / "ParadigmADeckView.swift"
GRID = VIEWS / "BirdsEyeGridView.swift"
BAR = VIEWS / "ModularBottomBar.swift"
SHEETS = VIEWS / "ElicitationAndGateSheets.swift"
CONSENT = VIEWS / "ConsentAndReportSheet.swift"

SWIFT_FILES = (APP, DECK, GRID, BAR, SHEETS, CONSENT)

FORBIDDEN = (
    "SwiftData",
    "#Preview",
    "WKScriptMessageHandler",
    "Allow Always",
    "AllowAlways",
    "allow_always",
    "ALLOW_ALWAYS",
)

OBSERVABLE_MACRO = re.compile(r"@Observable\b")


def _read(path: Path) -> str:
    assert path.is_file(), f"missing required source: {path.relative_to(REPO)}"
    return path.read_text(encoding="utf-8")


def _strip_swift_noise(source: str) -> str:
    """Remove comments and string literals so delimiter counts stay honest."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue
        if ch == '"':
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
        out.append(ch)
        i += 1
    return "".join(out)


def _assert_balanced(path: Path, source: str) -> None:
    stripped = _strip_swift_noise(source)
    pairs = {")": "(", "]": "[", "}": "{"}
    opening = set(pairs.values())
    stack: list[str] = []
    for ch in stripped:
        if ch in opening:
            stack.append(ch)
        elif ch in pairs:
            assert stack, f"{path.name}: unmatched closer {ch}"
            top = stack.pop()
            assert top == pairs[ch], f"{path.name}: expected closer for {top}, found {ch}"
    assert not stack, f"{path.name}: unclosed delimiters {stack}"


@pytest.fixture(scope="module")
def sources() -> dict[Path, str]:
    return {path: _read(path) for path in SWIFT_FILES}


def test_required_swift_files_exist() -> None:
    missing = [str(path.relative_to(REPO)) for path in SWIFT_FILES if not path.is_file()]
    assert missing == []


def test_swift_delimiters_are_balanced(sources: dict[Path, str]) -> None:
    for path, text in sources.items():
        _assert_balanced(path, text)


def test_zero_forbidden_macros_and_bridges(sources: dict[Path, str]) -> None:
    for path, text in sources.items():
        for token in FORBIDDEN:
            assert token not in text, f"{path.name} contains forbidden token {token!r}"
        assert OBSERVABLE_MACRO.search(text) is None, f"{path.name} uses @Observable macro"
        assert "import SwiftUI" in text, f"{path.name} must import SwiftUI"


def test_observable_object_state_model(sources: dict[Path, str]) -> None:
    joined = "\n".join(sources.values())
    assert "ObservableObject" in joined
    assert "@Published" in joined
    assert "@StateObject" in joined
    assert r"isLuminanceReduced" in joined
    assert r"@Environment(\.isLuminanceReduced)" in joined


def test_app_gates_network_and_prompts_behind_consent(sources: dict[Path, str]) -> None:
    app = sources[APP]
    assert "@main" in app
    assert "AtoolsMobileApp" in app
    assert "ConsentAndReportSheet" in app
    assert "cloudLLMConsentGranted" in app
    assert "networkAccessEnabled" in app
    assert "promptAccessEnabled" in app
    consent = sources[CONSENT]
    assert "5.1.2(i)" in consent
    assert "third-party" in consent.lower() or "Third-party" in consent
    assert "cloud LLM" in consent
    assert "interactiveDismissDisabled(true)" in consent


def test_guideline_512i_consent_and_12_report_hide(sources: dict[Path, str]) -> None:
    consent = sources[CONSENT]
    assert "5.1.2(i)" in consent
    assert "Report Artifact" in consent
    assert "Hide Artifact" in consent
    assert "1.2" in consent
    deck = sources[DECK]
    assert "Report / Hide" in deck
    assert "ConsentAndReportSheet" in deck


def test_human_gate_has_once_and_steer_only(sources: dict[Path, str]) -> None:
    sheets = sources[SHEETS]
    assert "tctl ask" in sheets
    assert "Approve Once" in sheets
    assert "Reject & Steer" in sheets
    joined = "\n".join(sources.values())
    lowered = joined.lower()
    assert "allow always" not in lowered
    assert "allow_always" not in lowered
    assert "allowalways" not in lowered


def test_paradigm_a_deck_stage_star_ttl_and_edges(sources: dict[Path, str]) -> None:
    deck = sources[DECK]
    assert "0.75" in deck
    assert "0.25" in deck
    assert "★" in deck
    assert "starred" in deck
    assert "toggleStarred" in deck
    assert "ephemeral" in deck
    assert "TTL" in deck
    assert "MagnificationGesture" in deck
    assert "BirdsEyeGridView" in deck
    assert "24" in deck
    assert "screenEdgeExclusion" in deck
    assert "safeAreaInsets.bottom" in deck


def test_birds_eye_grid_filters_and_archive(sources: dict[Path, str]) -> None:
    grid = sources[GRID]
    assert "LazyVGrid" in grid
    assert grid.count("GridItem(.flexible()") >= 2
    assert "active" in grid
    assert "starred" in grid
    assert "ephemeral" in grid
    assert "Archive" in grid
    assert "archiveArtifact" in grid
    assert "DragGesture" in grid


def test_modular_bottom_bar_gesture_slots(sources: dict[Path, str]) -> None:
    bar = sources[BAR]
    assert "horizontal-swipe deck flipper" in bar
    assert "pull-up MC transcript" in bar
    assert "ready-prompt" in bar
    assert "push-to-talk" in bar
    assert "seq" in bar
    assert "quick-action wildcard" in bar
    assert "DragGesture" in bar
    assert "flipDeck" in bar
    assert "showTranscript" in bar
