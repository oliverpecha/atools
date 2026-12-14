"""Adapter for `arouter --engine goose` (single-shot and agentic modes)."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from ..schema import AdapterResult, RunSpec, SuiteConfig
from .base import (
    BaseAdapter,
    HeartbeatFn,
    capture_git_diff_stat,
    is_known_nvidia_404,
    kill_process_group,
)


class ArouterGooseAdapter(BaseAdapter):
    name = "arouter_goose"

    def preflight(self, spec: RunSpec) -> tuple[bool, str]:
        if is_known_nvidia_404(spec.model):
            return True, f"known NVIDIA NIM 404 (will emit clean 404 stub): {spec.model}"
        if not shutil.which("arouter"):
            return False, "arouter binary not found on PATH"
        return True, "arouter found"

    def _prepare_workspace(self, suite: SuiteConfig, spec: RunSpec, run_dir: Path) -> Path:
        if spec.mode == "single-shot":
            return Path(str(spec.params.get("cwd") or run_dir))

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

    def build_command(self, spec: RunSpec, instr_file: Path, label: str) -> List[str]:
        cmd = [
            "arouter",
            "--engine",
            "goose",
            "--model",
            spec.model,
            "--timeout",
            f"{spec.timeout_sec}s",
            "--label",
            label,
        ]
        if spec.params.get("thinking"):
            cmd.extend(["--thinking", str(spec.params["thinking"])])
        if spec.mode == "single-shot":
            cmd.append("--single-shot")
        elif "max_turns" in spec.params:
            cmd.extend(["--turns", str(spec.params["max_turns"])])
        cmd.extend(["--instructions", str(instr_file)])
        return cmd

    def run(
        self,
        suite: SuiteConfig,
        spec: RunSpec,
        staged_prompt: str,
        work_dir: Path,
        heartbeat: Optional[HeartbeatFn] = None,
    ) -> AdapterResult:
        if is_known_nvidia_404(spec.model):
            return AdapterResult(
                ok=False,
                exit_code=404,
                elapsed_sec=0.0,
                raw_output="",
                content="",
                extra_meta={"pre_filtered_404": True, "http_status": 404, "mode": spec.mode},
                error=f"NVIDIA NIM endpoint HTTP 404 (pre-filtered via model_resolver): {spec.model}",
            )

        run_dir = work_dir / "runs" / spec.slug
        run_dir.mkdir(parents=True, exist_ok=True)
        ws_dir = self._prepare_workspace(suite, spec, run_dir)

        effective_prompt = staged_prompt.replace("{{WORKSPACE}}", str(ws_dir))
        instr_file = run_dir / "instructions.txt"
        instr_file.write_text(effective_prompt, encoding="utf-8")
        ts = datetime.now(timezone.utc).strftime("%H%M%S")
        label = f"abench-{spec.slug}-{ts}"
        cmd = self.build_command(spec, instr_file, label)

        env = os.environ.copy()
        if "max_turns" in spec.params and spec.mode == "single-shot":
            env["ATOOLS_SINGLE_SHOT_MAX_TURNS"] = str(spec.params["max_turns"])
        if "max_tokens" in spec.params:
            env["GOOSE_MAX_TOKENS"] = str(spec.params["max_tokens"])
        for k, v in (spec.params.get("env") or {}).items():
            env[str(k)] = str(v)

        t0 = time.monotonic()
        raw_out_path = run_dir / "raw_output.txt"
        deadline = t0 + spec.timeout_sec + 60
        stop_hb = threading.Event()

        def _hb_loop() -> None:
            while not stop_hb.wait(30.0):
                if heartbeat:
                    size = raw_out_path.stat().st_size if raw_out_path.is_file() else 0
                    heartbeat(spec.slug, int(time.monotonic() - t0), 0, size)

        hb_thread = threading.Thread(target=_hb_loop, daemon=True) if heartbeat else None
        if hb_thread:
            hb_thread.start()

        hide_paths = [str(x) for x in (spec.params.get("hide_paths") or []) if str(x).strip()]
        launch_cmd = list(cmd)
        if hide_paths and shutil.which("unshare") and os.environ.get("ATOOLS_TEST_MODE") != "1":
            hide_lines = [
                "set -e",
                "for hp in " + " ".join(shlex.quote(h) for h in hide_paths) + "; do",
                "  if [ -d \"$hp\" ]; then mount -t tmpfs -o size=1M,ro tmpfs \"$hp\";",
                "  elif [ -f \"$hp\" ]; then mount --bind /dev/null \"$hp\"; fi",
                "done",
                "exec \"$@\"",
            ]
            launch_cmd = ["unshare", "--mount", "--propagation", "private", "bash", "-c", "\n".join(hide_lines), "_", *launch_cmd]

        scope_unit = None
        if shutil.which("systemd-run") and os.environ.get("ATOOLS_TEST_MODE") != "1":
            safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in spec.slug)
            scope_unit = f"abench-{safe_slug}-{ts}-{os.getpid()}"
            launch_cmd = [
                "systemd-run",
                "--scope",
                "--quiet",
                f"--unit={scope_unit}",
                "--property=KillMode=control-group",
                "--property=OOMPolicy=continue",
                "--property=MemoryMax=2500M",
                "--",
                *launch_cmd,
            ]

        timed_out = False
        rc = 1
        proc = None
        try:
            with raw_out_path.open("w", encoding="utf-8", errors="replace") as out_fp:
                proc = subprocess.Popen(
                    launch_cmd,
                    stdout=out_fp,
                    stderr=subprocess.STDOUT,
                    env=env,
                    cwd=str(ws_dir),
                    start_new_session=True,
                )
                try:
                    rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    kill_process_group(proc)
                    rc = 124
            if rc == 124:
                timed_out = True
        except FileNotFoundError:
            stop_hb.set()
            return AdapterResult(
                ok=False,
                exit_code=127,
                elapsed_sec=round(time.monotonic() - t0, 1),
                raw_output="",
                content="",
                extra_meta={"label": label, "mode": spec.mode},
                error="arouter binary not found on PATH",
            )
        finally:
            if scope_unit:
                try:
                    subprocess.run(
                        ["systemctl", "stop", f"{scope_unit}.scope"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        check=False,
                    )
                except Exception:
                    pass
            if proc is not None and proc.poll() is None:
                kill_process_group(proc)
            stop_hb.set()
            if hb_thread:
                hb_thread.join(timeout=1.0)

        elapsed = round(time.monotonic() - t0, 1)
        raw = raw_out_path.read_text(encoding="utf-8", errors="replace") if raw_out_path.is_file() else ""
        extra_meta = {"label": label, "mode": spec.mode, "workspace_dir": str(ws_dir)}
        if spec.mode != "single-shot":
            diff_stat = capture_git_diff_stat(ws_dir)
            if diff_stat:
                extra_meta["git_diff_stat"] = diff_stat

        if timed_out:
            return AdapterResult(
                ok=False,
                exit_code=124,
                elapsed_sec=elapsed,
                raw_output=raw,
                content="",
                extra_meta=extra_meta,
                error=f"arouter goose timed out after {spec.timeout_sec}s",
            )

        return AdapterResult(
            ok=(rc == 0),
            exit_code=rc,
            elapsed_sec=elapsed,
            raw_output=raw,
            content=raw,
            extra_meta=extra_meta,
            error=None if rc == 0 else f"arouter exited with rc={rc}",
        )
