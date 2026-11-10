import os
import shutil
import sys
import json
import time
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONFIG_DIR = os.path.expanduser("~/.config/atools")
CONFIG_PATH = os.path.join(CONFIG_DIR, "areset.json")
DEFAULT_TIMEZONE = "Europe/Madrid"

# ANSI color codes
C_RESET   = "\033[0m"
C_BOLD    = "\033[1m"
C_DIM     = "\033[2m"
C_GRAY    = "\033[90m"
C_CYAN    = "\033[36m"
C_MAGENTA = "\033[35m"
C_YELLOW  = "\033[33m"
C_GREEN   = "\033[32m"
C_RED     = "\033[1;31m"        # <= 30m
C_ORANGE  = "\033[38;5;208m"    # <= 1h
C_BLUE    = "\033[1;34m"        # <= 2h

def strip_ansi(text: str) -> str:
    return re.sub(r'\x1b\[[0-9;]*m', '', text)

def get_config():
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        default_cfg = {
            "timezone": DEFAULT_TIMEZONE,
            "accounts": []
        }
        save_config(default_cfg)
        return default_cfg
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"timezone": DEFAULT_TIMEZONE, "accounts": []}

def save_config(cfg):
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)

def parse_time_to_epoch(time_str: str, tz_name: str) -> float:
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    time_str = time_str.strip()

    try:
        val = float(time_str)
        if val > 1_000_000_000:
            return val
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(time_str, fmt).replace(tzinfo=tz)
            return dt.timestamp()
        except ValueError:
            pass

    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            parsed = datetime.strptime(time_str, fmt)
            target = now.replace(
                hour=parsed.hour,
                minute=parsed.minute,
                second=0,
                microsecond=0
            )
            return target.timestamp()
        except ValueError:
            pass

    raise ValueError(f"Unable to parse '{time_str}'. Use HH:MM (e.g. 04:48) or YYYY-MM-DD HH:MM.")

def calculate_resets(anchor_epoch: float, interval_hours: float, count: int = 3):
    now = time.time()
    interval_sec = interval_hours * 3600.0

    if interval_sec <= 0:
        return [anchor_epoch] * count

    if now < anchor_epoch:
        first_reset = anchor_epoch
    else:
        elapsed = now - anchor_epoch
        periods = int(elapsed // interval_sec) + 1
        first_reset = anchor_epoch + (periods * interval_sec)

    return [first_reset + (i * interval_sec) for i in range(count)]

def format_epoch(epoch: float, tz_name: str, now_epoch: float, is_next_reset: bool = False) -> str:
    tz = ZoneInfo(tz_name)
    dt = datetime.fromtimestamp(epoch, tz=tz)
    diff = int(epoch - now_epoch)

    if diff < 0:
        rem_str = "past"
        color = C_GRAY
    else:
        hours = diff // 3600
        mins = (diff % 3600) // 60
        secs = diff % 60
        rem_str = f"-{hours}h {mins:02d}m"

        if is_next_reset:
            if diff <= 1800:       # <= 30m
                color = C_RED
            elif diff <= 3600:     # <= 1h
                color = C_ORANGE
            elif diff <= 7200:     # <= 2h
                color = C_GREEN
            elif diff <= 10800:    # <= 3h
                color = C_BLUE
            else:
                color = C_RESET
        else:
            color = C_RESET

    now_dt = datetime.fromtimestamp(now_epoch, tz=tz)
    time_fmt = "%H:%M" if dt.date() == now_dt.date() else "%m-%d %H:%M"
    time_part = dt.strftime(time_fmt)

    cell_raw = f"{time_part} ({rem_str})"
    return f"{color}{cell_raw}{C_RESET}"

def render_table_string() -> str:
    cfg = get_config()
    tz_name = cfg.get("timezone", DEFAULT_TIMEZONE)
    accounts = cfg.get("accounts", [])
    now_epoch = time.time()

    now_dt = datetime.fromtimestamp(now_epoch, tz=ZoneInfo(tz_name))
    tz_abbr = now_dt.strftime("%Z")
    utc_offset = now_dt.strftime("%z")
    header_banner = (
        f"{C_BOLD}Current Time:{C_RESET} {C_YELLOW}{now_dt.strftime('%Y-%m-%d %H:%M:%S')}{C_RESET}\n"
        f"Timezone: {tz_name} ({tz_abbr}, UTC{utc_offset[:3]}:{utc_offset[3:]})\n"
    )

    if not accounts:
        return header_banner + f"\n{C_DIM}No accounts configured. Add one with: areset add{C_RESET}\n"

    headers = ["Provider", "Nickname", "Handle", "Next Reset", "2nd Reset", "3rd Reset"]
    rows = []

    for acc in accounts:
        provider = f"{C_BOLD}{acc.get('provider', 'Unknown')}{C_RESET}"
        nick = f"{C_CYAN}{acc.get('nickname', 'Unknown')}{C_RESET}"
        handle = acc.get("handle") or "-"
        handle_colored = f"{C_MAGENTA}{handle}{C_RESET}" if handle != "-" else f"{C_GRAY}-{C_RESET}"
        interval = float(acc.get("interval_hours", 5.0))
        anchor = float(acc.get("anchor_epoch", now_epoch))

        resets = calculate_resets(anchor, interval, 3)
        r0 = format_epoch(resets[0], tz_name, now_epoch, is_next_reset=True)
        r1 = format_epoch(resets[1], tz_name, now_epoch, is_next_reset=False)
        r2 = format_epoch(resets[2], tz_name, now_epoch, is_next_reset=False)
        rows.append((resets[0], [provider, nick, handle_colored, r0, r1, r2]))

    # Sort rows by upcoming reset proximity (soonest first)
    rows.sort(key=lambda item: item[0])
    rows = [r[1] for r in rows]

    col_widths = [len(h) for h in headers]
    for row in rows:
        for idx, col in enumerate(row):
            col_widths[idx] = max(col_widths[idx], len(strip_ansi(col)))

    def pad(txt: str, width: int) -> str:
        visible_len = len(strip_ansi(txt))
        return txt + (" " * max(0, width - visible_len))

    term_width = shutil.get_terminal_size(fallback=(100, 24)).columns
    total_single_width = sum(col_widths) + 2 * (len(col_widths) - 1)

    w0 = max(len(headers[0]), max((len(strip_ansi(r[0])) for r in rows), default=0))
    w1 = max(len(headers[1]), max((len(strip_ansi(r[1])) for r in rows), default=0))
    w2 = max(len(headers[2]), max((len(strip_ansi(r[2])) for r in rows), default=0))
    w3 = max(len(headers[3]), max((len(strip_ansi(r[3])) for r in rows), default=0))
    w4 = max(len(headers[4]), max((len(strip_ansi(r[4])) for r in rows), default=0))
    w5 = max(len(headers[5]), max((len(strip_ansi(r[5])) for r in rows), default=0))

    w_line1 = w0 + w1 + w2 + 4
    w_line2 = w3 + w4 + w5 + 4

    out = [header_banner]

    if total_single_width <= term_width:
        # Mode 1: Wide Desktop / Full Table
        header_line = "  ".join(f"{C_BOLD}{headers[i]:<{col_widths[i]}}{C_RESET}" for i in range(len(headers)))
        sep_line = f"{C_GRAY}" + "  ".join("-" * w for w in col_widths) + f"{C_RESET}"
        out.append(header_line)
        out.append(sep_line)
        for r in rows:
            out.append("  ".join(pad(r[i], col_widths[i]) for i in range(len(r))))
    elif w_line2 <= term_width and w_line1 <= term_width:
        # Mode 2: Medium Split (>= 75 cols)
        h1 = f"{C_BOLD}{headers[0]:<{w0}}  {headers[1]:<{w1}}  {headers[2]:<{w2}}{C_RESET}"
        h2 = f"{C_BOLD}{headers[3]:<{w3}}  {headers[4]:<{w4}}  {headers[5]:<{w5}}{C_RESET}"
        sep_w = min(term_width, max(w_line1, w_line2))
        sep_line = f"{C_GRAY}" + ("-" * sep_w) + f"{C_RESET}"
        out.append(h1)
        out.append(h2)
        out.append(sep_line)
        for idx, r in enumerate(rows):
            if idx > 0:
                out.append("")
            r1 = f"{pad(r[0], w0)}  {pad(r[1], w1)}  {pad(r[2], w2)}"
            r2 = f"{pad(r[3], w3)}  {pad(r[4], w4)}  {pad(r[5], w5)}"
            out.append(r1)
            out.append(r2)
    else:
        # Mode 3: Super Narrow Phone Mode (< 75 cols, 1 line per reset)
        sep_w = min(term_width, 45)
        sep_line = f"{C_GRAY}" + ("-" * sep_w) + f"{C_RESET}"
        out.append(sep_line)
        for idx, r in enumerate(rows):
            if idx > 0:
                out.append(f"{C_GRAY}" + ("." * min(term_width, 35)) + f"{C_RESET}")
            out.append(f"{r[0]}  {r[1]}  {r[2]}")
            out.append(f"  {C_BOLD}1st:{C_RESET} {r[3]}")
            out.append(f"  {C_BOLD}2nd:{C_RESET} {r[4]}")
            out.append(f"  {C_BOLD}3rd:{C_RESET} {r[5]}")

    return "\n".join(out) + "\n"

def print_table():
    print(render_table_string())

def live_watch():
    # Hide cursor, print inline without hijacking terminal viewport
    sys.stdout.write("\033[?25l")
    sys.stdout.flush()
    prev_lines = 0
    try:
        while True:
            table_text = render_table_string()
            if prev_lines > 0:
                # Rewind cursor up by exact line count and clear from there down
                sys.stdout.write(f"\033[{prev_lines}A\033[J")
            sys.stdout.write(table_text)
            sys.stdout.flush()
            # Calculate line count for rewind on next tick
            prev_lines = table_text.count("\n")
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        # Restore cursor
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()


def cmd_edit(nickname, provider=None, handle=None, reset_time_str=None, interval_hours=None, new_nickname=None):
    cfg = get_config()
    tz_name = cfg.get("timezone", DEFAULT_TIMEZONE)
    target = None
    for acc in cfg.get("accounts", []):
        if acc.get("nickname", "").lower() == nickname.lower():
            target = acc
            break

    if not target:
        print(f"Error: Account '{nickname}' not found.", file=sys.stderr)
        sys.exit(1)

    changes = []
    if provider is not None:
        target["provider"] = provider
        changes.append(f"provider -> {provider}")
    if handle is not None:
        clean_handle = handle.strip() if handle.strip() else "-"
        target["handle"] = clean_handle
        changes.append(f"handle -> {clean_handle}")
    if reset_time_str is not None:
        anchor_epoch = parse_time_to_epoch(reset_time_str, tz_name)
        target["anchor_epoch"] = anchor_epoch
        changes.append(f"reset anchor -> {reset_time_str}")
    if interval_hours is not None:
        target["interval_hours"] = float(interval_hours)
        changes.append(f"interval -> {interval_hours}h")
    if new_nickname is not None:
        target["nickname"] = new_nickname
        changes.append(f"nickname -> {new_nickname}")

    if not changes:
        print(f"No changes specified for '{nickname}'. Use -i, -r, -u, -p, or --rename.")
        return

    save_config(cfg)
    print(f"✓ Updated '{nickname}': {', '.join(changes)}")

def cmd_add(provider, nickname, handle, reset_time_str, interval_hours):
    cfg = get_config()
    tz_name = cfg.get("timezone", DEFAULT_TIMEZONE)
    anchor_epoch = parse_time_to_epoch(reset_time_str, tz_name)
    clean_handle = handle.strip() if handle else "-"

    existing = False
    for acc in cfg["accounts"]:
        if acc["nickname"].lower() == nickname.lower():
            acc["provider"] = provider
            acc["handle"] = clean_handle
            acc["anchor_epoch"] = anchor_epoch
            acc["interval_hours"] = float(interval_hours)
            existing = True
            break

    if not existing:
        cfg["accounts"].append({
            "provider": provider,
            "nickname": nickname,
            "handle": clean_handle,
            "anchor_epoch": anchor_epoch,
            "interval_hours": float(interval_hours)
        })

    save_config(cfg)
    print(f"✓ Saved '{nickname}' [{clean_handle}] ({provider}): anchor {reset_time_str}, interval {interval_hours}h")

def cmd_set_timezone(new_tz):
    try:
        ZoneInfo(new_tz)
    except ZoneInfoNotFoundError:
        print(f"Error: Unknown timezone '{new_tz}'. Please use an IANA name like 'Europe/Madrid', 'America/New_York', 'UTC'.")
        sys.exit(1)

    cfg = get_config()
    cfg["timezone"] = new_tz
    save_config(cfg)
    print(f"✓ Default timezone updated to: {new_tz}")

def cmd_remove(nickname):
    cfg = get_config()
    orig_len = len(cfg["accounts"])
    cfg["accounts"] = [a for a in cfg["accounts"] if a["nickname"].lower() != nickname.lower()]
    if len(cfg["accounts"]) < orig_len:
        save_config(cfg)
        print(f"✓ Removed account '{nickname}'")
    else:
        print(f"Account '{nickname}' not found.")
