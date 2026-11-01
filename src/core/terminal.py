import os
import sys
import re
import shutil
import textwrap

USE_COLOR = os.environ.get("NO_COLOR") is None and "--no-color" not in sys.argv

class C:
    RESET   = "\033[0m"  if USE_COLOR else ""
    BOLD    = "\033[1m"  if USE_COLOR else ""
    DIM     = "\033[2m"  if USE_COLOR else ""
    ITALIC  = "\033[3m"  if USE_COLOR else ""
    RED     = "\033[31m" if USE_COLOR else ""
    GREEN   = "\033[32m" if USE_COLOR else ""
    YELLOW  = "\033[33m" if USE_COLOR else ""
    BLUE    = "\033[34m" if USE_COLOR else ""
    MAGENTA = "\033[35m" if USE_COLOR else ""
    CYAN    = "\033[36m" if USE_COLOR else ""
    GRAY    = "\033[90m" if USE_COLOR else ""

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


# iSH / tiny SSH clients ignore CUP/EL and leak 256-color backgrounds as black bars.
_SIMPLE_TERMS = frozenset({"", "dumb", "cons25", "linux", "unknown", "vt100", "vt102", "vt220", "xterm"})
_ANSI_ALL_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9:;<=>?]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)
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

    def __init__(self):
        self.raw_hold = ""
        self.line_hold = ""
        self.last_out = None
        self.blank_run = 0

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
            if stripped == self.last_out:
                continue
            self.last_out = stripped
            out.append(stripped + ("\n" if add_nl else ""))
        return "".join(out)
