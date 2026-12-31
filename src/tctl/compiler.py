"""esbuild view compiler with CSP lint, heavy flock, and dist CAS publish."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional, Union

from .cas_state import (
    CasConflictError,
    artifact_dir,
    atomic_write_bytes,
    publish_meta,
    validate_aid,
)
from .csp_lint import emit_findings, lint_text
from .protocol import EXIT_CAS_CONFLICT, EXIT_ERROR, EXIT_OK, EXIT_SELF_REPAIR

_SCRIPT_SRC_RE = re.compile(
    r"<script\b([^>]*?)\bsrc\s*=\s*(['\"])(.*?)\2([^>]*)>\s*</script>",
    re.IGNORECASE | re.DOTALL,
)
_INLINE_SCRIPT_RE = re.compile(
    r"<script\b([^>]*)>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_ESBUILD_LOC_RE = re.compile(r":(\d+):(\d+):")

_REACT_SHIM = """\
function createElement(type, props) {
  var children = Array.prototype.slice.call(arguments, 2);
  return { type: type, props: props || {}, children: children };
}
var Fragment = "Fragment";
var React = { createElement: createElement, Fragment: Fragment };
module.exports = React;
module.exports.createElement = createElement;
module.exports.Fragment = Fragment;
module.exports.default = React;
"""
_JSX_RUNTIME_SHIM = """\
function jsx(type, props) {
  var children = props && props.children;
  return { type: type, props: props || {}, children: children };
}
module.exports = { jsx: jsx, jsxs: jsx, jsxDEV: jsx, Fragment: "Fragment" };
"""
_INJECT_SHIM = 'import React from "react";\nexport { React };\n'


@dataclass
class CompileResult:
    exit_code: int
    stderr: str = ""
    dist_hash: Optional[str] = None
    index_html: Optional[Path] = None
    schema_ver: Optional[int] = None


def _esbuild_bin() -> str:
    found = shutil.which("esbuild")
    if found:
        return found
    fallback = "/usr/local/bin/esbuild"
    if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
        return fallback
    raise FileNotFoundError("esbuild not found on PATH")


def heavy_lock_path() -> Path:
    return Path(os.environ.get("ATOOLS_HEAVY_LOCK") or "/tmp/atools-heavy.lock")


def _ancestor_pids() -> List[int]:
    pids: List[int] = []
    pid = os.getpid()
    seen = set()
    while pid and pid not in seen:
        seen.add(pid)
        pids.append(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            rparen = stat.rfind(")")
            pid = int(stat[rparen + 2 :].split()[1])
        except (OSError, IndexError, ValueError):
            break
        if pid <= 1:
            pids.append(pid)
            break
    return pids


def _pid_has_file_open(pid: int, path: Path) -> bool:
    try:
        target = path.resolve()
    except OSError:
        target = path
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        entries = list(fd_dir.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            if entry.resolve() == target:
                return True
        except OSError:
            continue
    return False


def _ancestor_holds_lock(path: Path) -> bool:
    for pid in _ancestor_pids():
        if _pid_has_file_open(pid, path):
            return True
    return False


@contextlib.contextmanager
def heavy_lock(timeout_s: float = 600.0) -> Iterator[None]:
    path = heavy_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o666)
    owned = False
    deadline = time.time() + timeout_s
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                owned = True
                break
            except BlockingIOError:
                if _ancestor_holds_lock(path):
                    break
                if time.time() >= deadline:
                    raise TimeoutError(f"flock wait timed out for {path}")
                time.sleep(0.05)
        yield
    finally:
        if owned:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _react_resolvable(start: Path) -> bool:
    for directory in [start, *start.parents]:
        if (directory / "node_modules" / "react").exists():
            return True
    return False


def _write_shims(shim_dir: Path) -> tuple[Path, Path, Path]:
    react = shim_dir / "react.js"
    runtime = shim_dir / "jsx-runtime.js"
    inject = shim_dir / "inject.js"
    react.write_text(_REACT_SHIM, encoding="utf-8")
    runtime.write_text(_JSX_RUNTIME_SHIM, encoding="utf-8")
    inject.write_text(_INJECT_SHIM, encoding="utf-8")
    return react, runtime, inject


def _run_esbuild(entry: Path, outfile: Path, workdir: Path) -> subprocess.CompletedProcess[str]:
    cmd = [
        _esbuild_bin(),
        str(entry),
        "--bundle",
        "--format=iife",
        "--platform=browser",
        "--target=es2020",
        "--jsx-side-effects",
        f"--outfile={outfile}",
        "--log-level=error",
    ]
    shim_tmp = None
    if entry.suffix.lower() in {".tsx", ".jsx", ".ts", ".js"} and not _react_resolvable(entry.parent):
        shim_tmp = tempfile.TemporaryDirectory(prefix="tctl-react-")
        react, runtime, inject = _write_shims(Path(shim_tmp.name))
        cmd.extend(
            [
                f"--alias:react={react}",
                f"--alias:react/jsx-runtime={runtime}",
                f"--inject:{inject}",
            ]
        )
    try:
        return subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        if shim_tmp is not None:
            shim_tmp.cleanup()


def _wrap_html(bundle_js: str, title: str = "tctl") -> str:
    safe_js = bundle_js.replace("</script>", "<\\/script>")
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\"/>\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"/>\n"
        f"<title>{title}</title>\n</head>\n<body>\n"
        "<div id=\"root\"></div>\n<script>\n"
        f"{safe_js}\n</script>\n</body>\n</html>\n"
    )


def _diag(path: Path, message: str, line: int = 1, col: int = 1) -> str:
    return f"{path}:{line}:{col}: {message}"


def _compile_js_entry(entry: Path, workdir: Path) -> tuple[int, str, str]:
    with tempfile.TemporaryDirectory(prefix="tctl-esbuild-") as tmp:
        outfile = Path(tmp) / "bundle.js"
        proc = _run_esbuild(entry, outfile, workdir)
        stderr = proc.stderr or proc.stdout or ""
        if proc.returncode != 0:
            if not _ESBUILD_LOC_RE.search(stderr):
                stderr = stderr + _diag(entry, "esbuild compile failed") + "\n"
            return EXIT_SELF_REPAIR, "", stderr
        return EXIT_OK, outfile.read_text(encoding="utf-8"), stderr


def _bundle_html(source: Path) -> tuple[int, str, str]:
    html = source.read_text(encoding="utf-8")
    workdir = source.parent
    errors: List[str] = []

    def replace_src(match: re.Match[str]) -> str:
        src = match.group(3)
        if re.match(r"https?://", src, re.IGNORECASE):
            return match.group(0)
        script_path = (workdir / src).resolve()
        code, bundle, stderr = _compile_js_entry(script_path, script_path.parent)
        if code != EXIT_OK:
            errors.append(stderr)
            return match.group(0)
        return f"<script>\n{bundle}\n</script>"

    html = _SCRIPT_SRC_RE.sub(replace_src, html)
    if errors:
        return EXIT_SELF_REPAIR, "", "".join(errors)

    inline_errors: List[str] = []

    def replace_inline(match: re.Match[str]) -> str:
        attrs, body = match.group(1), match.group(2)
        if re.search(r"\bsrc\s*=", attrs or "", re.IGNORECASE):
            return match.group(0)
        if not body.strip():
            return match.group(0)
        with tempfile.TemporaryDirectory(prefix="tctl-inline-") as tmp:
            entry = Path(tmp) / "inline.js"
            entry.write_text(body, encoding="utf-8")
            code, bundle, stderr = _compile_js_entry(entry, workdir)
            if code != EXIT_OK:
                inline_errors.append(stderr)
                return match.group(0)
            return f"<script>\n{bundle}\n</script>"

    html = _INLINE_SCRIPT_RE.sub(replace_inline, html)
    if inline_errors:
        return EXIT_SELF_REPAIR, "", "".join(inline_errors)
    if "<html" not in html.lower():
        html = _wrap_html(f"document.documentElement.innerHTML = {html!r};")
    return EXIT_OK, html, ""


def compile_view(
    aid: str,
    source: Union[str, Path],
    *,
    root: Optional[Union[str, Path]] = None,
    expect_dist_hash: Optional[str] = None,
    require_expect_dist_hash: bool = False,
) -> CompileResult:
    stderr_chunks: List[str] = []

    def fail(code: int, message: str) -> CompileResult:
        text = "".join(stderr_chunks) + message
        if message:
            sys.stderr.write(message if message.endswith("\n") else message + "\n")
        return CompileResult(exit_code=code, stderr=text)

    try:
        validate_aid(aid)
    except ValueError as exc:
        return fail(EXIT_ERROR, str(exc))

    source_path = Path(source)
    if not source_path.is_file():
        return fail(EXIT_ERROR, _diag(source_path, "source file not found"))

    suffix = source_path.suffix.lower()
    if suffix not in {".tsx", ".jsx", ".html"}:
        return fail(EXIT_SELF_REPAIR, _diag(source_path, f"unsupported source type {suffix}"))

    try:
        with heavy_lock():
            raw = source_path.read_text(encoding="utf-8")
            findings = lint_text(raw, str(source_path))
            if findings:
                emit_findings(findings)
                text = "\n".join(f.format() for f in findings) + "\n"
                return CompileResult(exit_code=EXIT_SELF_REPAIR, stderr=text)

            if suffix == ".html":
                code, html, err = _bundle_html(source_path)
            else:
                code, bundle, err = _compile_js_entry(source_path, source_path.parent)
                html = _wrap_html(bundle) if code == EXIT_OK else ""
            if err:
                sys.stderr.write(err if err.endswith("\n") else err + "\n")
                stderr_chunks.append(err)
            if code != EXIT_OK:
                return CompileResult(exit_code=EXIT_SELF_REPAIR, stderr="".join(stderr_chunks) or err)

            out_findings = lint_text(html, "index.html")
            if out_findings:
                emit_findings(out_findings)
                text = "\n".join(f.format() for f in out_findings) + "\n"
                return CompileResult(exit_code=EXIT_SELF_REPAIR, stderr=text)

            digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
            dest = artifact_dir(aid, root) / "dist" / digest / "index.html"
            atomic_write_bytes(dest, html.encode("utf-8"))
            try:
                meta = publish_meta(
                    aid,
                    digest,
                    expect_dist_hash=expect_dist_hash,
                    require_expect=require_expect_dist_hash,
                    root=root,
                )
            except CasConflictError as exc:
                msg = str(exc) + "\n"
                sys.stderr.write(msg)
                return CompileResult(
                    exit_code=EXIT_CAS_CONFLICT,
                    stderr=msg,
                    dist_hash=digest,
                    index_html=dest,
                )
            return CompileResult(
                exit_code=EXIT_OK,
                stderr="".join(stderr_chunks),
                dist_hash=digest,
                index_html=dest,
                schema_ver=int(meta["schema_ver"]),
            )
    except FileNotFoundError as exc:
        return fail(EXIT_ERROR, str(exc))
    except TimeoutError as exc:
        return fail(EXIT_ERROR, str(exc))
