#!/usr/bin/env bash
set -euo pipefail

resolve_env_file() {
    if [[ -n "${ATOOLS_ENV_FILE:-}" ]]; then
        printf '%s\n' "$ATOOLS_ENV_FILE"
        return 0
    fi
    local uid_env="${ATOOLS_ETC_ENV_DIR:-/etc/atools}/uid-${EUID}.env"
    if [[ -f "$uid_env" && -r "$uid_env" ]]; then
        printf '%s\n' "$uid_env"
        return 0
    fi
    if [[ -n "${HOME:-}" && -f "${HOME}/.env" && -r "${HOME}/.env" ]]; then
        printf '%s\n' "${HOME}/.env"
        return 0
    fi
    printf '%s\n' "/root/.env"
}

resolve_grok_bin() {
    if [[ -n "${ATOOLS_GROK_BIN:-}" ]]; then
        if [[ "$ATOOLS_GROK_BIN" == */* || "$ATOOLS_GROK_BIN" == .* ]]; then
            if [[ -x "$ATOOLS_GROK_BIN" && ! -d "$ATOOLS_GROK_BIN" ]]; then
                printf '%s\n' "$ATOOLS_GROK_BIN"
                return 0
            fi
        else
            local found
            found="$(command -v "$ATOOLS_GROK_BIN" 2>/dev/null || true)"
            if [[ -n "$found" && -x "$found" ]]; then
                printf '%s\n' "$found"
                return 0
            fi
        fi
        echo "🚨 [ERROR] Explicit ATOOLS_GROK_BIN not found or not executable: $ATOOLS_GROK_BIN" >&2
        return 127
    fi

    local grok_home="${GROK_HOME:-${HOME:-/root}/.grok}"
    if [[ -x "$grok_home/bin/agent-host" && ! -d "$grok_home/bin/agent-host" ]]; then
        printf '%s\n' "$grok_home/bin/agent-host"
        return 0
    fi

    local path_grok
    path_grok="$(command -v grok 2>/dev/null || true)"
    if [[ -n "$path_grok" && -x "$path_grok" ]]; then
        printf '%s\n' "$path_grok"
        return 0
    fi

    echo "🚨 [ERROR] Grok CLI not found (checked ATOOLS_GROK_BIN, $grok_home/bin/agent-host, and 'grok' on PATH)." >&2
    echo "   Install/login via: grok login --device-code (or set XAI_API_KEY)." >&2
    return 127
}

load_xai_key_from_env_file() {
    if [[ -n "${XAI_API_KEY:-}" ]]; then
        return 0
    fi
    local env_file
    env_file="$(resolve_env_file)"
    if [[ ! -f "$env_file" || ! -r "$env_file" ]]; then
        return 0
    fi
    local line key val
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line#"${line%%[![:space:]]*}"}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        line="${line#export }"
        if [[ "$line" == XAI_API_KEY=* ]]; then
            val="${line#XAI_API_KEY=}"
            val="${val#"${val%%[![:space:]]*}"}"
            val="${val%"${val##*[![:space:]]}"}"
            val="${val#\"}"; val="${val%\"}"
            val="${val#\'}"; val="${val%\'}"
            if [[ -n "$val" ]]; then
                export XAI_API_KEY="$val"
                return 0
            fi
        fi
    done < "$env_file"
}

check_grok_auth() {
    local bin="$1"
    if [[ "${ATOOLS_SKIP_GROK_AUTH_PREFLIGHT:-0}" == "1" ]]; then
        return 0
    fi
    if [[ -n "${XAI_API_KEY:-}" ]]; then
        return 0
    fi
    local out="" rc=0
    set +e
    out="$(timeout 2 "$bin" whoami 2>&1)"
    rc=$?
    set -e
    # Strip ANSI escape codes
    local clean
    clean="$(printf '%s' "$out" | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g')"
    local low
    low="$(printf '%s' "$clean" | tr '[:upper:]' '[:lower:]')"
    if [[ "$rc" -ne 0 ]] || [[ -z "${low//[[:space:]]/}" ]] || [[ "$low" == *"not logged in"* ]] || [[ "$low" == *"not authenticated"* ]] || [[ "$low" == *"not signed in"* ]]; then
        echo "🚨 [ERROR] Grok CLI not authenticated (${clean:-rc=$rc})." >&2
        echo "   Run 'grok login --device-code' or set XAI_API_KEY in $(resolve_env_file)." >&2
        return 1
    fi
    return 0
}

GROK_BIN="$(resolve_grok_bin)" || exit $?
load_xai_key_from_env_file
check_grok_auth "$GROK_BIN" || exit $?

RAW_MODEL="${1:-default}"
shift || true

case "$(printf '%s' "$RAW_MODEL" | tr '[:upper:]' '[:lower:]')" in
    ""|auto) MODEL="default" ;;
    cursor-grok-4.6-medium) MODEL="grok-4.7" ;;
    *) MODEL="$RAW_MODEL" ;;
esac

PIPED_INPUT=""
if [[ ! -t 0 ]]; then
    PIPED_INPUT=$(cat)
fi

PROMPT="$*"
if [[ -n "$PIPED_INPUT" ]]; then
    if [[ -n "$PROMPT" ]]; then
        PROMPT="${PROMPT}

Context / Piped Input:
${PIPED_INPUT}"
    else
        PROMPT="$PIPED_INPUT"
    fi
fi

GROK_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GROK_TG_RULES="${GROK_SH_DIR}/grok.telegram.rules"
if [[ ! -r "$GROK_TG_RULES" ]]; then
    echo "🚨 [ERROR] Missing Grok Telegram attach rules: $GROK_TG_RULES" >&2
    exit 78
fi
GROK_TG_RULES_TEXT="$(<"$GROK_TG_RULES")"
GROK_TG_RULES_TEXT="${GROK_TG_RULES_TEXT%"${GROK_TG_RULES_TEXT##*[![:space:]]}"}"
if [[ "$GROK_TG_RULES_TEXT" != *".tg_attach"* ]]; then
    echo "🚨 [ERROR] Grok Telegram attach rules have no .tg_attach contract: $GROK_TG_RULES" >&2
    exit 78
fi

CMD=("$GROK_BIN" "--no-auto-update" "--rules" "$GROK_TG_RULES_TEXT")

# Headless -p is reserved for single-shot (handled below), an explicit output
# format, worktree/headless/bypass batch runners, or a genuinely non-TTY run.
# ATOOLS_DETACHED=1 inside a live tmux PTY stays interactive so arouter attach
# and fleet approval overlays still work, unless a batch-runner flag forces -p.
# Permission mode is chosen AFTER this so worktree workers can default to
# bypassPermissions without changing interactive / proof-suite `auto`.
HEADLESS=0
if [[ -n "${ATOOLS_GROK_OUTPUT_FORMAT:-}" ]]; then
    HEADLESS=1
elif [[ "${ATOOLS_WORKTREE_MODE:-0}" == "1" ]]; then
    HEADLESS=1
elif [[ "${ATOOLS_HEADLESS:-0}" == "1" ]]; then
    HEADLESS=1
elif [[ "${ATOOLS_GROK_PERMISSION_MODE:-}" == "bypassPermissions" ]]; then
    HEADLESS=1
elif [[ "${ATOOLS_DETACHED:-0}" == "1" ]]; then
    if [[ -n "${TMUX:-}" && -t 0 ]]; then
        HEADLESS=0
    else
        HEADLESS=1
    fi
fi

if [[ "${ATOOLS_GROK_ALWAYS_APPROVE:-0}" == "1" ]]; then
    CMD+=("--always-approve")
else
    GROK_PERM_MODE="auto"
    GROK_WORKTREE_DENY=0
    if [[ -n "${ATOOLS_GROK_PERMISSION_MODE:-}" ]]; then
        GROK_PERM_MODE="$ATOOLS_GROK_PERMISSION_MODE"
    elif [[ "${ATOOLS_WORKTREE_MODE:-0}" == "1" ]]; then
        GROK_PERM_MODE="bypassPermissions"
        GROK_WORKTREE_DENY=1
    fi
    CMD+=("--permission-mode" "$GROK_PERM_MODE")
    if [[ "$GROK_WORKTREE_DENY" == "1" ]]; then
        CMD+=("--deny" "Bash(rm -rf /)")
        CMD+=("--deny" "Bash(git commit *--no-verify*)")
        CMD+=("--deny" "Bash(git commit *-n *)")
        CMD+=("--deny" "Bash(git commit *-n)")
    fi
fi
CMD+=("--model" "$MODEL")

if [[ -n "${ATOOLS_THINKING:-}" ]]; then
    case "$(printf '%s' "$ATOOLS_THINKING" | tr '[:upper:]' '[:lower:]')" in
        none|minimal|low|medium|high|xhigh|max)
            CMD+=("--reasoning-effort" "$(printf '%s' "$ATOOLS_THINKING" | tr '[:upper:]' '[:lower:]')")
            ;;
    esac
fi

RAW_TURNS="${ATOOLS_MAX_ACTIONS:-${ATOOLS_MAX_TURNS:-}}"
RESOLVED_MAX_TURNS=""
if [[ -n "$RAW_TURNS" ]]; then
    RAW_TURNS_LOW="$(printf '%s' "$RAW_TURNS" | tr '[:upper:]' '[:lower:]')"
    if [[ "$RAW_TURNS_LOW" == "0" || "$RAW_TURNS_LOW" == "unlimited" ]]; then
        RESOLVED_MAX_TURNS=""
    elif [[ "$RAW_TURNS" =~ ^[1-9][0-9]{0,8}$ ]]; then
        RESOLVED_MAX_TURNS="$((10#$RAW_TURNS))"
    else
        echo "🚨 [ERROR] Invalid ATOOLS_MAX_TURNS/ATOOLS_MAX_ACTIONS value: '$RAW_TURNS'" >&2
        exit 65
    fi
fi

if [[ "${ATOOLS_SINGLE_SHOT:-0}" == "1" ]]; then
    if [[ -z "$PROMPT" ]]; then
        echo "🚨 [ERROR] Grok single-shot mode requires a non-empty prompt." >&2
        exit 64
    fi
    CMD+=("--no-memory" "--tools" "" "--max-turns" "1")
    if [[ -n "${ATOOLS_GROK_OUTPUT_FORMAT:-}" ]]; then
        CMD+=("--output-format" "${ATOOLS_GROK_OUTPUT_FORMAT}")
    fi
    exec "${CMD[@]}" -p "$PROMPT" </dev/null
fi

if [[ -n "$RESOLVED_MAX_TURNS" ]]; then
    CMD+=("--max-turns" "$RESOLVED_MAX_TURNS")
fi

if [[ "$HEADLESS" == "1" ]]; then
    if [[ -z "$PROMPT" ]]; then
        echo "🚨 [ERROR] Grok detached mode requires a non-empty prompt." >&2
        exit 64
    fi
    if [[ -n "${ATOOLS_GROK_OUTPUT_FORMAT:-}" ]]; then
        CMD+=("--output-format" "${ATOOLS_GROK_OUTPUT_FORMAT}")
    fi
    exec "${CMD[@]}" -p "$PROMPT" </dev/null
fi

if [[ -n "$PROMPT" ]]; then
    exec "${CMD[@]}" "$PROMPT"
else
    exec "${CMD[@]}"
fi
