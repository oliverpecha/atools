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


def parse_askquestion_tool_input(payload: Any) -> Optional[Dict[str, Any]]:
    """Normalize Cursor AskQuestion / CallDynamicTool input to pane-shaped dict."""
    if not isinstance(payload, dict):
        return None
    inner: Any = payload
    if str(payload.get("toolName") or payload.get("tool_name") or "").lower() == "askquestion":
        inner = payload.get("arguments") or payload.get("input") or payload
    if not isinstance(inner, dict):
        return None
    questions = inner.get("questions")
    title = str(inner.get("title") or "").strip()
    options: List[Dict[str, Any]] = []
    prompt_parts: List[str] = []
    if isinstance(questions, list) and questions:
        for q in questions:
            if not isinstance(q, dict):
                continue
            qp = str(q.get("prompt") or q.get("question") or "").strip()
            if qp:
                prompt_parts.append(qp)
            for opt in q.get("options") or []:
                if isinstance(opt, dict):
                    label = str(opt.get("label") or opt.get("id") or "").strip()
                else:
                    label = str(opt or "").strip()
                if label:
                    options.append({"selected": False, "label": label})
    else:
        for opt in inner.get("options") or []:
            if isinstance(opt, dict):
                label = str(opt.get("label") or opt.get("id") or "").strip()
            else:
                label = str(opt or "").strip()
            if label:
                options.append({"selected": False, "label": label})
        qp = str(inner.get("prompt") or inner.get("question") or "").strip()
        if qp:
            prompt_parts.append(qp)
    if not options:
        return None
    return {
        "title": title or "Question",
        "prompt": " ".join(prompt_parts).strip(),
        "options": options,
    }

def askquestion_payload_from_tool_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract AskQuestion args from a tool_use block (native or CallDynamicTool)."""
    if not isinstance(block, dict):
        return None
    name = str(block.get("name") or "").strip()
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name == "AskQuestion":
        return _pane_facade().parse_askquestion_tool_input(inp)
    if name == "CallDynamicTool" and str(inp.get("toolName") or inp.get("tool_name") or "").lower() == "askquestion":
        return _pane_facade().parse_askquestion_tool_input(inp)
    return None

def _plain_pane_line(raw: str) -> str:
    return _pane_facade()._ANSI_RE.sub("", raw or "")

def _box_inner(raw: str) -> str:
    s = _pane_facade()._plain_pane_line(raw).rstrip()
    s = s.strip()
    if s.startswith("│") or s.startswith("|"):
        s = s[1:]
    if s.endswith("│") or s.endswith("|"):
        s = s[:-1]
    return s.strip()

def _parse_one_boxed_question(
    inners: List[str],
    q_idx: int,
    title: str,
    stop_at: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    header = _pane_facade()._BOX_QUESTION_INDEX_RE.match(inners[q_idx] if 0 <= q_idx < len(inners) else "")
    if not header:
        return None
    prompt_lines: List[str] = []
    options: List[Dict[str, Any]] = []
    saw_nav = False
    focused = False
    end = stop_at if stop_at is not None else len(inners)
    for inner in inners[q_idx + 1 : end]:
        if not inner:
            continue
        if _pane_facade()._BOX_QUESTION_INDEX_RE.match(inner):
            break
        if _pane_facade()._BOX_BOTTOM_RE.match(inner) or _pane_facade()._BOX_NAV_HINT_RE.search(inner):
            saw_nav = bool(_pane_facade()._BOX_NAV_HINT_RE.search(inner)) or saw_nav
            break
        row_focus = bool(_pane_facade().re.match(r"^[›>]", inner) or _pane_facade().re.search(r"[›>]\s*\[", inner))
        if row_focus:
            focused = True
        opt = _pane_facade()._BOX_OPTION_RE.match(inner) or _pane_facade()._QUESTION_OPTION_RE.match(inner)
        if opt:
            options.append(
                {
                    "selected": opt.group(1).strip().lower() == "x",
                    "label": opt.group(2).strip(),
                    "focused": row_focus,
                }
            )
            continue
        if options:
            options[-1]["label"] = (options[-1]["label"] + " " + inner).strip()
            continue
        prompt_lines.append(inner)
    if not options:
        return None
    if not saw_nav and stop_at is None:
        return None
    return {
        "title": title or "Question",
        "prompt": " ".join(prompt_lines).strip(),
        "options": options,
        "live_form": True,
        "question_index": int(header.group(1)),
        "question_count": int(header.group(2)),
        "focused": focused,
    }

def _parse_boxed_cursor_question(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the live TUI dialog (box + 'Question N of M' + [ ] rows)."""
    raw_lines = (pane_text or "").splitlines()
    # capture-pane history can still hold an earlier dialog; the live form is on-screen.
    if len(raw_lines) > 40:
        raw_lines = raw_lines[-40:]
    inners = [_pane_facade()._box_inner(ln) for ln in raw_lines]
    q_indices = [i for i, inner in enumerate(inners) if _pane_facade()._BOX_QUESTION_INDEX_RE.match(inner)]
    if not q_indices:
        return None
    title = ""
    for inner in reversed(inners[: q_indices[0]]):
        if not inner or _pane_facade()._BOX_TOP_RE.match(inner):
            continue
        title = inner
        break
    parsed_list: List[Dict[str, Any]] = []
    for i, q_idx in enumerate(q_indices):
        stop_at = q_indices[i + 1] if i + 1 < len(q_indices) else None
        one = _pane_facade()._parse_one_boxed_question(inners, q_idx, title, stop_at=stop_at)
        if one:
            parsed_list.append(one)
    if not parsed_list:
        return None
    for one in parsed_list:
        if one.get("focused"):
            one.pop("focused", None)
            return one
    chosen = parsed_list[-1]
    chosen.pop("focused", None)
    return chosen

def _parse_askquestion_dump(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the post-answer 'AskQuestion title (n)' scrollback dump."""
    lines = [_pane_facade()._plain_pane_line(ln) for ln in (pane_text or "").splitlines()]
    start = -1
    title = ""
    for idx, ln in enumerate(lines):
        m = _pane_facade()._ASKQUESTION_HEADER_RE.match(ln.rstrip())
        if m:
            start = idx
            title = (m.group(1) or "").strip()
    if start < 0:
        return None
    prompt_lines: List[str] = []
    options: List[Dict[str, Any]] = []
    for ln in lines[start + 1 :]:
        s = ln.rstrip()
        if not s.strip():
            if options:
                break
            continue
        opt = _pane_facade()._QUESTION_OPTION_RE.match(s) or _pane_facade()._BOX_OPTION_RE.match(s.strip())
        if opt:
            options.append(
                {
                    "selected": opt.group(1).strip().lower() == "x",
                    "label": opt.group(2).strip(),
                }
            )
            continue
        if options:
            if s.startswith(" ") and options:
                options[-1]["label"] = (options[-1]["label"] + " " + s.strip()).strip()
            else:
                break
            continue
        low = s.strip().lower()
        if "add a follow-up" in low or "ctrl+c to stop" in low:
            break
        if _pane_facade()._CURSOR_BOTTOM_STATUS_RE.match(s.strip()):
            break
        prompt_lines.append(s.strip())
    if not options:
        return None
    return {
        "title": title,
        "prompt": " ".join(prompt_lines).strip(),
        "options": options,
        "live_form": False,
    }

def parse_grok_question(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the last agent AskQuestion overlay from a tmux pane snapshot."""
    boxed = _pane_facade()._parse_boxed_cursor_question(pane_text)
    if boxed:
        return boxed
    return _pane_facade()._parse_askquestion_dump(pane_text)

parse_cursor_question = parse_grok_question

def _question_overlay_live(pane_text: str) -> bool:
    """True when an unanswered agent AskQuestion form is still blocking the turn."""
    parsed = _pane_facade().parse_grok_question(pane_text)
    if not parsed:
        return False
    if parsed.get("live_form"):
        return True
    if any(bool(opt.get("selected")) for opt in parsed["options"]):
        return False
    return True

def _question_prompt_text(parsed: Dict[str, Any]) -> str:
    prompt = str((parsed or {}).get("prompt") or "").strip()
    return _pane_facade().re.sub(r"^\d+\.\s+", "", prompt).strip()

def _question_choice_options(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for opt in (parsed or {}).get("options") or []:
        if not isinstance(opt, dict):
            continue
        if _pane_facade()._is_other_question_option(str(opt.get("label") or "")):
            continue
        out.append(opt)
    return out

def _question_stable_key(parsed: Dict[str, Any]) -> str:
    title = str((parsed or {}).get("title") or "").strip()
    prompt = _pane_facade()._question_prompt_text(parsed)
    labels = [str(o.get("label") or "").strip() for o in _pane_facade()._question_choice_options(parsed)]
    idx = str((parsed or {}).get("question_index") or "")
    return "\n".join([title, idx, prompt, *labels])

def format_question_telegram(parsed: Dict[str, Any]) -> Dict[str, str]:
    """Header + body for a ❓ card. No status footer; Other is reply-text, not a button."""
    title = str((parsed or {}).get("title") or "Question").strip() or "Question"
    prompt = _pane_facade()._question_prompt_text(parsed)
    count = int((parsed or {}).get("question_count") or 1)
    index = int((parsed or {}).get("question_index") or 1)
    header = f"❓ {title}" if count <= 1 else f"❓ {title} ({index}/{count})"
    lines: List[str] = []
    if prompt:
        lines.append(prompt)
    for idx, opt in enumerate(_pane_facade()._question_choice_options(parsed), start=1):
        lines.append(f"{idx}. {str(opt.get('label') or '').strip()}")
    return {
        "header": header,
        "body": "\n".join(lines).strip(),
    }

def resolve_question_inject_target(parsed: Dict[str, Any], payload: str) -> Dict[str, Any]:
    """Map a Telegram tap or reply onto a Down-count and optional Other text."""
    raw = " ".join(ln.strip() for ln in (payload or "").splitlines() if ln.strip())
    options = [o for o in (parsed or {}).get("options") or [] if isinstance(o, dict)]
    labels = [str(o.get("label") or "").strip() for o in options]
    other_idx = next((i for i, lab in enumerate(labels) if _pane_facade()._is_other_question_option(lab)), None)
    choices = [(i, lab) for i, lab in enumerate(labels) if not _pane_facade()._is_other_question_option(lab)]
    want = raw.casefold()
    for i, lab in choices:
        if lab.casefold() == want:
            return {"idx": i, "free": ""}
    if raw.isdigit():
        n = int(raw)
        if 1 <= n <= len(choices):
            return {"idx": choices[n - 1][0], "free": ""}
    if other_idx is None:
        return {"idx": 0, "free": raw}
    return {"idx": other_idx, "free": raw}

def _question_snippet(pane_text: str) -> str:
    parsed = _pane_facade().parse_grok_question(pane_text)
    if not parsed:
        return ""
    formatted = _pane_facade().format_question_telegram(parsed)
    body = formatted["body"]
    return f"{formatted['header']}\n{body}".strip() if body else formatted["header"]

def _is_other_question_option(label: str) -> bool:
    return bool(_pane_facade().re.match(r"^other\b", (label or "").strip(), _pane_facade().re.I))

def build_question_keyboard(session_name: str, options: Optional[List[Dict[str, Any]]] = None) -> List[List[Dict[str, str]]]:
    rows: List[List[Dict[str, str]]] = []
    choices = [
        opt
        for opt in (options or [])
        if isinstance(opt, dict) and not _pane_facade()._is_other_question_option(str(opt.get("label") or ""))
    ]
    for idx, opt in enumerate(choices):
        if idx >= 8:
            break
        label = str(opt.get("label") or f"Option {idx + 1}").strip()
        if len(label) > 48:
            label = label[:45] + "..."
        rows.append(
            [
                {
                    "text": f"{idx + 1}. {label}",
                    "callback_data": f"qst:{idx}:{session_name}"[:64],
                }
            ]
        )
    return rows
