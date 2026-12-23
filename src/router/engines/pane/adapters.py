from __future__ import annotations
import os
import re
from typing import Dict, List, Optional
import sys

def _pane_facade():
    mod = sys.modules.get("router.engines.pane")
    if mod is None:
        import router.engines.pane as mod
    return mod


class BasePaneAdapter:
    """Base interface for engine-specific TUI pane parsing."""

    engine_name: str = "generic"

    def is_idle(self, pane_text: str) -> bool:
        if not pane_text:
            return False
        if _pane_facade()._approval_overlay_live(pane_text) or _pane_facade()._question_overlay_live(pane_text):
            return False
        lines = [ln.rstrip() for ln in pane_text.splitlines()]
        nonempty = [ln for ln in lines if ln.strip()]
        if not nonempty:
            return False

        recent = "\n".join(nonempty[-14:])
        if _pane_facade()._hud_looks_busy(recent):
            return False

        tail = nonempty[-10:]
        prompt_idx = None
        for idx, ln in enumerate(tail):
            if _pane_facade()._is_followup_or_prompt_line(ln):
                prompt_idx = idx

        if prompt_idx is not None:
            hud_below = "\n".join(tail[prompt_idx + 1 :])
            if _pane_facade()._line_has_active_status_word(hud_below) or _pane_facade()._hud_looks_busy(hud_below):
                return False
            return True

        if _pane_facade()._line_has_active_status_word("\n".join(nonempty[-3:])):
            return False

        last_stripped = nonempty[-1].strip()
        last_lstrip = last_stripped.lstrip()
        tail_lower = "\n".join(tail).lower()
        if (
            last_lstrip.startswith("❯")
            or last_lstrip.startswith("›")
            or last_lstrip.startswith("»")
            or last_lstrip.startswith("→")
            or last_lstrip == ">"
            or last_lstrip.startswith("> ")
            or _pane_facade().re.match(r"^>\s*$", last_stripped)
        ):
            return True

        for hint in _pane_facade()._IDLE_HINTS:
            if hint in tail_lower:
                return True

        for ln in reversed(tail):
            s = ln.strip()
            if s in (">", "❯") or s.startswith("❯") or _pane_facade().re.match(r"^>\s*$", s):
                return True

        return False

    def _is_bottom_footer_line(self, stripped: str) -> bool:
        low = stripped.lower()
        return (
            "add a follow-up" in low
            or "ctrl+c to stop" in low
            or "enter to send" in low
            or stripped.startswith("→")
            or stripped.startswith("❯")
            or stripped.startswith(">")
            or stripped.startswith("( O)>")
            or stripped.startswith("⏱")
            or low.startswith("cost:")
            or bool(_pane_facade().re.match(r"^[━╌─]+\s+\d+%", stripped))
        )

    def _drop_chrome_line(self, stripped: str) -> bool:
        return bool(
            _pane_facade()._CHROME_DROP_RE.match(stripped)
            or _pane_facade()._ACTIVITY_SUMMARY_RE.match(stripped)
            or _pane_facade()._TOOL_TRACE_RE.match(stripped)
        )

    def extract_answer(
        self,
        pane_text: str,
        prompt: str = "",
        extra_stops: Optional[List[str]] = None,
    ) -> str:
        if not pane_text:
            return ""
        raw_lines = [ln.rstrip() for ln in pane_text.splitlines()]

        cut_idx = len(raw_lines)
        for idx in range(len(raw_lines) - 1, -1, -1):
            stripped = raw_lines[idx].strip()
            if not stripped:
                continue
            if self._is_bottom_footer_line(stripped):
                cut_idx = idx
                continue
            break
        body_lines = raw_lines[:cut_idx]

        stops: List[str] = []
        for p in [prompt, *(extra_stops or [])]:
            n = (p or "").strip().lower()
            if n and n not in stops:
                stops.append(n)
        collected_rev: List[str] = []
        seen_prose = False

        for idx in range(len(body_lines) - 1, -1, -1):
            ln = body_lines[idx]
            s = ln.strip()
            if not s:
                if collected_rev and collected_rev[-1] != "":
                    collected_rev.append("")
                continue

            if s.startswith("🚀 [") or s.startswith("ℹ️  [arouter]") or set(s) <= {"─", "═", "-"}:
                if seen_prose:
                    break
                continue

            if stops and any(_pane_facade()._line_is_user_prompt(s, p) for p in stops):
                break

            if (
                _pane_facade()._ACTIVITY_SUMMARY_RE.match(s)
                or _pane_facade()._TOOL_BOUNDARY_RE.match(s)
                or _pane_facade()._TOOL_TRACE_RE.match(s)
            ):
                if seen_prose:
                    break
                continue

            if self._drop_chrome_line(s):
                continue

            seen_prose = True
            collected_rev.append(ln)

        cleaned = list(reversed(collected_rev))
        while cleaned and cleaned[0] == "":
            cleaned.pop(0)
        while cleaned and cleaned[-1] == "":
            cleaned.pop()
        return "\n".join(cleaned).strip()

    def extract_error(self, pane_text: str, prompt: str = "") -> str:
        """Extract engine/API/rate-limit error block from an idle pane after the latest user prompt."""
        if not pane_text:
            return ""
        scoped = _pane_facade()._pane_since_prompt(pane_text, prompt) if prompt else pane_text
        lines = [ln.rstrip() for ln in scoped.splitlines()]
        err_lines: List[str] = []
        capturing = False
        for ln in lines:
            s = ln.strip()
            low = s.lower()
            if not s:
                if capturing and err_lines and err_lines[-1] != "":
                    err_lines.append("")
                continue
            if (
                s.startswith(">")
                or s.startswith("❯")
                or s.startswith("→")
                or s.startswith("⏱")
                or low.startswith("cost:")
                or bool(_pane_facade().re.match(r"^[━╌─]+\s+\d+%", s))
                or "(ctrl+c to interrupt)" in low
                or bool(_pane_facade()._CURSOR_BOTTOM_STATUS_RE.match(s))
            ):
                if capturing:
                    break
                continue
            if _pane_facade()._PANE_ERROR_LINE_RE.match(s):
                capturing = True
                err_lines.append(s)
                continue
            if capturing:
                if s.startswith("Please retry if you think"):
                    err_lines.append(s)
                    break
                err_lines.append(s)
        while err_lines and err_lines[-1] == "":
            err_lines.pop()
        if not err_lines:
            return ""
        body = "\n".join(err_lines).strip()
        return f"⚠️ **Engine / API Error**\n\n{body}"

class CursorPaneAdapter(BasePaneAdapter):
    """Cursor Agent TUI adapter (handles v2026.11.19 status bar below follow-up box)."""

    engine_name = "cursor"

    def _is_bottom_footer_line(self, stripped: str) -> bool:
        if super()._is_bottom_footer_line(stripped):
            return True
        if _pane_facade()._CURSOR_BOTTOM_STATUS_RE.match(stripped):
            return True
        if set(stripped) <= {"─", "━", "╌", "═", "-", "┌", "┐", "└", "┘", "│"}:
            return True
        return False

    def _drop_chrome_line(self, stripped: str) -> bool:
        if super()._drop_chrome_line(stripped):
            return True
        return bool(_pane_facade()._CURSOR_BOTTOM_STATUS_RE.match(stripped))

class GoosePaneAdapter(BasePaneAdapter):
    """Goose CLI TUI adapter (handles Cost:/⏱/progress footer & extension banners)."""

    engine_name = "goose"

    @staticmethod
    def _is_goose_footer(ln: str) -> bool:
        low_l = ln.lower()
        return (
            low_l.startswith("cost:")
            or ln.startswith("⏱")
            or bool(_pane_facade().re.match(r"^[━╌─]+\s+\d+%", ln))
        )

    def is_idle(self, pane_text: str) -> bool:
        if not pane_text:
            return False
        if _pane_facade()._approval_overlay_live(pane_text) or _pane_facade()._question_overlay_live(pane_text):
            return False
        lines = [ln.rstrip() for ln in pane_text.splitlines()]
        nonempty = [ln for ln in lines if ln.strip()]
        if not nonempty:
            return False

        # In Goose, once a turn finishes it prints Cost: $... / ⏱ / progress bar followed by > prompt.
        # Old spinner lines (Ctrl+C to interrupt) remain in scrollback above the answer.
        tail_goose = [ln.strip() for ln in nonempty[-6:]]
        last_ln = tail_goose[-1] if tail_goose else ""
        if _pane_facade()._hud_looks_busy(last_ln):
            return False

        has_cost_footer = any(self._is_goose_footer(ln) for ln in tail_goose)
        last_low = last_ln.lower()
        at_goose_prompt = (
            last_ln in (">", "❯")
            or "enter to send" in last_low
            or "type your" in last_low
            or bool(_pane_facade().re.match(r"^[>❯]\s*$", last_ln))
        )
        if at_goose_prompt and has_cost_footer:
            last_cost_idx = max(i for i, ln in enumerate(tail_goose) if self._is_goose_footer(ln))
            after_cost = "\n".join(tail_goose[last_cost_idx + 1 :])
            if not _pane_facade()._hud_looks_busy(after_cost):
                return True
            return False

        # Never treat a submitted Goose prompt (`> Continue the task`) or post-footer
        # non-prompt line (`✓ extensions ready`) as an empty idle prompt.
        if _pane_facade().re.match(r"^[>❯]\s+\S", last_ln) and not at_goose_prompt:
            return False
        if has_cost_footer and not at_goose_prompt:
            return False

        return super().is_idle(pane_text)

    def _drop_chrome_line(self, stripped: str) -> bool:
        if super()._drop_chrome_line(stripped):
            return True
        return bool(_pane_facade()._GOOSE_CHROME_DROP_RE.match(stripped))

class GrokPaneAdapter(BasePaneAdapter):
    """Grok CLI 2.0+ TUI adapter (handles status-line ctx bar, boxed prompt, and 2.0.15 chrome)."""

    engine_name = "grok"

    def is_idle(self, pane_text: str) -> bool:
        if not pane_text:
            return False
        if _pane_facade()._approval_overlay_live(pane_text) or _pane_facade()._question_overlay_live(pane_text):
            return False
        nonempty = [ln.rstrip() for ln in pane_text.splitlines() if ln.strip()]
        if not nonempty:
            return False
        tail = nonempty[-10:]
        if _pane_facade()._hud_looks_busy("\n".join(tail)):
            return False
        for idx, ln in enumerate(tail):
            if _pane_facade().re.match(r"^[│┃|]?\s*❯\s*[│┃|]?$", ln.strip()):
                below = "\n".join(tail[idx + 1 :])
                if not _pane_facade()._line_has_active_status_word(below) and not _pane_facade()._hud_looks_busy(below):
                    return True
        return super().is_idle(pane_text)

    def _is_bottom_footer_line(self, stripped: str) -> bool:
        if super()._is_bottom_footer_line(stripped):
            return True
        low = stripped.lower()
        if "│" in stripped and ("% ctx" in low or "grok" in low or "shift+tab:mode" in low or "❯" in stripped):
            return True
        if (
            "grok 4." in low
            or "grok build" in low
            or "shift+tab:mode" in low
            or "ctrl+x:shortcuts" in low
            or "auto-review" in low
            or "run /doctor" in low
            or "worked for " in low
            or low == "[unified]"
            or "[dashboard]" in low
            or low.startswith("tip:")
            or stripped.startswith(("╭", "╰"))
        ):
            return True
        if set(stripped) <= {"─", "━", "╌", "═", "-", "┌", "┐", "└", "┘", "│", "╭", "╮", "╰", "╯", " "}:
            return True
        return False

    def _drop_chrome_line(self, stripped: str) -> bool:
        if super()._drop_chrome_line(stripped):
            return True
        low = stripped.lower()
        if "│" in stripped and ("% ctx" in low or "shift+tab:mode" in low):
            return True
        if (
            low.startswith(("◆ thought for ", "worked for ", "run /doctor", "clipboard may be unreachable", "tip:"))
            or "[dashboard]" in low
            or low == "[unified]"
            or stripped.startswith(("╭", "╰"))
            or "auto-review" in low
            or "grok build" in low
        ):
            return True
        return False

    def extract_answer(
        self,
        pane_text: str,
        prompt: str = "",
        extra_stops: Optional[List[str]] = None,
    ) -> str:
        # Strip Grok 2.0.15 right-aligned timestamps (e.g. '  3:49 PM') so prompt-stop matching
        # and final answer text stay clean.
        cleaned_lines = [
            _pane_facade().re.sub(r"\s{2,}\d{1,2}:\d{2}\s*(?:AM|PM)\s*$", "", ln)
            for ln in (pane_text or "").splitlines()
        ]
        raw = super().extract_answer("\n".join(cleaned_lines), prompt=prompt, extra_stops=extra_stops)
        out_lines = [
            ln for ln in raw.splitlines()
            if not ln.lstrip().startswith("❯ ")
        ]
        return "\n".join(out_lines).strip()


class GenericPaneAdapter(BasePaneAdapter):
    """Fallback adapter for unknown engines."""

    engine_name = "generic"

_GROK_ADAPTER = GrokPaneAdapter()

_CURSOR_ADAPTER = CursorPaneAdapter()

_GOOSE_ADAPTER = GoosePaneAdapter()

_GENERIC_ADAPTER = GenericPaneAdapter()

def get_pane_adapter(engine: str = "", pane_text: str = "") -> BasePaneAdapter:
    """Dispatch strictly by explicit engine name; only inspect pane_text if engine is empty."""
    eng = str(engine or "").strip().lower()
    if eng in ("grok", "grok-cli"):
        return _pane_facade()._GROK_ADAPTER
    if eng in ("cursor", "cursor-agent"):
        return _pane_facade()._CURSOR_ADAPTER
    if eng == "goose":
        return _pane_facade()._GOOSE_ADAPTER
    if eng:
        return _pane_facade()._GENERIC_ADAPTER
    # Fallback heuristic only when caller did not supply engine
    pt = pane_text or ""
    if (
        "goose is ready" in pt
        or "__( O)>" in pt
        or "G O O S E" in pt
        or "Enter to send · Ctrl+J newline" in pt
        or bool(_pane_facade().re.search(r"^[━╌─]{4,}\s+\d+%\s+\S+/\S+", pt, flags=_pane_facade().re.M))
    ):
        return _pane_facade()._GOOSE_ADAPTER
    if "Cursor Agent" in pt or "Auto-review" in pt or "Add a follow-up" in pt:
        return _pane_facade()._CURSOR_ADAPTER
    return _pane_facade()._GENERIC_ADAPTER

def pane_looks_idle_at_followup(pane_text: str, engine: str = "") -> bool:
    return _pane_facade().get_pane_adapter(engine=engine, pane_text=pane_text).is_idle(pane_text)

def extract_pane_error(pane_text: str, prompt: str = "", engine: str = "") -> str:
    return _pane_facade().get_pane_adapter(engine=engine, pane_text=pane_text).extract_error(pane_text, prompt=prompt)

def extract_pane_answer(
    pane_text: str,
    prompt: str = "",
    extra_stops: Optional[List[str]] = None,
    engine: str = "",
) -> str:
    return _pane_facade().get_pane_adapter(engine=engine, pane_text=pane_text).extract_answer(
        pane_text,
        prompt=prompt,
        extra_stops=extra_stops,
    )
