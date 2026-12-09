import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

CONFIG_PATH = Path(os.environ.get("ATOOLS_CONFIG", Path.home() / ".atools" / "arouter" / "config.json"))

DEFAULT_ENGINES: Dict[str, Dict[str, str]] = {
    "grok": {
        "smart": "grok-4.7-xhigh-fast",
        "balanced": "grok-4.7-medium",
        "cheap": "default",
    },
    "cursor": {
        "smart": "grok-4.7-xhigh-fast",
        "balanced": "grok-4.7-medium",
        "cheap": "default",
    },
    "goose": {
        "smart": "gemini-3.8-flash",
        "balanced": "gemini-3.8-flash",
        "cheap": "gemini-3.8-flash",
    },
}

# Canonical tier alias map required by router.cli, router.menu, and router.process
TIER_MAP: Dict[str, str] = {
    "cheap": "cheap",
    "acheap": "cheap",
    "balanced": "balanced",
    "abalanced": "balanced",
    "smart": "smart",
    "asmart": "smart",
    "auto": "auto",
    "aauto": "auto",
}


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.is_file():
        return {"engines": DEFAULT_ENGINES, "default_engine": "goose"}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return {"engines": DEFAULT_ENGINES, "default_engine": "goose"}
            from router.grok_cli import normalize_grok_model

            # Schema migration: convert flat config to scoped engines
            if "engines" not in data:
                grok_tiers = {
                    "smart": normalize_grok_model(data.get("smart", DEFAULT_ENGINES["grok"]["smart"])),
                    "balanced": normalize_grok_model(data.get("balanced", DEFAULT_ENGINES["grok"]["balanced"])),
                    "cheap": normalize_grok_model(data.get("cheap", DEFAULT_ENGINES["grok"]["cheap"])),
                }
                data["engines"] = {
                    "grok": grok_tiers,
                    "cursor": dict(grok_tiers),
                    "goose": dict(DEFAULT_ENGINES["goose"]),
                }
                data.setdefault("default_engine", "goose")
            elif isinstance(data.get("engines"), dict):
                engs = data["engines"]
                if "grok" not in engs:
                    base_cur = engs.get("cursor") if isinstance(engs.get("cursor"), dict) else DEFAULT_ENGINES["grok"]
                    engs["grok"] = {
                        "smart": normalize_grok_model(base_cur.get("smart", DEFAULT_ENGINES["grok"]["smart"])),
                        "balanced": normalize_grok_model(base_cur.get("balanced", DEFAULT_ENGINES["grok"]["balanced"])),
                        "cheap": normalize_grok_model(base_cur.get("cheap", DEFAULT_ENGINES["grok"]["cheap"])),
                    }
            if str(data.get("default_engine") or "").strip().lower() in ("cursor", "cursor-agent"):
                data["default_engine"] = "grok"
            return data
    except Exception:
        return {"engines": DEFAULT_ENGINES, "default_engine": "goose"}


DEFAULT_MODES: Dict[str, Dict[str, str]] = {
    "zero": {
        "label": "🆓 zero mode",
        "tier": "cheap",
        "engine": "goose",
        "model": "nvidia:mistralai/mistral-large-4-1t-a52b",
        "description": "Free NVIDIA Mistral on Goose",
    },
    "pennies": {
        "label": "🪙 pennies mode",
        "tier": "cheap",
        "engine": "grok",
        "model": "default",
        "description": "Grok CLI default low-cost routing",
    },
    "drink": {
        "label": "🥤 drink mode",
        "tier": "balanced",
        "engine": "grok",
        "model": "grok-4.7-medium",
        "description": "Grok 4.7 balanced coding",
    },
    "lunch": {
        "label": "🌮 lunch mode",
        "tier": "smart",
        "engine": "goose",
        "model": "gemini-3.8-flash",
        "description": "Goose Gemini Neon smart reasoning",
    },
    "expert": {
        "label": "🎓 expert mode",
        "tier": "manual",
        "engine": "",
        "model": "",
        "description": "Manual engine & tier selection",
    },
}


def load_modes_config() -> Dict[str, Dict[str, str]]:
    """Return merged mode definitions from arouter config over DEFAULT_MODES."""
    cfg = load_config()
    raw = cfg.get("modes")
    merged: Dict[str, Dict[str, str]] = {k: dict(v) for k, v in DEFAULT_MODES.items()}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                base = dict(merged.get(k, {}))
                base.update({str(sk): str(sv) for sk, sv in v.items() if sv is not None})
                if str(base.get("engine") or "").strip().lower() in ("cursor", "cursor-agent"):
                    from router.grok_cli import normalize_grok_model
                    base["engine"] = "grok"
                    if base.get("model"):
                        base["model"] = normalize_grok_model(base["model"])
                merged[str(k)] = base
    return merged


def load_tier_config(engine: Optional[str] = None) -> Dict[str, str]:
    cfg = load_config()
    engines = cfg.get("engines", {})
    eng = str(engine or cfg.get("default_engine", "goose")).strip().lower()
    if eng in ("cursor", "cursor-agent"):
        eng = "grok"
    return dict(engines.get(eng, DEFAULT_ENGINES.get(eng, DEFAULT_ENGINES["grok"])))


def save_config(cfg: Dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def save_tier_config(tier_cfg: Dict[str, str], engine: Optional[str] = None) -> None:
    cfg = load_config()
    engines = cfg.setdefault("engines", {})
    eng = str(engine or cfg.get("default_engine", "goose")).strip().lower()
    if eng in ("cursor", "cursor-agent"):
        eng = "grok"
    engines[eng] = dict(tier_cfg)
    save_config(cfg)


def supports_auto_tier(engine: str) -> bool:
    eng = str(engine or "").strip().lower()
    if eng in ("cursor", "cursor-agent"):
        eng = "grok"
    return "auto" in DEFAULT_ENGINES.get(eng, {}) or eng == "grok"


def resolve_tier_model(tier: str, engine: str = "grok") -> str:
    cfg = load_config()
    engines = cfg.get("engines", {})
    eng = str(engine or "grok").strip().lower()
    if eng in ("cursor", "cursor-agent"):
        eng = "grok"
    eng_cfg = engines.get(eng) or DEFAULT_ENGINES.get(eng, {})
    if tier == "auto" and not supports_auto_tier(engine) and "auto" not in eng_cfg:
        raise ValueError(f"Engine '{engine}' does not support tier 'auto'. Choose cheap, balanced, or smart.")
    if tier in eng_cfg:
        return str(eng_cfg[tier])
    return str(DEFAULT_ENGINES.get(engine, {}).get(tier, tier))


def resolve_runtime_defaults() -> Dict[str, Any]:
    cfg = load_config()
    return {
        "default_engine": str(cfg.get("default_engine", "goose")),
        "default_tier": str(cfg.get("default_tier", "auto")),
        "default_turns": int(cfg.get("default_turns", 50)),
        "default_timeout": str(cfg.get("default_timeout", "30m")),
    }


def configure_interactive(engine: Optional[str] = None) -> None:
    cfg = load_config()
    engines = cfg.setdefault("engines", DEFAULT_ENGINES)
    available = ["goose", "cursor"]

    curr_eng = str(cfg.get("default_engine", "goose"))
    curr_tier = str(cfg.get("default_tier", "auto"))
    curr_turns = int(cfg.get("default_turns", 25))
    curr_timeout = str(cfg.get("default_timeout", "30m"))

    print()
    print("======================================================================")
    print("  ⚙️  AROUTER GLOBAL DEFAULTS & TIER CONFIGURATION")
    print("======================================================================")
    print(f"  Default Engine   : {curr_eng} (used when -e is omitted)")
    print(f"  Default Tier     : {curr_tier} (used when tier is omitted)")
    print(f"  Default Turns    : {curr_turns} (ATOOLS_MAX_TURNS / GOOSE_MAX_TURNS)")
    print(f"  Default Watchdog : {curr_timeout} (used when -t is omitted)")
    for eng_name in available:
        tmap = engines.get(eng_name, DEFAULT_ENGINES.get(eng_name, {}))
        print(f"  [{eng_name:<6} tiers]   : cheap={tmap.get('cheap','auto')} | balanced={tmap.get('balanced','auto')} | smart={tmap.get('smart','auto')}")
    print("======================================================================")

    if not engine:
        try:
            val_eng = input(f"👉 Default engine ({'/'.join(available)}) [{curr_eng}]: ").strip().lower()
            if val_eng in available:
                curr_eng = val_eng
            cfg["default_engine"] = curr_eng

            allow_auto = supports_auto_tier(curr_eng)
            tier_opts = "auto/cheap/balanced/smart" if allow_auto else "cheap/balanced/smart"
            if not allow_auto and curr_tier == "auto":
                curr_tier = "smart"
            while True:
                val_tier = input(f"👉 Default tier ({tier_opts}) [{curr_tier}]: ").strip().lower()
                if not val_tier:
                    break
                mapped = TIER_MAP.get(val_tier)
                if mapped == "auto" and not allow_auto:
                    print(f"⚠️  Engine '{curr_eng}' does not support 'auto' tier. Choose cheap, balanced, or smart.")
                    continue
                if mapped:
                    curr_tier = mapped
                    break
                print(f"⚠️  Invalid tier '{val_tier}'. Choose from: {tier_opts}")
            cfg["default_tier"] = curr_tier

            val_turns = input(f"👉 Default max turns (1..100) [{curr_turns}]: ").strip()
            if val_turns.isdigit() and 1 <= int(val_turns) <= 100:
                curr_turns = int(val_turns)
            cfg["default_turns"] = curr_turns

            val_timeout = input(f"👉 Default watchdog timeout (e.g. 30m, 1h, off) [{curr_timeout}]: ").strip()
            if val_timeout:
                curr_timeout = val_timeout
            cfg["default_timeout"] = curr_timeout

            choice = input(f"👉 Edit tier models for which engine? (goose / cursor / [n]one) [{curr_eng}]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(0)

        if choice in ("n", "none", "q", "quit"):
            save_config(cfg)
            print(f"\n✅ Global defaults saved to {CONFIG_PATH}.\n")
            return
        engine = choice if choice in available else curr_eng

    eng_data = engines.setdefault(engine, dict(DEFAULT_ENGINES.get(engine, {"smart": "auto", "balanced": "auto", "cheap": "auto"})))

    print(f"\n--- Configuring tier models for engine: [{engine}] ---")
    for tier in ("smart", "balanced", "cheap"):
        curr = eng_data.get(tier, DEFAULT_ENGINES.get(engine, {}).get(tier, "auto"))
        try:
            val = input(f"  {tier} model [{curr}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(0)
        eng_data[tier] = val if val else curr

    save_config(cfg)
    print(f"\n✅ Configuration saved to {CONFIG_PATH} (default_engine={cfg.get('default_engine')}, edited={engine}).\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "resolve":
        t = args[1] if len(args) > 1 else "cheap"
        e = args[2] if len(args) > 2 else "cursor"
        try:
            print(resolve_tier_model(t, e))
        except ValueError as exc:
            sys.stderr.write(f"{exc}\n")
            sys.exit(2)
    elif args and args[0] == "defaults":
        d = resolve_runtime_defaults()
        print(f"{d['default_engine']}|{d['default_tier']}|{d['default_turns']}|{d['default_timeout']}")
    elif args and args[0] == "config":
        eng = args[1] if len(args) > 1 and args[1] != "" else None
        configure_interactive(eng)
