"""Pure stateless text excerpting, UTF-16 chunking, and Telegram HTML helpers."""

from __future__ import annotations

import re
from typing import List


def excerpt(text: str, limit: int = 3400) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    if limit >= 1000:
        head_len = 450
        tail_len = limit - head_len - 40
        head = raw[:head_len].rstrip()
        tail = raw[-tail_len:].lstrip()
        return f"{head}\n\n… [middle truncated] …\n\n{tail}"
    return "…" + raw[-(limit - 1) :].lstrip()


def utf16_len(text: str) -> int:
    """Telegram message limits are counted in UTF-16 code units, not Python chars."""
    return len((text or "").encode("utf-16-le")) // 2


def split_utf16(text: str, max_chars: int) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    n = 0
    for ch in text:
        cl = 1 if ord(ch) <= 0xFFFF else 2
        if n + cl > max_chars and buf:
            parts.append("".join(buf))
            buf = [ch]
            n = cl
        else:
            buf.append(ch)
            n += cl
    if buf:
        parts.append("".join(buf))
    return parts or [""]


def chunk_text(text: str, max_chars: int = 3600) -> List[str]:
    """Split long text on line boundaries while keeping fenced code blocks balanced across chunks."""
    raw = (text or "").strip()
    if not raw:
        return [""]
    if utf16_len(raw) <= max_chars:
        return [raw]
    chunks: List[str] = []
    current: List[str] = []
    cur_len = 0
    open_fence: str = ""

    def _flush() -> None:
        nonlocal current, cur_len
        if not current:
            return
        if open_fence:
            current.append("```")
        chunks.append("\n".join(current))
        current = [open_fence] if open_fence else []
        cur_len = utf16_len(open_fence) if open_fence else 0

    for line in raw.splitlines():
        stripped = line.lstrip()
        is_fence = stripped.startswith("```")
        line_len = utf16_len(line)
        reserve = 4 if open_fence else 0
        if line_len > max_chars - reserve:
            if current and not (len(current) == 1 and open_fence and current[0] == open_fence):
                _flush()
            for part in split_utf16(line, max_chars - reserve):
                if open_fence:
                    chunks.append(f"{open_fence}\n{part}\n```")
                else:
                    chunks.append(part)
            continue
        if current and cur_len + 1 + line_len + reserve > max_chars:
            _flush()
        if current:
            cur_len += 1 + line_len
        else:
            cur_len = line_len
        current.append(line)
        if is_fence:
            if open_fence:
                open_fence = ""
            else:
                open_fence = stripped
    if current and not (len(current) == 1 and open_fence and current[0] == open_fence):
        if open_fence:
            current.append("```")
        chunks.append("\n".join(current))
    if len(chunks) > 8:
        return chunks[:2] + ["… [middle chunks omitted] …"] + chunks[-2:]
    return chunks or [""]


def html_esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def markdown_to_telegram_html(text: str) -> str:
    """Convert common Markdown (bold/italic/code/links/headings) to Telegram HTML."""
    raw = text or ""
    if not raw:
        return ""
    saved: List[str] = []

    def stash(fragment: str) -> str:
        saved.append(fragment)
        return f"\x00PH{len(saved) - 1}\x00"

    def fence_sub(match: re.Match[str]) -> str:
        body = match.group(1).rstrip("\n")
        return stash(f"<pre><code>{html_esc(body)}</code></pre>")

    s = re.sub(r"```[^\n`]*\n(.*?)```", fence_sub, raw, flags=re.S)

    def code_sub(match: re.Match[str]) -> str:
        return stash(f"<code>{html_esc(match.group(1))}</code>")

    s = re.sub(r"`([^`\n]+)`", code_sub, s)

    def link_sub(match: re.Match[str]) -> str:
        href = match.group(2).replace('"', "%22")
        return stash(f'<a href="{html_esc(href)}">{html_esc(match.group(1))}</a>')

    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", link_sub, s)
    s = re.sub(
        r"^(#{1,6})\s+(.+)$",
        lambda m: stash(f"<b>{html_esc(m.group(2).strip())}</b>"),
        s,
        flags=re.M,
    )
    s = re.sub(r"^(\s*)[*+-]\s+", r"\1• ", s, flags=re.M)

    def bold_sub(match: re.Match[str]) -> str:
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        return stash(f"<b>{html_esc(inner)}</b>")

    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", bold_sub, s)
    s = re.sub(r"~~(.+?)~~", lambda m: stash(f"<s>{html_esc(m.group(1))}</s>"), s)
    s = re.sub(
        r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)",
        lambda m: stash(f"<i>{html_esc(m.group(1))}</i>"),
        s,
    )
    s = re.sub(
        r"(?<![A-Za-z0-9_])_(?!_)(.+?)(?<!_)_(?![A-Za-z0-9_])",
        lambda m: stash(f"<i>{html_esc(m.group(1))}</i>"),
        s,
    )

    def blockquote_sub(match: re.Match[str]) -> str:
        inner_lines = [
            re.sub(r"^>\s?", "", ln) for ln in match.group(0).rstrip("\n").splitlines()
        ]
        raw_inner = "\n".join(inner_lines)
        tag = "blockquote expandable" if len(raw_inner) > 280 else "blockquote"
        return stash(f"<{tag}>{html_esc(raw_inner)}</{tag.split()[0]}>")

    s = re.sub(r"(?:^>\s?.*(?:\n|$))+", blockquote_sub, s, flags=re.M)
    s = html_esc(s)
    for i in range(len(saved) - 1, -1, -1):
        frag = saved[i]
        for j in range(i - 1, -1, -1):
            if f"\x00PH{j}\x00" in frag:
                frag = frag.replace(f"\x00PH{j}\x00", saved[j])
        s = s.replace(f"\x00PH{i}\x00", frag)
    return s
