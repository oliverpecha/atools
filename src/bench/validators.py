"""Output sanitization, error classification, and systemic vs per-model validation."""
from __future__ import annotations

import importlib
import importlib.util
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .schema import AdapterResult, ValidatorConfig

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_AROUTER_INFO_PREFIX = "\u2139\ufe0f  [arouter]"
_LOAD_SKILL_MARKER = "\u25b8 load_skill"


@dataclass
class ValidationOutcome:
    passed: bool
    systemic_stop: bool
    code: int
    reason: str
    cleaned_body: str
    recovery_note: str = "NO"


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _load_custom_hook(hook_spec: str) -> Callable[..., Any]:
    target, func_name = hook_spec.rsplit(":", 1)
    target = target.strip()
    func_name = func_name.strip()
    p = Path(target)
    if target.endswith(".py") or p.is_file():
        spec = importlib.util.spec_from_file_location("abench_custom_hook", str(p))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load custom hook module from {p}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    fn = getattr(mod, func_name, None)
    if not callable(fn):
        raise RuntimeError(f"Custom hook '{hook_spec}' is not callable")
    return fn


def validate_result(
    res: AdapterResult,
    cfg: ValidatorConfig,
    allow_turn1_skill_recovery: bool = False,
) -> ValidationOutcome:
    clean_raw = strip_ansi(res.raw_output or res.content or "")
    err_text = strip_ansi(res.error or "")
    combined_low = (clean_raw + "\n" + err_text).lower()

    # 1. Systemic guard: unexpected Goose auto-compaction loop (rc=42)
    if cfg.forbid_auto_compact and (
        "exceeded auto-compact threshold" in combined_low
        or "compacting the conversation" in combined_low
    ):
        return ValidationOutcome(
            passed=False,
            systemic_stop=True,
            code=42,
            reason="Unexpected auto-compaction triggered",
            cleaned_body="",
        )

    # 2. Hard context window overflow (model-specific, deterministic skip: rc=46)
    if "context length exceeded" in combined_low or "maximum context length" in combined_low:
        return ValidationOutcome(
            passed=False,
            systemic_stop=False,
            code=46,
            reason="CONTEXT_OVERFLOW: Context length exceeded (tokenizer overflow)",
            cleaned_body="",
        )

    # 3. Adapter/HTTP failure (detect 404 catalog drift explicitly)
    if not res.ok:
        http_status = res.extra_meta.get("http_status")
        is_404 = (
            res.exit_code == 404
            or http_status == 404
            or "http 404" in combined_low
            or bool(res.extra_meta.get("pre_filtered_404"))
        )
        code = 404 if is_404 else (res.exit_code or 1)
        return ValidationOutcome(
            passed=False,
            systemic_stop=False,
            code=code,
            reason=res.error or f"Adapter failed (rc={code})",
            cleaned_body="",
        )

    # 4. Strip arouter status banner lines
    body_source = strip_ansi(res.content) if res.content else clean_raw
    lines = [
        ln
        for ln in body_source.splitlines()
        if not ln.lstrip().startswith(_AROUTER_INFO_PREFIX)
        and not ln.lstrip().startswith("[arouter]")
    ]
    joined = "\n".join(lines)
    joined_low = joined.lower()
    recovery_note = "NO"

    # 5. Detect Goose load_skill / max-turns abort (rc=44)
    if "maximum number of actions i can do without user input" in combined_low:
        return ValidationOutcome(
            passed=False,
            systemic_stop=False,
            code=44,
            reason="Model invoked tool/load_skill and hit max-turns limit",
            cleaned_body="",
        )

    has_skill = (_LOAD_SKILL_MARKER in joined) or ("# loaded skill:" in joined_low)
    if has_skill and cfg.forbid_tool_abort:
        if not allow_turn1_skill_recovery:
            return ValidationOutcome(
                passed=False,
                systemic_stop=False,
                code=44,
                reason="Model invoked load_skill in zero-tool run",
                cleaned_body="",
            )
        skill_end = 0
        for idx, ln in enumerate(lines):
            if _LOAD_SKILL_MARKER in ln or "skill '" in ln.lower() or "# loaded skill:" in ln.lower():
                skill_end = max(skill_end, idx + 1)
        audit_start: Optional[int] = None
        marker_pats = cfg.require_any_patterns or [r"VERDICT|NOT READY|READY"]
        for idx in range(skill_end, len(lines)):
            if any(re.search(pat, lines[idx], re.IGNORECASE) for pat in marker_pats):
                if idx > skill_end and lines[idx - 1].lstrip().startswith(("#", "**")):
                    audit_start = max(skill_end, idx - 1)
                else:
                    audit_start = idx
                break
        if audit_start is None:
            return ValidationOutcome(
                passed=False,
                systemic_stop=False,
                code=44,
                reason="Model invoked load_skill and emitted no recoverable Turn-2 response",
                cleaned_body="",
            )
        lines = lines[audit_start:]
        recovery_note = "YES (Turn-1 load_skill stripped)"

    body = "\n".join(lines).strip()
    if body:
        body += "\n"
    body_bytes = len(body.encode("utf-8"))

    # 6. Output-token exhaustion / truncation check (rc=43)
    if res.finish_reason == "length" or body_bytes < cfg.min_bytes:
        exhausted = res.finish_reason == "length" or "output-token limit" in combined_low
        msg = (
            f"Output-token limit exhausted ({body_bytes} B visible, finish_reason={res.finish_reason or 'n/a'})"
            if exhausted
            else f"Captured output under {cfg.min_bytes} bytes ({body_bytes} B)"
        )
        return ValidationOutcome(
            passed=False,
            systemic_stop=False,
            code=43,
            reason=msg,
            cleaned_body=body,
            recovery_note=recovery_note,
        )

    # 7. Required regex checks (rc=45)
    if cfg.require_any_patterns and not any(
        re.search(pat, body, re.IGNORECASE) for pat in cfg.require_any_patterns
    ):
        return ValidationOutcome(
            passed=False,
            systemic_stop=False,
            code=45,
            reason=f"Output missing required marker (any of {cfg.require_any_patterns})",
            cleaned_body=body,
            recovery_note=recovery_note,
        )

    for pat in cfg.require_all_patterns:
        if not re.search(pat, body, re.IGNORECASE):
            return ValidationOutcome(
                passed=False,
                systemic_stop=False,
                code=45,
                reason=f"Output missing required marker: {pat}",
                cleaned_body=body,
                recovery_note=recovery_note,
            )

    # 8. Optional custom Python hook validator (rc=47 on failure)
    if cfg.custom_python_hook:
        try:
            fn = _load_custom_hook(cfg.custom_python_hook)
            hook_ret = fn(res, body, cfg)
        except Exception as exc:
            return ValidationOutcome(
                passed=False,
                systemic_stop=False,
                code=47,
                reason=f"Custom validator hook error ({cfg.custom_python_hook}): {exc}",
                cleaned_body=body,
                recovery_note=recovery_note,
            )
        if isinstance(hook_ret, ValidationOutcome):
            return hook_ret
        if isinstance(hook_ret, tuple) and len(hook_ret) == 2:
            ok_flag, hook_msg = bool(hook_ret[0]), str(hook_ret[1])
            if not ok_flag:
                return ValidationOutcome(
                    passed=False,
                    systemic_stop=False,
                    code=47,
                    reason=hook_msg or "Custom validator hook rejected output",
                    cleaned_body=body,
                    recovery_note=recovery_note,
                )
        elif not bool(hook_ret):
            return ValidationOutcome(
                passed=False,
                systemic_stop=False,
                code=47,
                reason=f"Custom validator hook rejected output ({cfg.custom_python_hook})",
                cleaned_body=body,
                recovery_note=recovery_note,
            )

    return ValidationOutcome(
        passed=True,
        systemic_stop=False,
        code=0,
        reason="OK",
        cleaned_body=body,
        recovery_note=recovery_note,
    )
