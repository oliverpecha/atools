"""Headless Cursor Agent CLI adapter (`agent -p --output-format json|stream-json`)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..schema import AdapterResult, RunSpec, SuiteConfig
from .base import (
    BaseAdapter,
    HeartbeatFn,
    capture_git_diff_stat,
    kill_process_group,
)


def _normalize_cursor_usage(raw_usage: Any) -> Dict[str, Any]:
    if not isinstance(raw_usage, dict):
        return {}
    out: Dict[str, Any] = {}
    if raw_usage.get("inputTokens") is not None:
        out["prompt_tokens"] = int(raw_usage["inputTokens"])
    if raw_usage.get("outputTokens") is not None:
        out["completion_tokens"] = int(raw_usage["outputTokens"])
    if "prompt_tokens" in out and "completion_tokens" in out:
        out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    if raw_usage.get("reasoningTokens") is not None:
        out["completion_tokens_details"] = {"reasoning_tokens": int(raw_usage["reasoningTokens"])}
    if raw_usage.get("cacheReadTokens") is not None:
        out["prompt_tokens_details"] = {"cached_tokens": int(raw_usage["cacheReadTokens"])}
    return out


def parse_cursor_json(raw_out: str) -> Tuple[str, Dict[str, Any]]:
    """Parse single-object `--output-format json` payload from Cursor CLI."""
    extra: Dict[str, Any] = {"output_format": "json"}
    try:
        obj = json.loads(raw_out)
    except json.JSONDecodeError:
        return raw_out, extra
    if not isinstance(obj, dict):
        return raw_out, extra
    content = str(obj.get("result") or "")
    extra.update(
        {
            "duration_ms": obj.get("duration_ms"),
            "duration_api_ms": obj.get("duration_api_ms"),
            "session_id": obj.get("session_id"),
            "is_error": obj.get("is_error"),
        }
    )
    usage = _normalize_cursor_usage(obj.get("usage"))
    if usage:
        extra["usage"] = usage
    return content, extra


def parse_cursor_stream_json(raw_out: str) -> Tuple[str, Dict[str, Any]]:
    """Parse NDJSON `--output-format stream-json` output from Cursor CLI."""
    tool_calls = 0
    assistant_chunks: List[str] = []
    final_result: Optional[str] = None
    extra: Dict[str, Any] = {"output_format": "stream-json"}
    for ln in raw_out.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            ev = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        ev_type = ev.get("type")
        if ev_type == "tool_call" and ev.get("subtype") == "started":
            tool_calls += 1
        elif ev_type == "result":
            if ev.get("result"):
                final_result = str(ev["result"])
            for k in ("duration_ms", "duration_api_ms", "session_id", "is_error"):
                if k in ev:
                    extra[k] = ev[k]
            usage = _normalize_cursor_usage(ev.get("usage"))
            if usage:
                extra["usage"] = usage
        elif ev_type == "assistant":
            msg = ev.get("message") or {}
            for blk in msg.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                    assistant_chunks.append(str(blk["text"]))
    extra["tool_calls"] = tool_calls
    content = final_result if final_result is not None else "".join(assistant_chunks)
    return content, extra


class CursorCliAdapter(BaseAdapter):
    name = "cursor_cli"

    def _binary(self, spec: RunSpec) -> Optional[str]:
        preferred = spec.params.get("binary") or os.environ.get("CURSOR_AGENT_CMD")
        if preferred:
            return shutil.which(str(preferred))
        for cand in ("agent", "cursor-agent"):
            found = shutil.which(cand)
            if found:
                return found
        return None

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        b = self._binary(spec)
        if not b:
            return False, "Cursor CLI (`agent` / `cursor-agent`) not found on PATH"
        return True, f"cursor_cli={b}"

    def build_command(self, binary: str, spec: RunSpec) -> List[str]:
        output_format = str(spec.params.get("output_format") or "json")
        cmd = [binary, "-p", "--output-format", output_format]
        if spec.model:
            cmd.extend(["--model", spec.model])
        if output_format == "stream-json":
            cmd.append("--stream-partial-output")
        cursor_mode = spec.params.get("cursor_mode")
        if not cursor_mode and spec.mode == "agentic-readonly":
            cursor_mode = "ask"
        if cursor_mode:
            cmd.extend(["--mode", str(cursor_mode)])
        if spec.params.get("trust", True):
            cmd.append("--trust")
        return cmd

    def _prepare_workspace(self, suite: SuiteConfig, spec: RunSpec, run_dir: Path) -> Path:
        isolate = bool(spec.params.get("isolate_workspace", True))
        if not isolate and spec.params.get("workspace"):
            return Path(str(spec.params["workspace"]))
        ws_dir = run_dir / "workspace"
        if ws_dir.exists():
            shutil.rmtree(ws_dir)
        ws_dir.mkdir(parents=True, exist_ok=True)
        src_raw = spec.params.get("workspace") or (
            suite.artifact.path if (suite.artifact and suite.artifact.attach_mode == "workspace_copy") else None
        )
        if src_raw:
            src = Path(str(src_raw))
            if src.is_dir():
                shutil.copytree(src, ws_dir, dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, ws_dir / src.name)
        return ws_dir

    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        binary = self._binary(spec)
        if not binary:
            return AdapterResult(
                ok=False,
                exit_code=127,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                error="Cursor CLI binary not found",
            )

        run_dir = work_dir / "runs" / spec.slug
        run_dir.mkdir(parents=True, exist_ok=True)
        ws_dir = self._prepare_workspace(suite, spec, run_dir)
        prompt_file = run_dir / "prompt.txt"
        prompt_file.write_text(staged_prompt, encoding="utf-8")

        output_format = str(spec.params.get("output_format") or "json")
        cmd = self.build_command(binary, spec)
        stdout_path = run_dir / "raw_stdout.txt"
        stderr_path = run_dir / "raw_stderr.txt"

        t0 = time.monotonic()
        stop_hb = threading.Event()
        hb_interval = float(spec.params.get("heartbeat_sec", 30))

        def _hb_loop() -> None:
            while not stop_hb.wait(hb_interval):
                if heartbeat:
                    sz = stdout_path.stat().st_size if stdout_path.is_file() else 0
                    heartbeat(spec.slug, int(time.monotonic() - t0), 0, sz)

        hb_thread = threading.Thread(target=_hb_loop, daemon=True) if heartbeat else None
        if hb_thread:
            hb_thread.start()

        timed_out = False
        rc = 1
        try:
            with (
                prompt_file.open("rb") as in_fp,
                stdout_path.open("w", encoding="utf-8", errors="replace") as out_fp,
                stderr_path.open("w", encoding="utf-8", errors="replace") as err_fp,
            ):
                proc = subprocess.Popen(
                    cmd,
                    stdin=in_fp,
                    stdout=out_fp,
                    stderr=err_fp,
                    cwd=str(ws_dir),
                    start_new_session=True,
                )
                try:
                    rc = proc.wait(timeout=float(spec.timeout_sec))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    kill_process_group(proc)
                    rc = 124
        finally:
            stop_hb.set()
            if hb_thread:
                hb_thread.join(timeout=1.0)

        elapsed = round(time.monotonic() - t0, 1)
        raw_out = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.is_file() else ""
        raw_err = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""

        if timed_out:
            return AdapterResult(
                ok=False,
                exit_code=124,
                elapsed_sec=elapsed,
                raw_output=raw_out,
                content="",
                extra_meta={"output_format": output_format},
                error=f"Cursor CLI timed out after {spec.timeout_sec}s (possible -p socket hang)",
            )

        if rc != 0:
            return AdapterResult(
                ok=False,
                exit_code=rc,
                elapsed_sec=elapsed,
                raw_output=(raw_out + "\n" + raw_err).strip(),
                content="",
                extra_meta={"output_format": output_format},
                error=f"Cursor CLI exited rc={rc}: {raw_err.strip()[:300]}",
            )

        if output_format == "json":
            content, extra_meta = parse_cursor_json(raw_out)
        elif output_format == "stream-json":
            content, extra_meta = parse_cursor_stream_json(raw_out)
        else:
            content, extra_meta = raw_out, {"output_format": output_format}

        diff_stat = capture_git_diff_stat(ws_dir)
        if diff_stat:
            extra_meta["git_diff_stat"] = diff_stat

        usage = extra_meta.pop("usage", {}) if isinstance(extra_meta.get("usage"), dict) else {}
        is_err = bool(extra_meta.get("is_error"))
        return AdapterResult(
            ok=not is_err,
            exit_code=1 if is_err else 0,
            elapsed_sec=elapsed,
            raw_output=raw_out,
            content=content,
            usage=usage,
            extra_meta=extra_meta,
            error="Cursor CLI reported is_error=true" if is_err else None,
        )
