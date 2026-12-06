"""Single central pricing lookup and turn-by-turn cache/ROI presentation backed by Goose catalog & sessions.db."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_GOOSE_CATALOG = Path("/root/.local/share/goose/model_catalog/models_dev_api.json")
DEFAULT_GOOSE_DB = Path("/root/.local/share/goose/sessions/sessions.db")
FLEX_PROVIDERS = {"google_flex", "gemini_flex"}


def split_model_spec(model_spec: str) -> Tuple[str, str]:
    raw = (model_spec or "").strip()
    if ":" in raw:
        prov, mod = raw.split(":", 1)
        return prov.strip().lower(), mod.strip()
    return "", raw


def is_flex_provider(provider: str, model_id: str = "") -> bool:
    p = (provider or "").strip().lower()
    return p in FLEX_PROVIDERS or p.startswith("gemini_flex") or model_id.endswith("-flex")


def lookup_goose_rate(
    provider: str,
    model_id: str,
    catalog_path: Path = DEFAULT_GOOSE_CATALOG,
) -> Optional[Dict[str, Any]]:
    """Read live per-1M rates directly from Goose ETag-cached models_dev_api.json (apply 0.5x for Flex)."""
    if not catalog_path.is_file():
        return None
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(catalog, dict):
        return None

    flex = is_flex_provider(provider, model_id)
    clean_model = model_id[:-5] if model_id.endswith("-flex") else model_id
    prov_norm = "google" if provider in FLEX_PROVIDERS else provider.replace("_proxy", "")

    candidates: List[Dict[str, Any]] = []
    if prov_norm in catalog and isinstance(catalog[prov_norm], dict):
        models_map = catalog[prov_norm].get("models") or {}
        if clean_model in models_map:
            candidates.append(models_map[clean_model])
    if not candidates:
        short_tail = clean_model.split("/")[-1]
        for v_obj in catalog.values():
            if not isinstance(v_obj, dict):
                continue
            models_map = v_obj.get("models") or {}
            if clean_model in models_map:
                candidates.append(models_map[clean_model])
                break
            if short_tail in models_map:
                candidates.append(models_map[short_tail])
                break

    if not candidates:
        return None

    cost = candidates[0].get("cost") or {}
    if "input" not in cost and "output" not in cost:
        return None

    mult = 0.5 if flex else 1.0
    std_in = float(cost.get("input") or 0.0)
    std_out = float(cost.get("output") or 0.0)
    std_cache = float(cost.get("cache_read") if cost.get("cache_read") is not None else std_in)
    return {
        "model": clean_model,
        "is_flex": flex,
        "multiplier": mult,
        "prompt": round(std_in * mult, 6),
        "completion": round(std_out * mult, 6),
        "cache_read": round(std_cache * mult, 6),
        "std_prompt": std_in,
        "std_completion": std_out,
        "std_cache_read": std_cache,
    }


def format_pricing_header(model_spec: str, catalog_path: Path = DEFAULT_GOOSE_CATALOG) -> str:
    prov, mod = split_model_spec(model_spec)
    if prov.startswith("nvidia"):
        return "$0.00/M [NVIDIA NIM free tier]"
    rate = lookup_goose_rate(prov, mod, catalog_path=catalog_path)
    if not rate:
        return "catalog-unlisted"
    tag = " [50% Flex]" if rate["is_flex"] else ""
    return f"${rate['prompt']:g}/M in, ${rate['cache_read']:g}/M cache, ${rate['completion']:g}/M out{tag}"


def analyze_goose_session(
    session_id: str,
    model_spec: str = "",
    db_path: Path = DEFAULT_GOOSE_DB,
    catalog_path: Path = DEFAULT_GOOSE_CATALOG,
) -> Optional[Dict[str, Any]]:
    """Analyze a Goose session dynamically turn-by-turn using Goose DB + catalog."""
    if not db_path.is_file():
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        srow = con.execute(
            "SELECT id, provider_name, accumulated_input_tokens, accumulated_output_tokens, "
            "accumulated_cache_read_tokens, accumulated_cost, model_config_json "
            "FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if not srow:
            return None
        sid, prov_db, acc_in, acc_out, acc_cache, goose_cost, mcfg_raw = srow
        mcfg = json.loads(mcfg_raw or "{}")
        spec_prov, spec_mod = split_model_spec(model_spec)
        prov = spec_prov or str(prov_db or "")
        mod = spec_mod or str(mcfg.get("model_name") or "")
        flex = is_flex_provider(prov, mod)
        rate = lookup_goose_rate(prov, mod, catalog_path=catalog_path)

        msg_rows = con.execute(
            "SELECT content_json, metadata_json FROM messages WHERE session_id = ? AND role = 'assistant' ORDER BY id ASC",
            (sid,),
        ).fetchall()
    finally:
        con.close()

    turns: List[Dict[str, Any]] = []
    cache_floor_seen: Optional[int] = None
    prev_in = 0
    total_missed_prefix = 0
    actual_usd_sum = 0.0
    sticky_std_usd_sum = 0.0

    for idx, (cj, mj) in enumerate(msg_rows, 1):
        usage = (json.loads(mj or "{}").get("usage") or {})
        inp = int(usage.get("inputTokens") or 0)
        cac = int(usage.get("cacheReadTokens") or 0)
        out = int(usage.get("outputTokens") or 0)
        uncached = max(0, inp - cac)

        if cac > 0 and (cache_floor_seen is None or prev_in < cache_floor_seen):
            cache_floor_seen = max(1, min(prev_in if prev_in > 0 else cac, cac))

        caching_active = cache_floor_seen is not None and prev_in >= cache_floor_seen
        expected_cache = prev_in if (idx > 1 and caching_active) else cac
        missed_prefix = max(0, expected_cache - cac) if (idx > 1 and caching_active) else 0
        total_missed_prefix += missed_prefix

        blocks = json.loads(cj or "[]")
        tools = [
            ((b.get("toolCall") or {}).get("value") or {}).get("name", "")
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "toolRequest"
        ]

        turn_usd = 0.0
        sticky_std_turn_usd = 0.0
        if rate:
            turn_usd = (
                uncached * rate["prompt"] + cac * rate["cache_read"] + out * rate["completion"]
            ) / 1_000_000.0
            sticky_cac = min(inp, expected_cache)
            sticky_unc = max(0, inp - sticky_cac)
            sticky_std_turn_usd = (
                sticky_unc * rate["std_prompt"]
                + sticky_cac * rate["std_cache_read"]
                + out * rate["std_completion"]
            ) / 1_000_000.0
            actual_usd_sum += turn_usd
            sticky_std_usd_sum += sticky_std_turn_usd

        turns.append(
            {
                "turn": idx,
                "input_tokens": inp,
                "cache_read_tokens": cac,
                "uncached_tokens": uncached,
                "output_tokens": out,
                "missed_prefix_tokens": missed_prefix,
                "cache_Drop": missed_prefix > 4096,
                "turn_usd": round(turn_usd, 6),
                "sticky_std_turn_usd": round(sticky_std_turn_usd, 6),
                "tools": tools,
            }
        )
        prev_in = inp

    mult = 0.5 if flex else 1.0
    goose_effective_usd = round(float(goose_cost) * mult, 6) if goose_cost is not None else (round(actual_usd_sum, 6) if rate else None)
    return {
        "session_id": sid,
        "provider": prov,
        "model": mod,
        "is_flex": flex,
        "turns_count": len(turns),
        "input_tokens": int(acc_in or 0),
        "cache_read_tokens": int(acc_cache or 0),
        "output_tokens": int(acc_out or 0),
        "missed_prefix_tokens": total_missed_prefix,
        "goose_raw_cost_usd": round(float(goose_cost), 6) if goose_cost is not None else None,
        "effective_usd": goose_effective_usd,
        "turn_sum_usd": round(actual_usd_sum, 6) if rate else None,
        "sticky_std_counterfactual_usd": round(sticky_std_usd_sum, 6) if rate else None,
        "rate": rate,
        "turns": turns,
    }


def find_recent_session_id(
    since_epoch: float,
    cwd: Optional[str] = None,
    db_path: Path = DEFAULT_GOOSE_DB,
) -> Optional[str]:
    if not db_path.is_file():
        return None
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT id, working_dir, strftime('%s', created_at) FROM sessions ORDER BY rowid DESC LIMIT 15"
        ).fetchall()
        for sid, wdir, c_ep in rows:
            try:
                if c_ep is not None and float(c_ep) < (since_epoch - 5):
                    continue
            except Exception:
                pass
            if cwd and wdir and os.path.realpath(str(wdir)) != os.path.realpath(cwd):
                continue
            return str(sid)
    finally:
        con.close()
    return None


def render_turn_table(report: Dict[str, Any]) -> str:
    turns = report.get("turns") or []
    if not turns:
        return ""
    sid = report["session_id"]
    mod = report["model"]
    tier_lbl = "FLEX 0.5x" if report["is_flex"] else "STANDARD"
    eff = report.get("effective_usd")
    eff_s = f"${eff:.4f}" if eff is not None else "n/a"
    lines = [
        f"📊 [arouter] Session Telemetry: {sid} · {mod} ({tier_lbl}) · Turns: {len(turns)} · Effective: {eff_s}",
        f" {'T':>2} | {'InTok':>8} | {'Cache':>8} | {'Uncached':>8} | {'OutTok':>7} | {'TurnUSD':>8} | {'Status / Tools'}",
        " " + "-" * 78,
    ]
    drops = 0
    for t in turns:
        flag = "⚠️ CACHE_MISS " if t["cache_Drop"] else ""
        if t["cache_Drop"]:
            drops += 1
        tools_s = ",".join(t["tools"])[:32]
        lines.append(
            f" {t['turn']:>2} | {t['input_tokens']:>8,} | {t['cache_read_tokens']:>8,} | "
            f"{t['uncached_tokens']:>8,} | {t['output_tokens']:>7,} | ${t['turn_usd']:>7.4f} | {flag}{tools_s}"
        )
    lines.append(" " + "-" * 78)
    in_t = report["input_tokens"]
    ca_t = report["cache_read_tokens"]
    un_t = max(0, in_t - ca_t)
    ou_t = report["output_tokens"]
    foot = f" Σ  | {in_t:>8,} | {ca_t:>8,} | {un_t:>8,} | {ou_t:>7,} | {eff_s:>8} |"
    if report["is_flex"] and report.get("sticky_std_counterfactual_usd"):
        cf = report["sticky_std_counterfactual_usd"]
        realized = ((cf - (eff or 0.0)) / cf * 100.0) if cf > 0 else 0.0
        verdict = f"{realized:+.1f}% SAVED" if realized >= 0 else f"🚨 {realized:+.1f}% LOSS"
        foot += f" vs Sticky-Std ${cf:.4f} ({verdict}; {drops} cache drops / {report['missed_prefix_tokens']:,} missed tok)"
    lines.append(foot)
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_hdr = sub.add_parser("header")
    p_hdr.add_argument("--model", required=True)
    p_rep = sub.add_parser("report")
    p_rep.add_argument("--session-id", default="")
    p_rep.add_argument("--since-epoch", type=float, default=0.0)
    p_rep.add_argument("--cwd", default="")
    p_rep.add_argument("--model", default="")
    p_rep.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.cmd == "header":
        print(format_pricing_header(args.model))
        return
    if args.cmd == "report":
        sid = args.session_id or find_recent_session_id(args.since_epoch, args.cwd or None)
        if not sid:
            return
        rep = analyze_goose_session(sid, model_spec=args.model)
        if not rep:
            return
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            tbl = render_turn_table(rep)
            if tbl:
                print(tbl)


if __name__ == "__main__":
    main()
