import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

CONFIG_PATH = Path(os.environ.get("ATOOLS_CONFIG", Path.home() / ".atools" / "arouter" / "config.json"))

DEFAULT_ENGINES: Dict[str, Dict[str, str]] = {
    "cursor": {
        "smart": "grok-4.7-xhigh-fast",
        "balanced": "cursor-grok-4.6-medium",
        "cheap": "auto",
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
            # Schema migration: convert flat config to scoped engines
            if "engines" not in data:
                cursor_tiers = {
                    "smart": data.get("smart", DEFAULT_ENGINES["cursor"]["smart"]),
                    "balanced": data.get("balanced", DEFAULT_ENGINES["cursor"]["balanced"]),
                    "cheap": data.get("cheap", DEFAULT_ENGINES["cursor"]["cheap"]),
                }
                data["engines"] = {
                    "cursor": cursor_tiers,
                    "goose": DEFAULT_ENGINES["goose"],
                }
                data.setdefault("default_engine", "goose")
            return data
    except Exception:
        return {"engines": DEFAULT_ENGINES, "default_engine": "goose"}


def load_tier_config(engine: Optional[str] = None) -> Dict[str, str]:
    cfg = load_config()
    engines = cfg.get("engines", {})
    eng = engine or cfg.get("default_engine", "goose")
    return dict(engines.get(eng, DEFAULT_ENGINES.get(eng, DEFAULT_ENGINES["cursor"])))


def save_config(cfg: Dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def save_tier_config(tier_cfg: Dict[str, str], engine: Optional[str] = None) -> None:
    cfg = load_config()
    engines = cfg.setdefault("engines", {})
    eng = engine or cfg.get("default_engine", "goose")
    engines[eng] = dict(tier_cfg)
    save_config(cfg)


def resolve_tier_model(tier: str, engine: str = "cursor") -> str:
    cfg = load_config()
    engines = cfg.get("engines", {})
    eng_cfg = engines.get(engine) or DEFAULT_ENGINES.get(engine, {})
    if tier in eng_cfg:
        return str(eng_cfg[tier])
    return str(DEFAULT_ENGINES.get(engine, {}).get(tier, tier))


def configure_interactive(engine: Optional[str] = None) -> None:
    cfg = load_config()
    engines = cfg.setdefault("engines", DEFAULT_ENGINES)
    available = ["cursor", "goose"]

    if not engine:
        print()
        print("⚙️  Arouter Configuration Setup")
        print(f"Available engines: {', '.join(available)}")
        while True:
            try:
                choice = input(f"Which engine do you want to configure? [{available[0]}]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nAborted.")
                sys.exit(0)
            if not choice:
                engine = available[0]
                break
            if choice in available:
                engine = choice
                break
            print(f"Invalid engine '{choice}'. Choose from: {', '.join(available)}")

    eng_data = engines.setdefault(engine, DEFAULT_ENGINES.get(engine, {"smart": "auto", "balanced": "auto", "cheap": "auto"}))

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
    print(f"\n✅ Configuration saved to {CONFIG_PATH} for engine '{engine}'.\n")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "resolve":
        t = args[1] if len(args) > 1 else "cheap"
        e = args[2] if len(args) > 2 else "cursor"
        print(resolve_tier_model(t, e))
    elif args and args[0] == "config":
        eng = args[1] if len(args) > 1 and args[1] != "" else None
        configure_interactive(eng)
