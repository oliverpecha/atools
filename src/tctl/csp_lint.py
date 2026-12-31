"""Static CSP firewall for tctl views. Failures use exit code 2."""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Sequence, Union

from .protocol import EXIT_SELF_REPAIR

# Order matters only for stable diagnostics.
_RULES: Sequence[tuple[str, re.Pattern[str]]] = (
    ("window.webkit", re.compile(r"window\.webkit")),
    ("messageHandlers", re.compile(r"messageHandlers")),
    (
        "external script",
        re.compile(
            r"<script\b[^>]*\bsrc\s*=\s*(['\"]?)https?://",
            re.IGNORECASE,
        ),
    ),
    (
        "external link",
        re.compile(
            r"<link\b[^>]*\bhref\s*=\s*(['\"]?)https?://",
            re.IGNORECASE,
        ),
    ),
    (
        "external import()",
        re.compile(r"""import\s*\(\s*(['"])https?://""", re.IGNORECASE),
    ),
    ("eval(", re.compile(r"\beval\s*\(")),
    ("new Function(", re.compile(r"\bnew\s+Function\s*\(")),
    ("document.cookie", re.compile(r"document\.cookie")),
    ("localStorage", re.compile(r"\blocalStorage\b")),
    ("sessionStorage", re.compile(r"\bsessionStorage\b")),
)


@dataclass(frozen=True)
class LintFinding:
    path: str
    line: int
    col: int
    rule: str
    snippet: str

    def format(self) -> str:
        return f"{self.path}:{self.line}:{self.col}: forbidden {self.rule}"


def _line_col(text: str, index: int) -> tuple[int, int]:
    line = text.count("\n", 0, index) + 1
    last_nl = text.rfind("\n", 0, index)
    col = index - last_nl
    return line, col


def lint_text(text: str, path: str = "<input>") -> List[LintFinding]:
    findings: List[LintFinding] = []
    for rule, pattern in _RULES:
        for match in pattern.finditer(text):
            line, col = _line_col(text, match.start())
            findings.append(
                LintFinding(
                    path=path,
                    line=line,
                    col=col,
                    rule=rule,
                    snippet=match.group(0),
                )
            )
    findings.sort(key=lambda f: (f.line, f.col, f.rule))
    return findings


def lint_path(path: Union[str, Path]) -> List[LintFinding]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    return lint_text(text, str(p))


def emit_findings(findings: Iterable[LintFinding], stream=None) -> None:
    out = sys.stderr if stream is None else stream
    for finding in findings:
        print(finding.format(), file=out)


def lint_or_exit_code(text: str, path: str = "<input>") -> int:
    findings = lint_text(text, path)
    if findings:
        emit_findings(findings)
        return EXIT_SELF_REPAIR
    return 0
