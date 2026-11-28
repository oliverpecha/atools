"""Batch index and machine-readable results.jsonl generator for abench."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .schema import RunSpec, SuiteConfig

_META_LINE_RE = re.compile(r"^- ([^:]+):\s*(.+?)\s*$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")


def parse_report_metadata(report_path: Path) -> Dict[str, str]:
    """Extract `- Key: Value` lines from the `## Metadata` section of a report."""
    meta: Dict[str, str] = {}
    if not report_path.is_file():
        return meta
    in_meta = False
    for raw in report_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line == "## Metadata":
            in_meta = True
            continue
        if in_meta and line.startswith("## "):
            break
        if in_meta:
            m = _META_LINE_RE.match(line)
            if m:
                meta[m.group(1).strip()] = m.group(2).strip()
    return meta


def _parse_usage_field(raw_usage: str) -> Dict[str, Any]:
    s = (raw_usage or "").strip().strip("`")
    if not s or s.lower() == "n/a":
        return {}
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


def _extract_reasoning_tokens(usage: Dict[str, Any]) -> Optional[int]:
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict) and details.get("reasoning_tokens") is not None:
        try:
            return int(details["reasoning_tokens"])
        except (TypeError, ValueError):
            return None
    return None


def _estimate_cost_usd(spec: RunSpec, usage: Dict[str, Any]) -> Optional[float]:
    if spec.input_cost_per_1m is None and spec.output_cost_per_1m is None:
        return None
    prompt_t = usage.get("prompt_tokens")
    comp_t = usage.get("completion_tokens")
    if prompt_t is None and comp_t is None:
        return None
    in_rate = float(spec.input_cost_per_1m or 0.0)
    out_rate = float(spec.output_cost_per_1m or 0.0)
    cost = (int(prompt_t or 0) / 1_000_000.0) * in_rate + (int(comp_t or 0) / 1_000_000.0) * out_rate
    return round(cost, 4)


def _load_latest_jsonl(jsonl_path: Path) -> Dict[str, Dict[str, Any]]:
    latest: Dict[str, Dict[str, Any]] = {}
    if not jsonl_path.is_file():
        return latest
    for raw in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("slug"):
            latest[str(rec["slug"])] = rec
    return latest


def build_suite_index(
    suite: SuiteConfig,
    out_md_path: Optional[Path] = None,
    write_jsonl_path: Optional[Path] = None,
) -> Tuple[str, List[Dict[str, Any]], Optional[Path]]:
    """Scan output_dir reports + results.jsonl and build a Markdown index + summary records."""
    out_dir = Path(suite.output_dir)
    work_dir = Path(suite.work_dir)
    jsonl_map = _load_latest_jsonl(work_dir / "results.jsonl")

    rows: List[Dict[str, Any]] = []
    pass_n = fail_n = pre_n = missing_n = 0

    for spec in suite.runs:
        report_path = out_dir / spec.out_filename
        meta = parse_report_metadata(report_path)
        jrec = jsonl_map.get(spec.slug, {})

        status = meta.get("Status Tag") or (
            "PASS" if jrec.get("passed") is True else ("FAIL" if jrec.get("passed") is False else "MISSING")
        )
        if status == "PASS":
            pass_n += 1
        elif status == "404" or spec.pre_filtered_status:
            if status == "MISSING":
                status = spec.pre_filtered_status or "404"
            pre_n += 1
        elif status == "MISSING":
            missing_n += 1
        else:
            fail_n += 1

        elapsed = meta.get("Elapsed Time") or (
            f"{int(jrec['elapsed_sec'])}s" if jrec.get("elapsed_sec") is not None else "n/a"
        )
        usage = _parse_usage_field(meta.get("Token Usage", "")) or (
            jrec.get("usage") if isinstance(jrec.get("usage"), dict) else {}
        )
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        reasoning_tokens = _extract_reasoning_tokens(usage)
        cost_usd = _estimate_cost_usd(spec, usage)
        out_bytes = meta.get("Output Bytes") or jrec.get("content_bytes") or 0
        reason = meta.get("Failure Reason") or jrec.get("reason") or meta.get("Note") or ""

        row = {
            "slug": spec.slug,
            "adapter": spec.adapter,
            "model": spec.model,
            "mode": spec.mode,
            "status": status,
            "elapsed": elapsed,
            "output_bytes": int(out_bytes) if str(out_bytes).isdigit() else 0,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cost_usd": cost_usd,
            "reason": reason,
            "out_file": spec.out_filename,
            "report_exists": report_path.is_file(),
        }
        rows.append(row)

    lines: List[str] = [
        f"# {suite.title} — Batch Index",
        "",
        f"- Suite ID: `{suite.suite_id}`",
        f"- Generated (UTC): {_utc_now()}",
        f"- Summary: {pass_n} PASS, {fail_n} FAIL, {pre_n} pre-filtered/404, {missing_n} missing",
    ]
    if suite.artifact:
        sha_s = f" (expected SHA-256: `{suite.artifact.expected_sha256}`)" if suite.artifact.expected_sha256 else ""
        lines.append(f"- Target Artifact: `{suite.artifact.path}`{sha_s}")
    lines.extend([
        "",
        "## Run Results",
        "",
        "| # | Slug | Adapter | Model | Status | Elapsed | Output B | Report File |",
        "| :-: | :--- | :--- | :--- | :--- | :---: | :---: | :--- |",
    ])
    for i, r in enumerate(rows, start=1):
        status_disp = r["status"]
        if status_disp == "FAIL" and r["reason"]:
            clean_rsn = " ".join(str(r["reason"]).split()).replace("|", "/")[:80]
            status_disp = f"FAIL ({clean_rsn})"
        lines.append(
            f"| {i} | `{r['slug']}` | `{r['adapter']}` | `{r['model']}` | {status_disp} | "
            f"{r['elapsed']} | {r['output_bytes']} | `{r['out_file']}` |"
        )

    lines.extend([
        "",
        "## Token & Cost Summary",
        "",
        "| Slug | Prompt Tokens | Completion Tokens | Reasoning Tokens | Est. Cost (USD) |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ])
    for r in rows:
        pt = str(r["prompt_tokens"]) if r["prompt_tokens"] is not None else "n/a"
        ct = str(r["completion_tokens"]) if r["completion_tokens"] is not None else "n/a"
        rt = str(r["reasoning_tokens"]) if r["reasoning_tokens"] is not None else "n/a"
        cu = f"${r['cost_usd']:.4f}" if r["cost_usd"] is not None else "n/a"
        lines.append(f"| `{r['slug']}` | {pt} | {ct} | {rt} | {cu} |")
    lines.append("")

    md_text = "\n".join(lines)
    written_md: Optional[Path] = None
    if out_md_path is not None:
        out_md_path.parent.mkdir(parents=True, exist_ok=True)
        out_md_path.write_text(md_text, encoding="utf-8")
        written_md = out_md_path

    if write_jsonl_path is not None:
        write_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with write_jsonl_path.open("w", encoding="utf-8") as jf:
            for r in rows:
                jf.write(json.dumps(r) + "\n")

    return md_text, rows, written_md


def default_index_path(suite: SuiteConfig) -> Path:
    return Path(suite.output_dir) / f"{_utc_stamp()}_{suite.suite_id}_index.md"
