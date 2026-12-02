"""Zero-LLM-token sequential benchmark queue runner with resume, SHA checks, and reporting."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from .adapters import ADAPTER_REGISTRY
from .notify import notify_telegram_best_effort
from .schema import RunSpec, SuiteConfig, sha256_file
from .validators import validate_result


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BenchmarkRunner:
    def __init__(self, suite: SuiteConfig) -> None:
        self.suite = suite
        self.work_dir = Path(suite.work_dir)
        self.out_dir = Path(suite.output_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.work_dir / "state.txt"
        self.results_jsonl = self.work_dir / "results.jsonl"
        self.meta_file = self.work_dir / "suite_meta.json"
        self.stop_file = self.out_dir / "BENCH_STOPPED.md"

    def _log(self, msg: str) -> None:
        print(f"[{utc_now()}] {msg}", flush=True)

    def _set_state(self, lines: dict) -> None:
        body = [f"UPDATED_UTC={utc_now()}"] + [f"{k}={v}" for k, v in lines.items()]
        self.state_file.write_text("\n".join(body) + "\n", encoding="utf-8")

    def _write_suite_meta(self) -> None:
        payload = {
            "suite_id": self.suite.suite_id,
            "title": self.suite.title,
            "output_dir": str(self.out_dir),
            "work_dir": str(self.work_dir),
            "manifest_path": self.suite.manifest_path,
            "updated_utc": utc_now(),
        }
        self.meta_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def _trigger_systemic_stop(self, reason: str, code: int, model: str = "suite", slug: str = "suite") -> int:
        self.stop_file.write_text(
            f"# abench Systemic Hard Stop\n\n"
            f"- Timestamp (UTC): {utc_now()}\n"
            f"- Suite: `{self.suite.suite_id}`\n"
            f"- Run: `{slug}` (`{model}`)\n"
            f"- Code: {code}\n"
            f"- Reason: {reason}\n",
            encoding="utf-8",
        )
        self._set_state({"STATE": "STOPPED_SYSTEMIC", "STAGE": "STOPPED_SYSTEMIC", "CODE": code, "REASON": reason})
        self._log(f"HARD STOP (code={code}): {reason}")
        notify_telegram_best_effort(
            f"[abench] HARD STOP {self.suite.suite_id} at {slug} (rc={code}): {reason}",
            suite_id=self.suite.suite_id,
        )
        return 1

    def verify_artifact(self) -> Optional[str]:
        art = self.suite.artifact
        if not art:
            return None
        p = Path(art.path)
        if not p.exists():
            raise RuntimeError(f"Target artifact missing: {p}")
        if art.expected_sha256:
            cur = sha256_file(p)
            if cur != art.expected_sha256:
                raise RuntimeError(f"Artifact SHA-256 mismatch: got={cur} expected={art.expected_sha256}")
        if art.attach_mode == "inline" and p.is_file():
            return p.read_text(encoding="utf-8")
        return None

    def _write_report(self, spec: RunSpec, status: str, meta: dict, body: str) -> Path:
        out_path = self.out_dir / spec.out_filename
        lines = ["# Bundle Audit / Benchmark Report", "", "## Metadata"]
        lines.append(f"- Suite: `{self.suite.suite_id}`")
        lines.append(f"- Model: `{spec.model}`")
        lines.append(f"- Adapter: `{spec.adapter}` (mode=`{spec.mode}`)")
        if spec.thinking_note:
            lines.append(f"- Thinking Setting: {spec.thinking_note}")
        for k, v in meta.items():
            lines.append(f"- {k}: {v}")
        lines.append(f"- Status Tag: {status}")
        lines.extend(["", "## Model Output" if status == "PASS" else "## Failure Snippet", "", body.strip(), ""])
        out_path.write_text("\n".join(lines), encoding="utf-8")
        return out_path

    def _append_jsonl(self, record: dict) -> None:
        with self.results_jsonl.open("a", encoding="utf-8") as jf:
            jf.write(json.dumps(record) + "\n")

    def run(self, only_slugs: Optional[Iterable[str]] = None, force: bool = False) -> int:
        self._write_suite_meta()
        if self.stop_file.exists():
            self.stop_file.unlink()

        try:
            artifact_text = self.verify_artifact()
        except RuntimeError as exc:
            return self._trigger_systemic_stop(str(exc), code=41)

        staged_prompt = (
            f"{self.suite.user_prompt}\n\n---\n\n{artifact_text}"
            if artifact_text is not None
            else self.suite.user_prompt
        )
        slug_filter = set(only_slugs) if only_slugs else None

        ran_any = False
        consec_fails = 0
        pass_count = 0
        fail_count = 0
        skip_count = 0

        self._log(f"=== abench START suite={self.suite.suite_id} runs={len(self.suite.runs)} ===")
        for idx, spec in enumerate(self.suite.runs, start=1):
            if slug_filter and spec.slug not in slug_filter:
                continue

            out_path = self.out_dir / spec.out_filename
            if spec.pre_filtered_status:
                note = spec.pre_filtered_reason or "Pre-filtered endpoint."
                self._write_report(
                    spec,
                    spec.pre_filtered_status,
                    {"Elapsed Time": "0s", "Note": note},
                    note,
                )
                self._append_jsonl(
                    {
                        "timestamp": utc_now(),
                        "slug": spec.slug,
                        "adapter": spec.adapter,
                        "model": spec.model,
                        "status": spec.pre_filtered_status,
                        "passed": False,
                        "code": int(spec.pre_filtered_status) if spec.pre_filtered_status.isdigit() else 404,
                        "reason": note,
                        "elapsed_sec": 0.0,
                        "content_bytes": 0,
                        "out_file": spec.out_filename,
                    }
                )
                self._log(f"[{idx}/{len(self.suite.runs)}] {spec.pre_filtered_status} (pre-filtered) {spec.slug}")
                continue

            if (
                not force
                and out_path.is_file()
                and "- Status Tag: PASS" in out_path.read_text(encoding="utf-8", errors="replace")
            ):
                self._log(f"[{idx}/{len(self.suite.runs)}] SKIP (already PASS): {spec.out_filename}")
                skip_count += 1
                pass_count += 1
                consec_fails = 0
                self._append_jsonl(
                    {
                        "timestamp": utc_now(),
                        "slug": spec.slug,
                        "adapter": spec.adapter,
                        "model": spec.model,
                        "status": "SKIP",
                        "passed": True,
                        "code": 0,
                        "reason": "already PASS",
                        "elapsed_sec": 0.0,
                        "content_bytes": out_path.stat().st_size,
                        "out_file": spec.out_filename,
                    }
                )
                continue

            if ran_any and self.suite.cooldown_sec > 0:
                self._set_state(
                    {
                        "STATE": "COOLDOWN",
                        "STAGE": "COOLDOWN",
                        "CURRENT": f"[{idx}/{len(self.suite.runs)}] {spec.model}",
                        "COOLDOWN_SEC": self.suite.cooldown_sec,
                        "PASS": pass_count,
                        "FAIL": fail_count,
                        "SKIP": skip_count,
                    }
                )
                self._log(f"Cooling down {self.suite.cooldown_sec}s for RPM hygiene...")
                time.sleep(self.suite.cooldown_sec)
            ran_any = True

            adapter_cls = ADAPTER_REGISTRY.get(spec.adapter)
            if not adapter_cls:
                return self._trigger_systemic_stop(
                    f"Unknown adapter: {spec.adapter}", code=2, model=spec.model, slug=spec.slug
                )
            adapter = adapter_cls()

            def _hb(slug: str, elapsed_s: int, r_chars: int, c_chars: int) -> None:
                self._log(f"[{slug}] STREAMING elapsed={elapsed_s}s reasoning_chars={r_chars} content_chars={c_chars}")
                self._set_state(
                    {
                        "STATE": "STREAMING",
                        "STAGE": "STREAMING",
                        "CURRENT": f"[{idx}/{len(self.suite.runs)}] {spec.model}",
                        "ELAPSED": f"{elapsed_s}s",
                        "REASONING_CHARS": r_chars,
                        "CONTENT_CHARS": c_chars,
                        "PASS": pass_count,
                        "FAIL": fail_count,
                        "SKIP": skip_count,
                    }
                )

            start_iso = utc_now()
            self._set_state(
                {
                    "STATE": "RUNNING",
                    "STAGE": "RUNNING",
                    "CURRENT": f"[{idx}/{len(self.suite.runs)}] {spec.model}",
                    "ELAPSED": "0s",
                    "REASONING_CHARS": 0,
                    "CONTENT_CHARS": 0,
                    "PASS": pass_count,
                    "FAIL": fail_count,
                    "SKIP": skip_count,
                }
            )
            self._log(f"[{idx}/{len(self.suite.runs)}] START {spec.slug} ({spec.adapter} / {spec.model})")

            res = adapter.run(self.suite, spec, staged_prompt, self.work_dir, heartbeat=_hb)
            end_iso = utc_now()

            # Post-run artifact SHA tamper guard
            try:
                self.verify_artifact()
            except RuntimeError as exc:
                return self._trigger_systemic_stop(str(exc), code=41, model=spec.model, slug=spec.slug)

            allow_recovery = bool(
                spec.params.get("allow_turn1_skill_recovery")
                or spec.params.get("strip_turn1_skill_recovery")
            )
            val = validate_result(res, self.suite.validators, allow_turn1_skill_recovery=allow_recovery)

            is_prefiltered_404 = bool(res.extra_meta.get("pre_filtered_404"))
            status_str = "PASS" if val.passed else ("404" if is_prefiltered_404 else "FAIL")
            record = {
                "timestamp": end_iso,
                "slug": spec.slug,
                "adapter": spec.adapter,
                "model": spec.model,
                "status": status_str,
                "passed": val.passed,
                "code": val.code,
                "reason": val.reason,
                "elapsed_sec": res.elapsed_sec,
                "finish_reason": res.finish_reason,
                "reasoning_chars": len(res.reasoning),
                "content_bytes": len(val.cleaned_body.encode("utf-8")),
                "usage": res.usage,
                "extra_meta": res.extra_meta,
                "out_file": spec.out_filename,
            }
            self._append_jsonl(record)

            if val.systemic_stop:
                return self._trigger_systemic_stop(val.reason, code=val.code, model=spec.model, slug=spec.slug)

            meta = {
                "Started": start_iso,
                "Finished": end_iso,
                "Elapsed Time": f"{int(res.elapsed_sec)}s",
                "Exit Status": val.code,
                "Finish Reason": res.finish_reason or "n/a",
                "Reasoning Chars": len(res.reasoning),
                "Output Bytes": len(val.cleaned_body.encode("utf-8")),
                "Token Usage": f"`{json.dumps(res.usage)}`" if res.usage else "n/a",
            }
            if val.recovery_note and val.recovery_note != "NO":
                meta["Recovery"] = val.recovery_note
            if res.extra_meta.get("git_diff_stat"):
                meta["Git Diff Stat"] = f"`{res.extra_meta['git_diff_stat'].splitlines()[-1]}`"
            if res.extra_meta.get("tool_calls") is not None:
                meta["Tool Calls"] = res.extra_meta["tool_calls"]

            if val.passed:
                pass_count += 1
                consec_fails = 0
                self._write_report(spec, "PASS", meta, val.cleaned_body)
                self._log(
                    f"[{idx}/{len(self.suite.runs)}] PASS {spec.slug} "
                    f"({int(res.elapsed_sec)}s, {meta['Output Bytes']} B)"
                )
            elif is_prefiltered_404:
                meta["Note"] = val.reason
                self._write_report(spec, "404", meta, val.reason)
                self._log(f"[{idx}/{len(self.suite.runs)}] 404 (pre-filtered) {spec.slug}")
            else:
                fail_count += 1
                consec_fails += 1
                meta["Failure Reason"] = " ".join(val.reason.split())[:240]
                snippet = "\n".join((res.raw_output or res.error or "").splitlines()[-40:])
                self._write_report(spec, "FAIL", meta, snippet)
                self._log(
                    f"[{idx}/{len(self.suite.runs)}] FAIL {spec.slug} "
                    f"({int(res.elapsed_sec)}s, rc={val.code}): {val.reason}"
                )
                notify_telegram_best_effort(
                    f"[abench] FAIL {spec.slug} (rc={val.code}): {val.reason}",
                    suite_id=self.suite.suite_id,
                )
                if consec_fails >= self.suite.max_consec_fails:
                    return self._trigger_systemic_stop(
                        f"{consec_fails} consecutive model failures (MAX_CONSEC_FAILS={self.suite.max_consec_fails})",
                        code=48,
                        model=spec.model,
                        slug=spec.slug,
                    )

        self._set_state(
            {
                "STATE": "COMPLETE",
                "STAGE": "COMPLETE",
                "PASS": pass_count,
                "FAIL": fail_count,
                "SKIP": skip_count,
            }
        )
        notify_telegram_best_effort(
            f"[abench] COMPLETE {self.suite.suite_id}: {pass_count} PASS ({skip_count} cached), {fail_count} FAIL",
            suite_id=self.suite.suite_id,
        )
        self._log(f"=== abench COMPLETE: {pass_count} PASS ({skip_count} cached), {fail_count} FAIL ===")
        return 0
