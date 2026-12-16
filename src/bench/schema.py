"""Data models, schema validation, and manifest loader for abench suites."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_MODES = frozenset({"single-shot", "agentic-readonly", "agentic-workspace"})
VALID_ATTACH_MODES = frozenset({"inline", "workspace_copy", "path_ref"})


@dataclass
class ArtifactSpec:
    path: str
    expected_sha256: Optional[str] = None
    attach_mode: str = "inline"  # inline | workspace_copy | path_ref


@dataclass
class ValidatorConfig:
    min_bytes: int = 500
    forbid_auto_compact: bool = True
    forbid_tool_abort: bool = True
    require_any_patterns: List[str] = field(default_factory=list)
    require_all_patterns: List[str] = field(default_factory=list)
    custom_python_hook: Optional[str] = None


@dataclass
class RunSpec:
    slug: str
    adapter: str  # arouter_goose | litellm | direct_openai_sse | grok_cli | cursor_cli (compat) | custom
    model: str
    out_filename: str
    mode: str = "single-shot"  # single-shot | agentic-readonly | agentic-workspace
    thinking_note: str = ""
    timeout_sec: int = 10800
    params: Dict[str, Any] = field(default_factory=dict)
    pre_filtered_status: Optional[str] = None
    pre_filtered_reason: Optional[str] = None
    input_cost_per_1m: Optional[float] = None
    output_cost_per_1m: Optional[float] = None


@dataclass
class SuiteConfig:
    suite_id: str
    title: str
    output_dir: str
    work_dir: str
    system_prompt: str
    user_prompt: str
    artifact: Optional[ArtifactSpec] = None
    cooldown_sec: int = 30
    max_consec_fails: int = 3
    validators: ValidatorConfig = field(default_factory=ValidatorConfig)
    runs: List[RunSpec] = field(default_factory=list)
    manifest_path: Optional[str] = None


@dataclass
class AdapterResult:
    ok: bool
    exit_code: int
    elapsed_sec: float
    raw_output: str
    content: str
    reasoning: str = ""
    finish_reason: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=dict)
    extra_meta: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_validator_dict(raw: Dict[str, Any]) -> ValidatorConfig:
    data = dict(raw or {})
    any_pats = list(data.pop("require_any_patterns", None) or [])
    if "require_any_regex" in data:
        any_pats.extend(data.pop("require_any_regex") or [])
    all_pats = list(data.pop("require_all_patterns", None) or [])
    if "require_all_regex" in data:
        all_pats.extend(data.pop("require_all_regex") or [])
    return ValidatorConfig(
        min_bytes=int(data.get("min_bytes", 500)),
        forbid_auto_compact=bool(data.get("forbid_auto_compact", True)),
        forbid_tool_abort=bool(data.get("forbid_tool_abort", True)),
        require_any_patterns=[str(p) for p in any_pats],
        require_all_patterns=[str(p) for p in all_pats],
        custom_python_hook=data.get("custom_python_hook"),
    )


def validate_suite_schema(suite: SuiteConfig) -> List[str]:
    """Return a list of structural/schema validation errors (empty if valid)."""
    errors: List[str] = []
    if not suite.suite_id or not re.fullmatch(r"[A-Za-z0-9._-]+", suite.suite_id):
        errors.append(f"Invalid suite_id '{suite.suite_id}': must match [A-Za-z0-9._-]+")
    if not suite.output_dir:
        errors.append("Missing required field: output_dir")
    if not suite.user_prompt or not suite.user_prompt.strip():
        errors.append("Missing required field: user_prompt")
    if suite.cooldown_sec < 0:
        errors.append(f"cooldown_sec must be >= 0 (got {suite.cooldown_sec})")
    if suite.max_consec_fails < 1:
        errors.append(f"max_consec_fails must be >= 1 (got {suite.max_consec_fails})")
    if suite.artifact and suite.artifact.attach_mode not in VALID_ATTACH_MODES:
        errors.append(
            f"Invalid artifact.attach_mode '{suite.artifact.attach_mode}' "
            f"(allowed: {sorted(VALID_ATTACH_MODES)})"
        )
    for pat in suite.validators.require_any_patterns + suite.validators.require_all_patterns:
        try:
            re.compile(pat)
        except re.error as exc:
            errors.append(f"Invalid validator regex {pat!r}: {exc}")
    if suite.validators.custom_python_hook and ":" not in suite.validators.custom_python_hook:
        errors.append(
            f"Invalid custom_python_hook '{suite.validators.custom_python_hook}': "
            "expected 'module.path:callable' or '/path/to/file.py:callable'"
        )
    if not suite.runs:
        errors.append("Suite must define at least one run in 'runs'")
    seen_slugs = set()
    for idx, r in enumerate(suite.runs, start=1):
        if not r.slug or not re.fullmatch(r"[A-Za-z0-9._-]+", r.slug):
            errors.append(f"Run #{idx}: invalid slug '{r.slug}'")
        elif r.slug in seen_slugs:
            errors.append(f"Duplicate run slug: '{r.slug}'")
        seen_slugs.add(r.slug)
        if r.mode not in VALID_MODES:
            errors.append(f"Run '{r.slug}': invalid mode '{r.mode}' (allowed: {sorted(VALID_MODES)})")
        if not r.model:
            errors.append(f"Run '{r.slug}': missing model")
        if not r.out_filename:
            errors.append(f"Run '{r.slug}': missing out_filename")
        if r.timeout_sec <= 0:
            errors.append(f"Run '{r.slug}': timeout_sec must be > 0")
    return errors


def load_manifest(path: Path) -> SuiteConfig:
    raw_text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(raw_text)
    else:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "PyYAML is required to load .yaml suites (pip install pyyaml, or use .json manifests)."
            ) from exc
        data = yaml.safe_load(raw_text)

    if not isinstance(data, dict):
        raise ValueError(f"Suite manifest must be a mapping: {path}")
    for req_key in ("suite_id", "output_dir", "user_prompt"):
        if req_key not in data or data[req_key] is None:
            raise ValueError(f"Suite manifest missing required key '{req_key}': {path}")

    art_data = data.get("artifact")
    artifact = ArtifactSpec(**art_data) if isinstance(art_data, dict) else None
    validators = _normalize_validator_dict(data.get("validators") or {})

    runs: List[RunSpec] = []
    for item in data.get("runs") or []:
        if not isinstance(item, dict):
            raise ValueError(f"Each entry in 'runs' must be a mapping: {item!r}")
        runs.append(RunSpec(**item))

    suite = SuiteConfig(
        suite_id=str(data["suite_id"]),
        title=str(data.get("title") or data["suite_id"]),
        output_dir=str(data["output_dir"]),
        work_dir=str(data.get("work_dir") or f"/tmp/abench-{data['suite_id']}"),
        system_prompt=str(data.get("system_prompt") or ""),
        user_prompt=str(data["user_prompt"]),
        artifact=artifact,
        cooldown_sec=int(data.get("cooldown_sec", 30)),
        max_consec_fails=int(data.get("max_consec_fails", 3)),
        validators=validators,
        runs=runs,
        manifest_path=str(path.resolve()),
    )
    return suite
