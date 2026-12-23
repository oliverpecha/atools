#!/usr/bin/env bash
# Fast-path terminal paste ingestion (sourced by src/bash/abash.sh)
# shellcheck shell=bash

_abash_paste_usage() {
  cat << 'EOF'
Usage: abash paste [-n|--no-wait] [--timeout <sec>] [label]

Captures a pasted script via bracketed paste mode (triggers immediately on paste end,
or Ctrl-D / EOF on pipes), drops it atomically into Sync/ for the bot worker, and
prints the resulting *_OK.txt / *_FAIL.txt (or guard log) directly to stdout.
EOF
}

_abash_paste_capture() {
  local out_file="$1"
  local label="$2"
  local max_bytes="${ABASH_PASTE_MAX_BYTES:-65536}"
  python3 -c '
import os, re, signal, sys, termios, tty
from datetime import datetime, timezone

out_file, label, max_bytes = sys.argv[1], sys.argv[2], int(sys.argv[3])
BP_ENABLE, BP_DISABLE = b"\x1b[?2004h", b"\x1b[?2004l"
BP_START, BP_END = b"\x1b[200~", b"\x1b[201~"

def read_payload() -> bytes:
    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        data = sys.stdin.buffer.read(max_bytes + 1)
        if len(data) > max_bytes:
            sys.stderr.write(f"[abash paste] Payload exceeds {max_bytes} bytes; use standard Syncthing file drop.\n")
            sys.exit(2)
        if BP_START in data and BP_END in data:
            s = data.find(BP_START) + len(BP_START)
            e = data.find(BP_END, s)
            data = data[s:e]
        return data

    old = termios.tcgetattr(fd)
    def restore(*_a):
        try:
            os.write(sys.stderr.fileno(), BP_DISABLE)
        except OSError:
            pass
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except Exception:
            pass
    def on_sig(_sig, _frm):
        restore()
        sys.stderr.write("\n[abash paste] Aborted.\n")
        sys.exit(130)

    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)
    buf = bytearray()
    in_bp = False
    try:
        tty.setraw(fd)
        os.write(sys.stderr.fileno(), BP_ENABLE)
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf.extend(chunk)
            if not in_bp and BP_START in buf:
                in_bp = True
            if in_bp:
                end_idx = buf.find(BP_END)
                if end_idx != -1:
                    start_idx = buf.find(BP_START)
                    raw = bytes(buf[start_idx + len(BP_START):end_idx])
                    if len(raw) > max_bytes:
                        restore()
                        sys.stderr.write(f"\n[abash paste] Payload exceeds {max_bytes} bytes; use standard Syncthing file drop.\n")
                        sys.exit(2)
                    return raw
            else:
                if b"\x03" in chunk:
                    restore()
                    sys.stderr.write("\n[abash paste] Aborted.\n")
                    sys.exit(130)
                if b"\x04" in buf:
                    return bytes(buf[:buf.find(b"\x04")])
            if len(buf) > max_bytes + 64:
                restore()
                sys.stderr.write(f"\n[abash paste] Payload exceeds {max_bytes} bytes; use standard Syncthing file drop.\n")
                sys.exit(2)
        return bytes(buf)
    finally:
        restore()

raw = read_payload()
text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
lines = text.split("\n")
while lines and not lines[0].strip():
    lines.pop(0)
if lines and lines[0].strip() in ("bash", "sh"):
    lines.pop(0)
while lines and not lines[-1].strip():
    lines.pop()
if lines and lines[-1].strip().lower() == "use code with caution.":
    lines.pop()
while lines and not lines[-1].strip():
    lines.pop()

cleaned = "\n".join(lines).strip()
if not cleaned:
    sys.stderr.write("[abash paste] Empty input; aborted.\n")
    sys.exit(1)
cleaned += "\n"

ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
m_play = re.search(r"▶\s+([A-Za-z0-9_.-]+\.sh)", cleaned)
m_out = re.search(r"(?m)^\s*OUT=[\"\x27]?([^\"\x27\n]+)[\"\x27]?", cleaned)
out_path = m_out.group(1).strip() if m_out else ""

if m_play:
    fname = m_play.group(1)
elif out_path:
    stem = os.path.splitext(os.path.basename(out_path))[0]
    fname = f"{stem}.sh"
else:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("_") or "paste"
    fname = f"{ts}_{slug}.sh"

if not (re.match(r"^[0-9]+T[0-9]+Z_.+\.sh$", fname) or fname.startswith("gemini-code-")):
    fname = f"{ts}_{fname}"

with open(out_file, "w", encoding="utf-8") as fh:
    fh.write(cleaned)

print(f"{fname}\t{out_path}")
' "$out_file" "$label" "$max_bytes"
}

cmd_paste() {
  local no_wait=0 timeout_s="${ABASH_PASTE_TIMEOUT:-300}" label=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -n|--no-wait) no_wait=1; shift ;;
      --timeout) timeout_s="${2:-300}"; shift 2 ;;
      -h|--help) _abash_paste_usage; return 0 ;;
      --) shift; break ;;
      -*) echo "abash paste: unknown option '$1'" >&2; return 2 ;;
      *) label="$1"; shift ;;
    esac
  done

  [ -t 0 ] && printf '%s\n' "📋 Paste script (runs automatically on paste end; Ctrl-D to finish, Ctrl-C to abort):" >&2

  local tmp_cap meta fname out_path is_detach=0
  tmp_cap=$(mktemp "${TMPDIR:-/tmp}/.abash_paste_cap.XXXXXX")
  trap 'rm -f "${tmp_cap:-}"' RETURN

  local cap_rc=0
  meta=$(_abash_paste_capture "$tmp_cap" "$label") || cap_rc=$?
  if [ "$cap_rc" -ne 0 ]; then
    return "$cap_rc"
  fi
  IFS=$'\t' read -r fname out_path <<< "$meta"
  parse_detach_directive "$tmp_cap" >/dev/null 2>&1 && is_detach=1

  mkdir -p "$SYNC_DIR"
  local prev_lines=0
  [ -f "$LOG_INDEX" ] && prev_lines=$(wc -l < "$LOG_INDEX" 2>/dev/null || echo 0)

  local dest="$SYNC_DIR/$fname"
  local drop_user="${ABASH_RUN_USER:-bot}"
  if [ "$(_abash_effective_uid)" -eq 0 ] && _abash_should_drop_to_bot "$drop_user"; then
    runuser -u "$drop_user" -- sh -c 's=$(mktemp "$1/.abash_paste.XXXXXX") && cat > "$s" && chmod 0664 "$s" && mv -f "$s" "$2"' _ "$SYNC_DIR" "$dest" < "$tmp_cap"
  else
    local stage
    stage=$(mktemp "$SYNC_DIR/.abash_paste.XXXXXX")
    cat "$tmp_cap" > "$stage"
    chmod 0664 "$stage"
    mv -f "$stage" "$dest"
  fi
  rm -f "$tmp_cap"

  if [ "$no_wait" -eq 1 ] || [ "$is_detach" -eq 1 ]; then
    printf '[abash paste] Dropped %s (%s)\n' "$fname" "$([ "$is_detach" -eq 1 ] && echo detached || echo no-wait)" >&2
    return 0
  fi

  [ "$(get_state)" = "STOPPED" ] && printf '[abash paste] Warning: abash engine is STOPPED; waiting for %s\n' "$fname" >&2

  local stem="${fname%.sh}" detached_wait=0 sha="" status="" waited=0
  local active_sha="" streamed=0
  local max_ticks=$(( timeout_s * 33 ))
  trap 'detached_wait=1' INT
  while [ "$waited" -lt "$max_ticks" ] && [ "$detached_wait" -eq 0 ]; do
    if [ -f "$LOG_INDEX" ]; then
      local match
      match=$(tail -n "+$((prev_lines + 1))" "$LOG_INDEX" 2>/dev/null | awk -F'\t' -v f="$fname" -v p="${stem}." '$4 == f || index($4, p) == 1 { line=$0 } END { if (line) print line }')
      if [ -n "$match" ]; then
        sha=$(printf '%s' "$match" | cut -f1)
        status=$(printf '%s' "$match" | cut -f3)
        break
      fi
    fi
    if [ "$streamed" -eq 0 ] && [ "$waited" -ge 2 ] && [ -f "$ACTIVE_FILE" ]; then
      local act_line=""
      IFS= read -r act_line < "$ACTIVE_FILE" 2>/dev/null || true
      case "$act_line" in
        "${fname} "*|"${stem}."*)
          if [[ "$act_line" =~ ID:[[:space:]]*([0-9a-f]{7}) ]]; then
            active_sha="${BASH_REMATCH[1]}"
          fi
          ;;
      esac
      if [ -n "$active_sha" ] && [ -f "$OUTPUT_DIR/$active_sha.log" ]; then
        streamed=1
        stream_run_from_start "$active_sha" 1 || true
        if [ -f "$ACTIVE_FILE" ] && grep -q "ID: $active_sha " "$ACTIVE_FILE" 2>/dev/null; then
          detached_wait=1
          break
        fi
        if [ -f "$LOG_INDEX" ]; then
          local done_match
          done_match=$(awk -F'\t' -v id="$active_sha" '$1 == id { line=$0 } END { if (line) print line }' "$LOG_INDEX" 2>/dev/null || true)
          if [ -n "$done_match" ]; then
            sha=$(printf '%s' "$done_match" | cut -f1)
            status=$(printf '%s' "$done_match" | cut -f3)
            break
          fi
        fi
      fi
    fi
    sleep 0.03
    waited=$((waited + 1))
  done
  trap - INT

  if [ "$detached_wait" -eq 1 ]; then
    printf '\n[abash paste] Detached from wait (job continues running in background).\n' >&2
    return 0
  fi
  if [ -z "$sha" ]; then
    printf '[abash paste] Timed out waiting for %s after %ss.\n' "$fname" "$timeout_s" >&2
    return 124
  fi
  if [ "$status" = "DETACHED" ]; then
    printf '[abash paste] Detached job started (ID: %s).\n' "$sha" >&2
    return 0
  fi

  if [ "$streamed" -eq 0 ]; then
    local to_print=""
    if [ -n "$out_path" ]; then
      if [ -f "${out_path%.txt}_${status}.txt" ]; then
        to_print="${out_path%.txt}_${status}.txt"
      elif [ -f "$out_path" ]; then
        to_print="$out_path"
      fi
    fi
    if [ -z "$to_print" ] && [ -f "$SCRIPT_OUTPUT_DIR/${stem}_${status}.txt" ]; then
      to_print="$SCRIPT_OUTPUT_DIR/${stem}_${status}.txt"
    fi
    if [ -z "$to_print" ] && [ -f "$OUTPUT_DIR/$sha.log" ]; then
      to_print="$OUTPUT_DIR/$sha.log"
    fi
    [ -n "$to_print" ] && cat "$to_print"
  fi
  [ "$status" = "OK" ] && return 0 || return 1
}
