"""Headless Grok CLI 2.0+ adapter (`grok --prompt-file <file> --output-format json|stream-json`)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from router.grok_cli import (
    check_grok_auth,
    load_effective_grok_env,
    normalize_grok_model,
    normalize_grok_reasoning_effort,
    resolve_grok_binary,
)

from ..schema import AdapterResult, RunSpec, SuiteConfig
from .base import (
    BaseAdapter,
    HeartbeatFn,
    capture_git_diff_stat,
    kill_process_group,
)


def _normalize_grok_usage(raw_usage: Any) -> Dict[str, Any]:
    if not isinstance(raw_usage, dict):
        return {}
    out: Dict[str, Any] = {}
    in_tok = raw_usage.get("inputTokens")
    if in_tok is None:
        in_tok = raw_usage.get("input_tokens")
    if in_tok is not None:
        out["prompt_tokens"] = int(in_tok)

    out_tok = raw_usage.get("outputTokens")
    if out_tok is None:
        out_tok = raw_usage.get("output_tokens")
    if out_tok is not None:
        out["completion_tokens"] = int(out_tok)

    if "prompt_tokens" in out and "completion_tokens" in out:
        out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]

    reason_tok = raw_usage.get("reasoningTokens")
    if reason_tok is None:
        reason_tok = raw_usage.get("reasoning_tokens")
    if reason_tok is not None:
        out["completion_tokens_details"] = {"reasoning_tokens": int(reason_tok)}

    cache_tok = raw_usage.get("cacheReadTokens")
    if cache_tok is None:
        cache_tok = raw_usage.get("cache_read_tokens")
    if cache_tok is not None:
        out["prompt_tokens_details"] = {"cached_tokens": int(cache_tok)}
    return out


def parse_grok_json(raw_out: str) -> Tuple[str, Dict[str, Any]]:
    """Parse single-object `--output-format json` payload from Grok CLI."""
    extra: Dict[str, Any] = {"output_format": "json"}
    try:
        obj = json.loads(raw_out)
    except json.JSONDecodeError:
        return raw_out, extra
    if not isinstance(obj, dict):
        return raw_out, extra
    content = str(obj.get("result") or obj.get("text") or "")
    extra.update(
        {
            "duration_ms": obj.get("duration_ms"),
            "duration_api_ms": obj.get("duration_api_ms"),
            "session_id": obj.get("session_id") or obj.get("sessionId"),
            "is_error": obj.get("is_error"),
        }
    )
    if obj.get("model"):
        extra["model"] = str(obj["model"])
        extra["resolved_model_label"] = str(obj["model"])
    usage = _normalize_grok_usage(obj.get("usage"))
    if usage:
        extra["usage"] = usage
    return content, extra


def parse_grok_stream_json(raw_out: str) -> Tuple[str, Dict[str, Any]]:
    """Parse NDJSON `--output-format stream-json` output from Grok CLI."""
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
        if ev_type == "system" and ev.get("subtype") == "init":
            if ev.get("model"):
                extra["model"] = str(ev["model"])
                extra["resolved_model_label"] = str(ev["model"])
            if ev.get("session_id"):
                extra["session_id"] = ev["session_id"]
        elif ev_type == "tool_call" and ev.get("subtype") == "started":
            tool_calls += 1
        elif ev_type == "result":
            if ev.get("result"):
                final_result = str(ev["result"])
            for k in ("duration_ms", "duration_api_ms", "session_id", "is_error"):
                if k in ev:
                    extra[k] = ev[k]
            usage = _normalize_grok_usage(ev.get("usage"))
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


class GrokCliAdapter(BaseAdapter):
    name = "grok_cli"

    def _binary(self, spec: RunSpec) -> Tuple[Optional[str], Optional[str]]:
        preferred = spec.params.get("binary") or os.environ.get("ATOOLS_GROK_BIN") or os.environ.get("CURSOR_AGENT_CMD")
        return resolve_grok_binary(preferred=str(preferred) if preferred else None)

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        b, err = self._binary(spec)
        if not b:
            return False, err or "Grok CLI not found"
        ok_auth, auth_msg = check_grok_auth(b)
        if not ok_auth:
            return False, auth_msg
        return True, f"grok_cli={b} ({auth_msg})"

    def build_command(
        self,
        binary: str,
        spec: RunSpec,
        *,
        prompt_file: Optional[Path] = None,
    ) -> List[str]:
        output_format = str(spec.params.get("output_format") or "json")
        cmd = [binary, "--no-auto-update"]
        if prompt_file is not None:
            cmd.extend(["--prompt-file", str(prompt_file.resolve())])
        else:
            cmd.append("-p")
        cmd.extend(["--output-format", output_format])

        if spec.model:
            cmd.extend(["--model", normalize_grok_model(spec.model)])

        effort = normalize_grok_reasoning_effort(
            spec.params.get("reasoning_effort") or os.environ.get("ATOOLS_THINKING")
        )
        if effort:
            cmd.extend(["--reasoning-effort", effort])

        if output_format == "stream-json" and spec.params.get("include_partial_messages"):
            cmd.append("--include-partial-messages")

        if spec.mode == "agentic-readonly":
            cmd.extend(["--permission-mode", "plan", "--sandbox", "enabled"])
        else:
            perm_mode = spec.params.get("permission_mode")
            if perm_mode:
                cmd.extend(["--permission-mode", str(perm_mode)])
            elif spec.params.get("always_approve") or spec.params.get("trust") is True:
                cmd.append("--always-approve")
            else:
                cmd.extend(["--permission-mode", "auto"])
            if spec.params.get("sandbox"):
                cmd.extend(["--sandbox", str(spec.params["sandbox"])])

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
        binary, bin_err = self._binary(spec)
        if not binary:
            return AdapterResult(
                ok=False,
                exit_code=127,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                error=bin_err or "Grok CLI binary not found",
            )

        run_dir = work_dir / "runs" / spec.slug
        run_dir.mkdir(parents=True, exist_ok=True)
        ws_dir = self._prepare_workspace(suite, spec, run_dir)
        prompt_file = run_dir / "prompt.txt"
        prompt_file.write_text(staged_prompt, encoding="utf-8")

        output_format = str(spec.params.get("output_format") or "json")
        cmd = self.build_command(binary, spec, prompt_file=prompt_file)
        stdout_path = run_dir / "raw_stdout.txt"
        stderr_path = run_dir / "raw_stderr.txt"
        run_env = load_effective_grok_env()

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
                stdout_path.open("w", encoding="utf-8", errors="replace") as out_fp,
                stderr_path.open("w", encoding="utf-8", errors="replace") as err_fp,
            ):
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=out_fp,
                    stderr=err_fp,
                    cwd=str(ws_dir),
                    env=run_env,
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
                error=f"Grok CLI timed out after {spec.timeout_sec}s",
            )

        if rc != 0:
            return AdapterResult(
                ok=False,
                exit_code=rc,
                elapsed_sec=elapsed,
                raw_output=(raw_out + "\n" + raw_err).strip(),
                content="",
                extra_meta={"output_format": output_format},
                error=f"Grok CLI exited rc={rc}: {raw_err.strip()[:300]}",
            )

        if output_format == "json":
            content, extra_meta = parse_grok_json(raw_out)
        elif output_format == "stream-json":
            content, extra_meta = parse_grok_stream_json(raw_out)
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
            error="Grok CLI reported is_error=true" if is_err else None,
        )
