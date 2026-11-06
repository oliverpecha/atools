import os
import sys
import re
import shutil
import textwrap
import unicodedata
from collections import deque

USE_COLOR = os.environ.get("NO_COLOR") is None and "--no-color" not in sys.argv

class C:
    RESET   = "\033[0m"  if USE_COLOR else ""
    BOLD    = "\033[1m"  if USE_COLOR else ""
    DIM     = "\033[2m"  if USE_COLOR else ""
    ITALIC  = "\033[3m"  if USE_COLOR else ""
    RED     = "\033[31m" if USE_COLOR else ""
    BOLD_RED = "\033[1;31m" if USE_COLOR else ""
    GREEN   = "\033[32m" if USE_COLOR else ""
    BOLD_GREEN = "\033[1;32m" if USE_COLOR else ""
    YELLOW  = "\033[33m" if USE_COLOR else ""
    BOLD_YELLOW = "\033[1;33m" if USE_COLOR else ""
    BLUE    = "\033[34m" if USE_COLOR else ""
    BOLD_BLUE = "\033[1;34m" if USE_COLOR else ""
    MAGENTA = "\033[35m" if USE_COLOR else ""
    CYAN    = "\033[36m" if USE_COLOR else ""
    BOLD_CYAN = "\033[1;36m" if USE_COLOR else ""
    GRAY    = "\033[90m" if USE_COLOR else ""
    BOLD_GRAY = "\033[1;90m" if USE_COLOR else ""

def get_wrap_width(margin: int = 4) -> int:
    cols = None
    for fd in (sys.stdout, sys.stderr, sys.stdin):
        try:
            if hasattr(fd, "fileno"):
                cols = os.get_terminal_size(fd.fileno()).columns
                if cols and cols > 20:
                    break
        except Exception:
            pass
    if not cols:
        try:
            cols = int(os.environ.get("COLUMNS", 80))
        except Exception:
            cols = 80
    return max(40, cols - margin)

def wrap_indent(text: str, prefix: str = "    │ ", first_prefix: str = None) -> str:
    if first_prefix is None:
        first_prefix = prefix
    width = get_wrap_width(margin=2)
    lines = text.splitlines()
    out = []
    for line in lines:
        if not line.strip():
            out.append(prefix.rstrip())
            continue
        wrapper = textwrap.TextWrapper(
            width=width,
            initial_indent=first_prefix if not out else prefix,
            subsequent_indent=prefix,
            break_long_words=True,
            break_on_hyphens=False
        )
        out.append(wrapper.fill(line.strip()))
    return "\n".join(out)


# Only terminals that truly cannot CUP/ED. Do not treat xterm/linux/vt100 as
# "simple" — that linearized a live Agent TUI into repeating lines on SSH.
_SIMPLE_TERMS = frozenset({"", "dumb", "unknown"})
_ANSI_ALL_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9:;<=>?]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)
_ANSI_PREFIX_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9:;<=>?]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)


def _char_display_width(ch: str) -> int:
    o = ord(ch)
    if o in (0x200B, 0x200C, 0x200D, 0xFEFF) or 0xFE00 <= o <= 0xFE0F:
        return 0
    if unicodedata.combining(ch):
        return 0
    ea = unicodedata.east_asian_width(ch)
    if ea in ("F", "W"):
        return 2
    if o >= 0x1F300:
        return 2
    return 1


def visible_width(text: str) -> int:
    plain = _ANSI_ALL_RE.sub("", text or "")
    return sum(_char_display_width(ch) for ch in plain)


def clip_visible(text: str, max_width: int, reset: bool = True) -> str:
    """Keep ANSI codes; truncate to max_width display columns."""
    if max_width <= 0:
        return ""
    if visible_width(text) <= max_width:
        return text
    out = []
    width = 0
    i = 0
    s = text or ""
    while i < len(s):
        m = _ANSI_PREFIX_RE.match(s, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        ch = s[i]
        cw = _char_display_width(ch)
        if width + cw > max_width:
            break
        out.append(ch)
        width += cw
        i += 1
    clipped = "".join(out)
    if reset and C.RESET and C.RESET not in clipped[-8:]:
        clipped += C.RESET
    return clipped


def pad_visible(text: str, width: int) -> str:
    """Right-pad (or clip) to `width` display columns, keeping ANSI codes."""
    text = text or ""
    w = visible_width(text)
    if w > width:
        return clip_visible(text, width, reset=False)
    if w < width:
        return text + (" " * (width - w))
    return text


def physical_rows(lines, cols: int) -> int:
    """Terminal rows occupied by lines, including wrap. Empty line still uses 1 row."""
    width = max(1, int(cols) - 1)
    total = 0
    for line in lines:
        w = visible_width(line)
        if w <= 0:
            total += 1
        else:
            total += max(1, (w + width - 1) // width)
    return total
_CHROME_WORKING_RE = re.compile(r"\b(?:Working|Thinking|Running)\s+\d", re.I)
_CHROME_TIP_RE = re.compile(r"^\s*Tip:\s+")
_CHROME_FILL_RE = re.compile(r"^[\s\u2800-\u28FF\u2580-\u259F━─│┌┐└┘╮╯╰╭▀▄]+$")
_CHROME_HUD_RE = re.compile(r"Auto-review|ctrl\+c to stop|^\s*~/", re.I)


def is_simple_tty() -> bool:
    """True for iSH and other clients that cannot replay Cursor Agent's TUI."""
    flag = (os.environ.get("ATOOLS_SIMPLE_TTY") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    if os.environ.get("ISH"):
        return True
    term = os.environ.get("TERM") or ""
    if term in _SIMPLE_TERMS and not os.environ.get("COLORTERM") and not os.environ.get("TERM_PROGRAM"):
        return True
    try:
        cols = shutil.get_terminal_size((80, 24)).columns
    except Exception:
        cols = 80
    return bool(cols and cols < 50)


def split_incomplete_ansi(buf: str) -> tuple:
    """Hold a trailing incomplete CSI/OSC so chunked reads do not leak ESC garbage."""
    esc = buf.rfind("\x1b")
    if esc < 0:
        return buf, ""
    tail = buf[esc:]
    if tail == "\x1b":
        return buf[:esc], tail
    if tail.startswith("\x1b]"):
        if "\x07" in tail or "\x1b\\" in tail:
            return buf, ""
        return buf[:esc], tail
    if tail.startswith("\x1b["):
        if re.match(r"^\x1b\[[0-9:;<=>?]*[@-~]", tail):
            return buf, ""
        return buf[:esc], tail
    if len(tail) >= 2:
        return buf, ""
    return buf[:esc], tail


def _is_chrome_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if _CHROME_WORKING_RE.search(s) or _CHROME_TIP_RE.match(s) or _CHROME_HUD_RE.search(s):
        return True
    if _CHROME_FILL_RE.match(s):
        return True
    return False


class SimpleStreamFilter:
    """Turn Cursor Agent TUI frames into a linear log for limited terminals."""

    def __init__(self, recent: int = 80):
        self.raw_hold = ""
        self.line_hold = ""
        self.last_out = None
        self.blank_run = 0
        self.recent = deque(maxlen=max(8, int(recent)))

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self.raw_hold += chunk
        ready, self.raw_hold = split_incomplete_ansi(self.raw_hold)
        ready = _ANSI_ALL_RE.sub("", ready)
        ready = ready.replace("\r\n", "\n").replace("\r", "\n")
        self.line_hold += ready
        if "\n" not in self.line_hold:
            return ""
        *complete, self.line_hold = self.line_hold.split("\n")
        return self._emit_lines(complete)

    def flush_partial(self) -> str:
        s = self.line_hold
        if not s or _is_chrome_line(s):
            return ""
        if len(s.strip()) < 3:
            return ""
        self.line_hold = ""
        return self._emit_lines([s], add_nl=False)

    def _emit_lines(self, lines, add_nl: bool = True) -> str:
        out = []
        for line in lines:
            if _is_chrome_line(line):
                continue
            stripped = line.rstrip()
            if not stripped.strip():
                if self.blank_run >= 1:
                    continue
                self.blank_run += 1
                piece = "\n" if add_nl else ""
                if piece:
                    out.append(piece)
                self.last_out = ""
                continue
            self.blank_run = 0
            if stripped == self.last_out or stripped in self.recent:
                continue
            self.last_out = stripped
            self.recent.append(stripped)
            out.append(stripped + ("\n" if add_nl else ""))
        return "".join(out)
