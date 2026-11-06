#!/usr/bin/env bash
set -euo pipefail
export GOOSE_TELEMETRY=false

if ! command -v goose >/dev/null 2>&1; then
    echo "🚨 [ERROR] 'goose' CLI not found in PATH." >&2
    exit 127
fi

if [[ -z "${GOOGLE_API_KEY:-}" ]]; then
    if [[ -n "${GEMINI_API_KEY:-}" ]]; then
        export GOOGLE_API_KEY="$GEMINI_API_KEY"
    elif [[ -f "$HOME/.env" ]]; then
        ENV_VAL=$(grep -E '^[[:space:]]*GOOGLE_API_KEY=' "$HOME/.env" | head -n 1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//')
        if [[ -z "$ENV_VAL" ]]; then
            ENV_VAL=$(grep -E '^[[:space:]]*GEMINI_API_KEY=' "$HOME/.env" | head -n 1 | cut -d= -f2- | sed -e 's/^["\x27]//' -e 's/["\x27]$//')
        fi
        export GOOGLE_API_KEY="$ENV_VAL"
    fi
fi

RAW_MODEL="${1:-default}"
shift || true

case "$RAW_MODEL" in
    cheap|balanced|auto|default) MODEL="gemini-3.8-flash" ;;
    smart)                      MODEL="gemini-3.8-pro" ;;
    *)                          MODEL="$RAW_MODEL" ;;
esac

PIPED_INPUT=""
if [[ ! -t 0 ]]; then
    PIPED_INPUT=$(cat)
fi

if [[ $# -gt 0 ]]; then
    PROMPT="$*"
    if [[ -n "$PIPED_INPUT" ]]; then
        PROMPT="${PROMPT}

Context / Piped Input:
${PIPED_INPUT}"
    fi
else
    PROMPT="$PIPED_INPUT"
fi

TURN_FLAGS=()
if [[ -n "${ATOOLS_MAX_ACTIONS:-}" ]]; then
    TURN_FLAGS+=(--max-turns "$ATOOLS_MAX_ACTIONS")
elif [[ -n "${ATOOLS_MAX_TURNS:-}" ]]; then
    TURN_FLAGS+=(--max-turns "$ATOOLS_MAX_TURNS")
fi

MAX_TURNS="${ATOOLS_MAX_TURNS:-25}"
exec goose run --provider google --model "$MODEL" --max-turns "$MAX_TURNS" --text "$PROMPT"
