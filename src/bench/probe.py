"""Fast preflight and optional lightweight ping probe for abench suites."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from .adapters import ADAPTER_REGISTRY, is_known_nvidia_404
from .schema import RunSpec, SuiteConfig, sha256_file

PING_PROMPT = "Compute (17*23)+(41*19). Reply with ONLY the final integer."
PING_EXPECTED = "1170"


def run_probe(
    suite: SuiteConfig,
    only_slugs: Optional[Iterable[str]] = None,
    live_ping: bool = False,
) -> Tuple[int, List[str]]:
    """Run SHA verification, adapter preflight, 404 checks, and optional live ping."""
    lines: List[str] = []
    had_error = False

    if suite.artifact:
        ap = Path(suite.artifact.path)
        if not ap.exists():
            lines.append(f"[FAIL] artifact missing: {ap}")
            had_error = True
        elif suite.artifact.expected_sha256:
            got = sha256_file(ap)
            if got != suite.artifact.expected_sha256:
                lines.append(f"[FAIL] artifact SHA mismatch: got={got} expected={suite.artifact.expected_sha256}")
                had_error = True
            else:
                lines.append(f"[OK] artifact SHA verified: {ap.name} ({got[:12]}...)")
        else:
            lines.append(f"[OK] artifact present: {ap}")

    slug_filter = set(only_slugs) if only_slugs else None
    if slug_filter:
        known = {r.slug for r in suite.runs}
        unknown = sorted(slug_filter - known)
        if unknown:
            return 1, [f"[FAIL] unknown --only slug(s): {', '.join(unknown)} (available: {', '.join(sorted(known))})"]
    probe_work = Path(suite.work_dir) / "probe"
    if live_ping:
        probe_work.mkdir(parents=True, exist_ok=True)
    probe_suite = replace(
        suite,
        system_prompt="Answer concisely with zero tool calls.",
        user_prompt=PING_PROMPT,
        artifact=None,
    )

    for spec in suite.runs:
        if slug_filter and spec.slug not in slug_filter:
            continue
        if spec.pre_filtered_status or is_known_nvidia_404(spec.model):
            lines.append(f"[404] {spec.slug} ({spec.adapter} / {spec.model}): known endpoint 404 (skipped)")
            continue
        cls = ADAPTER_REGISTRY.get(spec.adapter)
        if not cls:
            lines.append(f"[FAIL] {spec.slug}: unknown adapter '{spec.adapter}'")
            had_error = True
            continue
        adapter = cls()
        ok, msg = adapter.preflight(spec)
        if not ok:
            lines.append(f"[WARN] {spec.slug} ({spec.adapter}): {msg}")
            had_error = True
            continue
        if not live_ping:
            lines.append(f"[OK] {spec.slug} ({spec.adapter} / {spec.model}): {msg}")
            continue

        ping_params = dict(spec.params)
        ping_params["max_tokens"] = min(int(ping_params.get("max_tokens", 4096)), 4096)
        ping_params["sock_timeout_sec"] = min(int(ping_params.get("sock_timeout_sec", 120)), 120)
        ping_spec = RunSpec(
            slug=f"probe-{spec.slug}",
            adapter=spec.adapter,
            model=spec.model,
            out_filename=f"probe_{spec.slug}.md",
            mode=spec.mode,
            timeout_sec=min(spec.timeout_sec, 120),
            params=ping_params,
        )
        res = adapter.run(probe_suite, ping_spec, PING_PROMPT, probe_work)
        cleaned_out = (res.content or "").replace(",", "")
        matched = PING_EXPECTED in cleaned_out
        if res.ok and matched:
            lines.append(
                f"[PING OK] {spec.slug} ({spec.adapter} / {spec.model}): "
                f"{res.elapsed_sec}s finish={res.finish_reason or 'n/a'} reasoning_chars={len(res.reasoning)}"
            )
        else:
            had_error = True
            err_hint = res.error or f"expected '{PING_EXPECTED}', got {(res.content or '').strip()[:80]!r}"
            lines.append(f"[PING FAIL] {spec.slug} ({spec.adapter} / {spec.model}): rc={res.exit_code} {err_hint}")

    return (1 if had_error else 0), lines
