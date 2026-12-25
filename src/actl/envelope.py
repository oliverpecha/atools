"""Envelope normalization and parsing (S2-R3, S2-R4.5, S2-R4.6)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MAX_OUTPUT_BYTES = 1_048_576

_SENTINEL_QUOTED = re.compile(
    r'^<<<END_RESPONSE bundle="([0-9a-fA-F]{8})">>>[ \t]*$'
)
_SENTINEL_ANY = re.compile(r"^<<<END_RESPONSE\b")
_OPEN_FILE = re.compile(
    r'^(<{3,9})FILE\s+(.+?)(>{3,9})[ \t]*$'
)
_OPEN_PATCH = re.compile(
    r'^(<{3,9})PATCH\s+(.+?)(>{3,9})[ \t]*$'
)
_ATTR = re.compile(r'([A-Za-z_]+)="([^"]*)"')
_FENCE_LINE = re.compile(r"^```")

PURPOSE_ALLOWED: dict[str, frozenset[str] | str] = {
    "architect-intake": frozenset(
        {"spec-draft.md", "solution_key.patch", "sprint-proposal.toml", "sprint.toml"}
    ),
    "architect-review": frozenset(
        {"oracle-decision.json", "spec-draft.md", "solution_key.patch", "scope.txt"}
    ),
    "challenger": "oracle-draft/",
}

ARCHITECT_PATCH_FILE_BANNED = frozenset({"proofs", "mutants", "oracle-draft"})


@dataclass
class Hunk:
    search: str
    replace: str


@dataclass
class FileBlock:
    kind: str = "file"
    path: str = ""
    body: str = ""
    mode_exec: bool = False
    fence: int = 3


@dataclass
class PatchBlock:
    kind: str = "patch"
    out: str = ""
    file: str = ""
    body: str = ""
    new: bool = False
    fence: int = 3
    hunks: list[Hunk] = field(default_factory=list)


@dataclass
class EnvelopeError:
    code: str
    path: str = ""
    message: str = ""
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "path": self.path,
            "message": self.message,
            "detail": self.detail,
        }


@dataclass
class ParseResult:
    blocks: list[FileBlock | PatchBlock] = field(default_factory=list)
    errors: list[EnvelopeError] = field(default_factory=list)
    bundle_prefix: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def _is_marker_or_hunk_delim(line: str) -> bool:
    s = line.rstrip(" \t")
    if s.startswith("<<<") and s.endswith(">>>"):
        return True
    # Scaled hunk delimiters: <{7,13} SEARCH / ={7,13} / >{7,13} REPLACE
    if re.fullmatch(r"<{7,13} SEARCH", s):
        return True
    if re.fullmatch(r"={7,13}", s):
        return True
    if re.fullmatch(r">{7,13} REPLACE", s):
        return True
    return False


def _unwrap_quad_fence(text: str) -> str:
    lines = text.strip().split("\n")
    if len(lines) < 3:
        return text
    m = re.fullmatch(r"(`{4,})(.*)", lines[0].rstrip(" \t"))
    if m is None or "`" in m.group(2) or lines[-1].rstrip(" \t") != m.group(1):
        return text
    inner = lines[1:-1]
    if not any(ln.lstrip().startswith("<<<") and ln.rstrip().endswith(">>>") for ln in inner):
        return text
    return "\n".join(inner)


def normalize_response(raw: bytes) -> str:
    """S2-R4.5 / D-50 normalization."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text = raw.decode("utf-8", errors="surrogateescape")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _unwrap_quad_fence(text)

    lines = text.split("\n")
    # Detect first/last top-level <<< markers (before stripping fences)
    first_marker = None
    last_marker = None
    for i, ln in enumerate(lines):
        stripped = ln.rstrip(" \t")
        if stripped.startswith("<<<"):
            if first_marker is None:
                first_marker = i
            last_marker = i

    if first_marker is not None and last_marker is not None:
        # Strip one outer markdown fence outside top-level markers
        pre = first_marker - 1
        while pre >= 0 and lines[pre].strip() == "":
            pre -= 1
        post = last_marker + 1
        while post < len(lines) and lines[post].strip() == "":
            post += 1
        if (
            pre >= 0
            and post < len(lines)
            and _FENCE_LINE.match(lines[pre].rstrip(" \t"))
            and lines[post].rstrip(" \t") == "```"
        ):
            # Remove fence lines only
            new_lines = lines[:pre] + lines[pre + 1 : post] + lines[post + 1 :]
            # Adjust: we removed one line before post, so post index shifts
            lines = new_lines

    # Strip trailing space/tab ONLY on marker and hunk delimiter lines
    out_lines: list[str] = []
    for ln in lines:
        if _is_marker_or_hunk_delim(ln):
            out_lines.append(ln.rstrip(" \t"))
        else:
            out_lines.append(ln)
    return "\n".join(out_lines)


def validate_path_syntax(path: str) -> str | None:
    """Return error message if path fails S2-R3.4 syntax, else None."""
    if not isinstance(path, str) or path == "":
        return "empty path"
    if "\x00" in path:
        return "NUL byte in path"
    if "\\" in path:
        return "backslash in path"
    if path.startswith("/"):
        return "absolute path"
    if len(path) > 255:
        return "path longer than 255"
    segs = path.split("/")
    if any(s == "" for s in segs):
        return "empty path segment"
    if any(s in (".", "..") for s in segs):
        return "dot segment"
    if any(len(s) > 100 for s in segs):
        return "segment longer than 100"
    return None


def validate_output_path(path: str, purpose: str) -> str | None:
    err = validate_path_syntax(path)
    if err:
        return err
    allowed = PURPOSE_ALLOWED.get(purpose)
    if allowed is None:
        return f"unknown purpose {purpose!r}"
    if isinstance(allowed, str):
        if not path.startswith(allowed):
            return f"path outside allowed prefix {allowed!r}"
    else:
        if path not in allowed:
            return f"path not in allowed outputs for {purpose}"
    return None


def validate_patch_file_path(file_path: str, purpose: str) -> str | None:
    err = validate_path_syntax(file_path)
    if err:
        return err
    for seg in file_path.split("/"):
        if seg.lower() == ".git":
            return ".git segment forbidden"
    if purpose in ("architect-intake", "architect-review"):
        for seg in file_path.split("/"):
            if seg.lower() in ARCHITECT_PATCH_FILE_BANNED:
                return f"banned segment {seg!r} for {purpose}"
    return None


def _parse_attrs(attr_text: str) -> dict[str, str] | None:
    attrs: dict[str, str] = {}
    pos = 0
    text = attr_text.strip()
    while pos < len(text):
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        if pos >= len(text):
            break
        m = _ATTR.match(text, pos)
        if not m:
            return None
        attrs[m.group(1)] = m.group(2)
        pos = m.end()
    return attrs


def _hunk_delims(n: int) -> tuple[str, str, str]:
    k = n + 4
    return "<" * k + " SEARCH", "=" * k, ">" * k + " REPLACE"


def _parse_hunks(body: str, fence: int) -> tuple[list[Hunk] | None, str | None]:
    """Parse hunk(N) sequence. Returns (hunks, error_message)."""
    search_d, mid_d, repl_d = _hunk_delims(fence)
    lines = body.split("\n")
    # Keep trailing empty from final newline as empty last element; drop if body ends with \n
    if body.endswith("\n"):
        lines = lines[:-1]
    hunks: list[Hunk] = []
    i = 0
    if not lines or (len(lines) == 1 and lines[0] == "" and body == ""):
        return [], None
    while i < len(lines):
        if lines[i] != search_d:
            # Not hunk-formatted — treat as raw body (caller decides)
            return None, None
        i += 1
        search_lines: list[str] = []
        while i < len(lines) and lines[i] != mid_d:
            search_lines.append(lines[i])
            i += 1
        if i >= len(lines):
            return None, "unclosed SEARCH hunk"
        i += 1  # skip mid
        replace_lines: list[str] = []
        while i < len(lines) and lines[i] != repl_d:
            replace_lines.append(lines[i])
            i += 1
        if i >= len(lines):
            return None, "unclosed REPLACE hunk"
        i += 1  # skip repl
        search = "\n".join(search_lines)
        replace = "\n".join(replace_lines)
        if search_lines or True:
            # Preserve trailing newline convention: join without adding final NL
            # but if original had content, matchers use exact text.
            # Re-join: if there were lines, search is lines joined by \n (no trailing NL
            # unless empty line at end was present).
            pass
        # Exact text between delimiters: lines joined by \n; empty SEARCH => ""
        if search_lines:
            search = "\n".join(search_lines) + ("\n" if False else "")
            # Spec: text between NL after SEARCH and NL before ======= 
            # split("\n") already dropped delimiter lines; multi-line content uses \n joins.
            # For single line "foo", search is "foo" without trailing \n.
            # File content matching typically needs trailing \n if search is a full line.
            # Golden fixtures use lines without requiring trailing \n on last line of search.
            search = "\n".join(search_lines)
            if len(search_lines) > 0:
                # Include newline between lines only; last line has no trailing NL
                # But when matching in file, "def get_user...\n" — fixtures use no trailing NL
                # on the SEARCH body last line, matching works as substring.
                pass
        else:
            search = ""
        if replace_lines:
            replace = "\n".join(replace_lines)
        else:
            replace = ""
        hunks.append(Hunk(search=search, replace=replace))
    return hunks, None


def _primary(errors: list[EnvelopeError]) -> list[EnvelopeError]:
    if not errors:
        return []
    order = [
        "E_TRUNCATED",
        "E_SYNTAX_MARKER",
        "E_BUNDLE_MISMATCH",
        "E_PATH",
        "E_DUPLICATE",
        "E_SIZE",
    ]
    rank = {c: i for i, c in enumerate(order)}
    best = min(errors, key=lambda e: rank.get(e.code, 100))
    # Framing: prefer first framing error in list order among same rank group
    framing = [e for e in errors if e.code in ("E_TRUNCATED", "E_SYNTAX_MARKER")]
    if framing and best.code in ("E_TRUNCATED", "E_SYNTAX_MARKER"):
        return [framing[0]]
    for code in order:
        for e in errors:
            if e.code == code:
                return [e]
    return [errors[0]]


def parse_response(
    text: str,
    *,
    purpose: str,
    expected_bundle_prefix: str,
) -> ParseResult:
    """Parse normalized envelope text; return blocks + single primary error."""
    framing: list[EnvelopeError] = []
    bundle_errs: list[EnvelopeError] = []
    path_errs: list[EnvelopeError] = []
    dup_errs: list[EnvelopeError] = []
    size_errs: list[EnvelopeError] = []
    blocks: list[FileBlock | PatchBlock] = []
    seen_paths: dict[str, str] = {}  # lower -> original
    bundle_prefix: str | None = None

    lines = text.split("\n")
    # Drop final empty element if text ends with newline — keep line-oriented scan
    if text.endswith("\n") and lines and lines[-1] == "":
        lines = lines[:-1]

    i = 0
    sentinel_idx: int | None = None

    while i < len(lines):
        line = lines[i]
        # Sentinel?
        sq = _SENTINEL_QUOTED.match(line)
        if sq:
            if sentinel_idx is not None:
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", "", "multiple sentinels")
                )
            sentinel_idx = i
            bundle_prefix = sq.group(1).lower()
            i += 1
            # Trailing non-blank after sentinel
            while i < len(lines):
                if lines[i].strip() != "":
                    framing.append(
                        EnvelopeError(
                            "E_SYNTAX_MARKER",
                            "",
                            "trailing non-blank text after sentinel",
                        )
                    )
                    break
                i += 1
            break

        if _SENTINEL_ANY.match(line):
            framing.append(
                EnvelopeError(
                    "E_SYNTAX_MARKER",
                    "",
                    "malformed or unquoted END_RESPONSE sentinel",
                )
            )
            i += 1
            continue

        m_file = _OPEN_FILE.match(line)
        m_patch = _OPEN_PATCH.match(line)
        if m_file:
            left, attrs_s, right = m_file.group(1), m_file.group(2), m_file.group(3)
            if len(left) != len(right) or not (3 <= len(left) <= 9):
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", "", "mismatched FILE fence")
                )
                i += 1
                continue
            attrs = _parse_attrs(attrs_s)
            if attrs is None or "path" not in attrs:
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", "", "malformed FILE attributes")
                )
                i += 1
                continue
            fence = len(left)
            if "fence" in attrs:
                try:
                    fn = int(attrs["fence"])
                except ValueError:
                    framing.append(
                        EnvelopeError("E_SYNTAX_MARKER", "", "bad fence value")
                    )
                    i += 1
                    continue
                if fn < 3 or fn > 9 or fn != fence:
                    framing.append(
                        EnvelopeError("E_SYNTAX_MARKER", "", "fence N out of range or mismatch")
                    )
                    i += 1
                    continue
            close = "<" * fence + "END_FILE" + ">" * fence
            i += 1
            body_lines: list[str] = []
            closed = False
            while i < len(lines):
                if lines[i] == close:
                    closed = True
                    i += 1
                    break
                body_lines.append(lines[i])
                i += 1
            if not closed:
                framing.append(
                    EnvelopeError("E_TRUNCATED", attrs.get("path", ""), "unclosed FILE block")
                )
                break
            body = "\n".join(body_lines)
            if body_lines:
                body = "\n".join(body_lines) + "\n"
            else:
                body = ""
            path = attrs["path"]
            mode_exec = attrs.get("mode") == "exec"
            perr = validate_output_path(path, purpose)
            if perr:
                path_errs.append(EnvelopeError("E_PATH", path, perr))
            key = path.lower()
            if key in seen_paths:
                dup_errs.append(
                    EnvelopeError("E_DUPLICATE", path, f"duplicate FILE path {path!r}")
                )
            else:
                seen_paths[key] = path
            raw_bytes = body.encode("utf-8", errors="surrogateescape")
            if len(raw_bytes) > MAX_OUTPUT_BYTES or "\x00" in body:
                size_errs.append(
                    EnvelopeError("E_SIZE", path, "block exceeds 1 MiB or contains NUL")
                )
            blocks.append(
                FileBlock(path=path, body=body, mode_exec=mode_exec, fence=fence)
            )
            continue

        if m_patch:
            left, attrs_s, right = m_patch.group(1), m_patch.group(2), m_patch.group(3)
            if len(left) != len(right) or not (3 <= len(left) <= 9):
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", "", "mismatched PATCH fence")
                )
                i += 1
                continue
            attrs = _parse_attrs(attrs_s)
            if attrs is None or "out" not in attrs or "file" not in attrs:
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", "", "malformed PATCH attributes")
                )
                i += 1
                continue
            fence = len(left)
            if "fence" in attrs:
                try:
                    fn = int(attrs["fence"])
                except ValueError:
                    framing.append(
                        EnvelopeError("E_SYNTAX_MARKER", "", "bad fence value")
                    )
                    i += 1
                    continue
                if fn < 3 or fn > 9 or fn != fence:
                    framing.append(
                        EnvelopeError("E_SYNTAX_MARKER", "", "fence N out of range or mismatch")
                    )
                    i += 1
                    continue
            close = "<" * fence + "END_PATCH" + ">" * fence
            i += 1
            body_lines = []
            closed = False
            while i < len(lines):
                if lines[i] == close:
                    closed = True
                    i += 1
                    break
                body_lines.append(lines[i])
                i += 1
            if not closed:
                framing.append(
                    EnvelopeError(
                        "E_TRUNCATED", attrs.get("out", ""), "unclosed PATCH block"
                    )
                )
                break
            body = "\n".join(body_lines)
            if body_lines:
                body = "\n".join(body_lines) + "\n"
            else:
                body = ""
            out = attrs["out"]
            fpath = attrs["file"]
            is_new = attrs.get("new") == "true"
            oerr = validate_output_path(out, purpose)
            if oerr:
                path_errs.append(EnvelopeError("E_PATH", out, oerr))
            ferr = validate_patch_file_path(fpath, purpose)
            if ferr:
                path_errs.append(EnvelopeError("E_PATH", fpath, ferr))
            hunks: list[Hunk] = []
            parsed_hunks, herr = _parse_hunks(body, fence)
            if herr:
                framing.append(EnvelopeError("E_SYNTAX_MARKER", out, herr))
            elif parsed_hunks is not None:
                hunks = parsed_hunks
            elif not is_new:
                # Expected hunks but body not hunk-shaped
                framing.append(
                    EnvelopeError("E_SYNTAX_MARKER", out, "PATCH body missing hunks")
                )
            raw_bytes = body.encode("utf-8", errors="surrogateescape")
            if len(raw_bytes) > MAX_OUTPUT_BYTES or "\x00" in body:
                size_errs.append(
                    EnvelopeError("E_SIZE", out, "block exceeds 1 MiB or contains NUL")
                )
            blocks.append(
                PatchBlock(
                    out=out,
                    file=fpath,
                    body=body,
                    new=is_new,
                    fence=fence,
                    hunks=hunks,
                )
            )
            continue

        # Prose line — ignore
        i += 1

    if sentinel_idx is None and not any(e.code == "E_TRUNCATED" for e in framing):
        # Missing sentinel (and not already truncated mid-block)
        if not framing or framing[-1].code != "E_TRUNCATED":
            framing.append(EnvelopeError("E_TRUNCATED", "", "missing END_RESPONSE sentinel"))

    if bundle_prefix is not None:
        if bundle_prefix != expected_bundle_prefix.lower():
            bundle_errs.append(
                EnvelopeError(
                    "E_BUNDLE_MISMATCH",
                    "",
                    f"bundle prefix {bundle_prefix!r} != {expected_bundle_prefix[:8]!r}",
                )
            )

    # Policy dual-name as E_DUPLICATE (architect-intake)
    if purpose == "architect-intake":
        names = {b.path for b in blocks if isinstance(b, FileBlock)}
        if "sprint.toml" in names and "sprint-proposal.toml" in names:
            dup_errs.append(
                EnvelopeError(
                    "E_DUPLICATE",
                    "sprint.toml",
                    "both sprint.toml and sprint-proposal.toml present",
                )
            )

    all_errs = framing + bundle_errs + path_errs + dup_errs + size_errs
    primary = _primary(all_errs)
    return ParseResult(blocks=blocks, errors=primary, bundle_prefix=bundle_prefix)
