import re
from typing import Any, Dict, List, Optional

from sessions.reader.text import _looks_like_tool_payload, clean_text


def _normalize_turn_role(role: Any) -> str:
    raw = str(role or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in ("user", "human"):
        return "user"
    if low in ("assistant", "model", "agent"):
        return "assistant"
    return raw

def _extract_assistant_prose(entry: Dict[str, Any]) -> str:
    """Extract non-thought text blocks from an assistant JSONL entry."""
    msg = entry.get("message", entry.get("content", ""))
    blocks = msg.get("content", msg) if isinstance(msg, dict) else msg
    if isinstance(blocks, str):
        txt = clean_text(blocks)
        return "" if _looks_like_tool_payload(txt) else txt
    if not isinstance(blocks, list):
        txt = clean_text(blocks)
        return "" if _looks_like_tool_payload(txt) else txt
    parts: List[str] = []
    for b in blocks:
        if isinstance(b, dict):
            if b.get("type") in ("tool_use", "tool_call") or "name" in b:
                continue
            if str(b.get("type") or "") in ("thinking", "reasoning", "thought"):
                continue
            txt = clean_text(b.get("text", b.get("content", "")))
            if not txt:
                continue
            parts.append(txt)
        elif isinstance(b, str):
            cleaned = clean_text(b)
            if cleaned:
                parts.append(cleaned)
    if parts:
        return "\n\n".join(parts).strip()
    return ""

def _extract_assistant_thoughts(entry: Dict[str, Any]) -> List[str]:
    """Extract native model thinking/reasoning blocks from an assistant JSONL entry."""
    msg = entry.get("message", entry.get("content", ""))
    blocks = msg.get("content", msg) if isinstance(msg, dict) else msg
    if not isinstance(blocks, list):
        return []
    thoughts: List[str] = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if str(b.get("type") or "") in ("thinking", "reasoning", "thought"):
            raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
            if raw_th:
                thoughts.append(raw_th)
    return thoughts

def _collect_tool_names(entry: Dict[str, Any]) -> List[str]:
    """Extract tool names from a transcript entry (blocks + tool-like roles)."""
    names: List[str] = []
    role = str(entry.get("role") or "")
    if "tool" in role.lower():
        name = entry.get("name")
        if isinstance(name, str) and name:
            names.append(name)

    payload = entry.get("message", entry.get("content", None))
    blocks: List[Any] = []
    if isinstance(payload, list):
        blocks = payload
    elif isinstance(payload, dict):
        content = payload.get("content")
        if isinstance(content, list):
            blocks = content
        elif payload.get("type") in ("tool_use", "tool_call") or "name" in payload:
            blocks = [payload]

    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "")
        name = block.get("name")
        if not isinstance(name, str) or not name:
            continue
        # tool_use/tool_call blocks, or any dict block carrying a name
        if btype in ("tool_use", "tool_call") or "name" in block:
            names.append(name)
    return names

_PERMISSION_REJECT_RE = re.compile(
    r"user rejected|rejected by user|permission denied|permission rejected|"
    r"denied by user|rejected this (?:command|tool)|not allowed|"
    r"approval denied|request denied",
    re.I,
)

_PERMISSION_WAIT_RE = re.compile(
    r"waiting for approval|needs (?:your )?approval|approval required|"
    r"blocked until you approve|requesting approval",
    re.I,
)

def _content_dicts(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    payload = entry.get("message", entry.get("content", entry))
    if isinstance(payload, dict):
        inner = payload.get("content", payload)
        if isinstance(inner, list):
            found.extend(b for b in inner if isinstance(b, dict))
        elif isinstance(inner, dict):
            found.append(inner)
        else:
            found.append(payload)
    elif isinstance(payload, list):
        found.extend(b for b in payload if isinstance(b, dict))
    etype = str(entry.get("type") or "")
    if etype in ("tool_use", "tool_call", "tool_result", "error") or entry.get("is_error"):
        found.append(entry)
    return found

def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return str(block or "")
    bits: List[str] = []
    for key in ("content", "text", "message", "error", "result"):
        val = block.get(key)
        if isinstance(val, str) and val.strip():
            bits.append(val)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    bits.append(item)
                elif isinstance(item, dict):
                    piece = item.get("text", item.get("content", ""))
                    if isinstance(piece, str) and piece.strip():
                        bits.append(piece)
    return "\n".join(bits)

def _tool_call_id(block: Dict[str, Any]) -> str:
    for key in ("tool_use_id", "id", "call_id", "toolCallId", "tool_call_id"):
        val = block.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""

def _permission_kind(block: Dict[str, Any], entry: Dict[str, Any]) -> Optional[str]:
    """Classify a compact tool status, never a file dump that quotes these phrases."""
    text = " ".join(
        part
        for part in (
            _block_text(block),
            _block_text(entry),
            str(block.get("type") or ""),
            str(entry.get("type") or ""),
        )
        if part
    )
    is_error = bool(
        block.get("is_error")
        or entry.get("is_error")
        or str(block.get("type") or "").lower() == "error"
    )
    # Read/Grep of atools source includes "waiting for approval" in the body.
    hay = text if len(text) <= 500 else (text[:400] if is_error else "")
    if not hay:
        return None
    if _PERMISSION_REJECT_RE.search(hay):
        return "rejected"
    if is_error and ("reject" in hay.lower() or "denied" in hay.lower()):
        return "rejected"
    if _PERMISSION_WAIT_RE.search(hay):
        return "waiting"
    return None

def _is_tool_use_block(block: Dict[str, Any]) -> bool:
    btype = str(block.get("type") or "")
    if btype in ("tool_use", "tool_call"):
        return True
    return "input" in block and isinstance(block.get("name"), str)

def _is_tool_result_block(block: Dict[str, Any], entry: Dict[str, Any]) -> bool:
    btype = str(block.get("type") or entry.get("type") or "")
    if btype in ("tool_result", "error"):
        return True
    if block.get("is_error") or entry.get("is_error"):
        return True
    if _tool_call_id(block) and not _is_tool_use_block(block):
        role = str(entry.get("role") or "").lower()
        if "tool" in role or btype:
            return True
    role = str(entry.get("role") or "").lower()
    return "tool" in role and not _is_tool_use_block(block)
