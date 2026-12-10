#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"; export PATH
ROOT_HOME=/root
ATOOLS_ROOT="${ROOT_HOME}/.atools"
DIGEST_DIR="${ATOOLS_ROOT}/arouter/digests"
LOCK_DIR="${ATOOLS_ROOT}/arouter/locks"
RECIPE_DIR="${ROOT_HOME}/.config/goose/recipes"
PODS_ROOT="${ATOOLS_PODS_ROOT:-/var/lib/atools/pods}"
RETRIEVER_ROOT="${ATOOLS_RETRIEVER_ROOT:-/var/lib/atools/retrievers}"
LIBEXEC=/usr/local/libexec/atools
AUTH_LOG_DIR="${ATOOLS_AUTH_LOG_DIR:-/var/log/atools/authoritative}"
GOOSE_SH_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
REPO_DIR="$(cd -P "${GOOSE_SH_DIR}/.." >/dev/null 2>&1 && pwd)"
export PYTHONPATH="${REPO_DIR}/src:${PYTHONPATH:-}"

_atools_storage() {
  if [[ "${ATOOLS_USE_PY:-0}" != "1" ]] && [[ "${ATOOLS_RUST_ALL:-0}" == "1" || "${ATOOLS_RUST_ASESSIONS:-0}" == "1" ]] && [[ -x "${LIBEXEC}/asessions" ]]; then
    "${LIBEXEC}/asessions" internal-storage "$@"
  else
    python3 -m sessions.storage "$@"
  fi
}

_atools_tmux_check() {
  local subcmd="$1"
  if [[ "${ATOOLS_USE_PY:-0}" != "1" ]] && [[ "${ATOOLS_RUST_ALL:-0}" == "1" || "${ATOOLS_RUST_TMUX:-0}" == "1" ]] && [[ -x "${LIBEXEC}/atools-tmux" ]]; then
    "${LIBEXEC}/atools-tmux" "$subcmd"
  else
    local fn="${subcmd//-/_}"
    python3 -c "import sys; from router.engines.pane import ${fn}; sys.exit(0 if ${fn}(sys.stdin.read()) else 1)"
  fi
}

if [[ -f "${ROOT_HOME}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${ROOT_HOME}/.env"
  set +a
fi
if [[ -z "${GOOGLE_API_KEY:-}" && -n "${GEMINI_API_KEY:-}" ]]; then
  export GOOGLE_API_KEY="$GEMINI_API_KEY"
fi
MODEL_DEFAULT="${ATOOLS_MODEL:-gemini-3.8-flash}"
SINGLE_SHOT_MODE=false
[[ "${ATOOLS_SINGLE_SHOT:-0}" == "1" ]] && SINGLE_SHOT_MODE=true || true
if [[ "$SINGLE_SHOT_MODE" == true ]]; then
  MAX_INPUT_BYTES="${ATOOLS_MAX_PIPED_BYTES:-4194304}"
  [[ "$MAX_INPUT_BYTES" =~ ^[1-9][0-9]{0,7}$ ]] && (( 10#$MAX_INPUT_BYTES <= 4194304 )) || { echo "invalid ATOOLS_MAX_PIPED_BYTES (1..4194304)" >&2; exit 65; }
else
  MAX_INPUT_BYTES="${ATOOLS_MAX_PIPED_BYTES:-32768}"
  [[ "$MAX_INPUT_BYTES" =~ ^[1-9][0-9]{0,5}$ ]] && (( 10#$MAX_INPUT_BYTES <= 262144 )) || { echo "invalid ATOOLS_MAX_PIPED_BYTES (1..262144)" >&2; exit 65; }
fi

if [[ "${ATOOLS_TEST_MODE:-0}" == 1 ]]; then
  [[ "$EUID" -eq 0 ]] || { echo "TEST_MODE is root-supervisor only" >&2; exit 77; }
  GOOSE_BIN="${ATOOLS_TEST_GOOSE_BIN:-}"
  [[ -n "$GOOSE_BIN" && -x "$GOOSE_BIN" && "$(stat -c %u "$GOOSE_BIN")" == 0 ]] || { echo "invalid root-owned test Goose executable" >&2; exit 78; }
else
  GOOSE_BIN="$(command -v goose 2>/dev/null || true)"
  [[ -n "$GOOSE_BIN" && -x "$GOOSE_BIN" ]] || { echo "goose not found" >&2; exit 127; }
fi
AROUTER_BIN="$(command -v arouter 2>/dev/null || true)"
AROUTER_REAL=""
[[ -n "$AROUTER_BIN" ]] && AROUTER_REAL="$(readlink -f "$AROUTER_BIN" 2>/dev/null || true)"

SESSION_LABEL="${ATOOLS_SESSION_LABEL:-${ATOOLS_SESSION_NAME:-}}"
if [[ -n "$SESSION_LABEL" ]]; then
  [[ "$SESSION_LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ && "$SESSION_LABEL" != *".."* ]] || { echo "invalid ATOOLS_SESSION_NAME" >&2; exit 64; }
fi
IS_SUBWORKER=false
[[ "$SESSION_LABEL" =~ -[Ll]([2-9]|[1-9][0-9]+)$ ]] && IS_SUBWORKER=true || true
if [[ "${ATOOLS_SUBWORKER_ACTIVE:-0}" == 1 && "$IS_SUBWORKER" == true ]]; then
  echo "nested Runner dispatch rejected (77)" >&2; exit 77
fi

EXECUTION_CLASS="L1"
if [[ "$IS_SUBWORKER" == true || "${ATOOLS_SUBWORKER_ACTIVE:-0}" == "1" ]]; then
  EXECUTION_CLASS="L2"
elif [[ "$SESSION_LABEL" =~ -[Ll]0$ ]]; then
  EXECUTION_CLASS="L0"
fi
export ATOOLS_EXECUTION_CLASS="$EXECUTION_CLASS"

CALLER_COMPACT_THRESHOLD="${GOOSE_AUTO_COMPACT_THRESHOLD:-}"
resolve_role_compact_threshold() {
  if [[ "$SINGLE_SHOT_MODE" == true ]]; then
    if [[ -n "$CALLER_COMPACT_THRESHOLD" && "${ATOOLS_FORCE_SINGLE_SHOT_COMPACT:-0}" == "1" ]]; then
      printf '%s' "$CALLER_COMPACT_THRESHOLD"
    else
      printf '0.0'
    fi
    return
  fi
  if [[ -n "$CALLER_COMPACT_THRESHOLD" ]]; then
    printf '%s' "$CALLER_COMPACT_THRESHOLD"
    return
  fi
  case "$EXECUTION_CLASS" in
    L1) printf '0.50' ;;
    L0|L2|*) printf '0.80' ;;
  esac
}
EFFECTIVE_COMPACT_THRESHOLD="$(resolve_role_compact_threshold)"
export GOOSE_AUTO_COMPACT_THRESHOLD="$EFFECTIVE_COMPACT_THRESHOLD"
if [[ "$SINGLE_SHOT_MODE" == true ]]; then
  export GOOSE_DISABLE_SESSION_NAMING="${GOOSE_DISABLE_SESSION_NAMING:-true}"
fi

if [[ "$IS_SUBWORKER" == true ]]; then
  RAW_TURNS="${ATOOLS_MAX_ACTIONS:-${ATOOLS_MAX_TURNS:-15}}"
  MAX_TURNS_CAP=25
else
  RAW_TURNS="${ATOOLS_MAX_ACTIONS:-${ATOOLS_MAX_TURNS:-50}}"
  MAX_TURNS_CAP=100
fi
RAW_TURNS_LC="${RAW_TURNS,,}"
UNLIMITED_TURNS=false
MAX_TURNS_FLAGS=()
if [[ "$SINGLE_SHOT_MODE" == true ]]; then
  MAX_TURNS_VAL=1
  MAX_TURNS_FLAGS=(--max-turns 1)
elif [[ "$RAW_TURNS_LC" == "0" || "$RAW_TURNS_LC" == "unlimited" ]]; then
  UNLIMITED_TURNS=true
  MAX_TURNS_VAL="unlimited"
else
  [[ "$RAW_TURNS" =~ ^[1-9][0-9]{0,8}$ ]] || { echo "invalid turn budget" >&2; exit 65; }
  (( 10#$RAW_TURNS > MAX_TURNS_CAP )) && MAX_TURNS_VAL=$MAX_TURNS_CAP || MAX_TURNS_VAL=$((10#$RAW_TURNS))
  MAX_TURNS_FLAGS=(--max-turns "$MAX_TURNS_VAL")
fi
RAW_CONC="${ATOOLS_MAX_CONCURRENT_PODS:-3}"
[[ "$RAW_CONC" =~ ^[1-9][0-9]{0,8}$ ]] || { echo "invalid concurrency limit" >&2; exit 66; }
(( 10#$RAW_CONC > 3 )) && MAX_CONCURRENT_PODS=3 || MAX_CONCURRENT_PODS=$((10#$RAW_CONC))
if [[ "${ATOOLS_DRY_RUN_FLAGS:-0}" == 1 ]]; then
  printf 'MAX_TURNS_VAL=%s UNLIMITED_TURNS=%s MAX_TURNS_FLAGS=%s SINGLE_SHOT=%s INSTRUCTIONS_FILE=%s MAX_CONCURRENT_PODS=%s IS_SUBWORKER=%s SESSION_LABEL=%s EXECUTION_CLASS=%s GOOSE_AUTO_COMPACT_THRESHOLD=%s GOOSE_DISABLE_SESSION_NAMING=%s\n' \
    "$MAX_TURNS_VAL" "$UNLIMITED_TURNS" "${MAX_TURNS_FLAGS[*]:-none}" "$SINGLE_SHOT_MODE" "${ATOOLS_INSTRUCTIONS_FILE:-}" "$MAX_CONCURRENT_PODS" "$IS_SUBWORKER" "$SESSION_LABEL" "$EXECUTION_CLASS" "$GOOSE_AUTO_COMPACT_THRESHOLD" "${GOOSE_DISABLE_SESSION_NAMING:-}"
  exit 0
fi

load_recipe() {
  local file="$1" label="$2" turns="$3" exit_code="$4"
  [[ -f "$file" ]] || return 1
  python3 - "$file" "$label" "$turns" "$exit_code" <<'PY'
import re,sys
path,label,turns,code=sys.argv[1:]
active=False; out=[]
for line in open(path,encoding="utf-8"):
    if re.match(r"^instructions:\s*\|",line): active=True; continue
    if active and re.match(r"^[A-Za-z0-9_-]+:",line): break
    if active: out.append(re.sub(r"^  ","",line))
import os
prog=os.environ.get("ATOOLS_PROGRESS_MODE","milestones")
s="".join(out).replace("{{SESSION_LABEL}}",label).replace("{{MAX_TURNS_VAL}}",turns).replace("{{EXIT_CODE}}",code).replace("{{PROGRESS_MODE}}",prog)
sys.stdout.write(s)
PY
}

PIPED_INPUT=""
if [[ ! -t 0 ]]; then
  [[ "$MAX_INPUT_BYTES" =~ ^[0-9]+$ ]] || { echo "invalid ATOOLS_MAX_PIPED_BYTES" >&2; exit 65; }
  RAW_PIPED="$(head -c "$((MAX_INPUT_BYTES+1))")"
  BYTE_COUNT="$(printf '%s' "$RAW_PIPED" | wc -c)"
  if (( BYTE_COUNT > MAX_INPUT_BYTES )); then
    PIPED_INPUT="$(printf '%s' "$RAW_PIPED" | head -c "$MAX_INPUT_BYTES")"$'\n[TRUNCATED: piped input exceeded byte limit]'
  else PIPED_INPUT="$RAW_PIPED"; fi
fi
RAW_MODEL=""; RESUME_FLAGS=()
RESUME_WITH_HISTORY=false; PROMPT_PARTS=()
INSTR_FILE="${ATOOLS_INSTRUCTIONS_FILE:-}"
has_res=false; has_sid=false
while (($#)); do
  case "$1" in
    --single-shot)
      SINGLE_SHOT_MODE=true
      EFFECTIVE_COMPACT_THRESHOLD="$(resolve_role_compact_threshold)"
      export GOOSE_AUTO_COMPACT_THRESHOLD="$EFFECTIVE_COMPACT_THRESHOLD"
      export GOOSE_DISABLE_SESSION_NAMING="${GOOSE_DISABLE_SESSION_NAMING:-true}"
      shift ;;
    --instructions)
      shift
      (($#)) || { echo "missing argument for --instructions" >&2; exit 64; }
      INSTR_FILE="$1"
      shift ;;
    --instructions=*)
      INSTR_FILE="${1#*=}"
      shift ;;
    --resume)
      shift
      if [[ "$has_res" == false ]]; then
        RESUME_FLAGS+=(--resume)
        has_res=true
      fi
      if (($#)) && [[ "$1" == "--session-id" ]]; then
        shift
        if (($#)) && [[ "$1" != --* && "$1" != FILES:* ]]; then
          if [[ "$has_sid" == false ]]; then
            RESUME_FLAGS+=(--session-id "$1")
            has_sid=true
          fi
          shift
        fi
      elif (($#)) && [[ "$1" != --* && "$1" =~ ^[A-Za-z0-9._-]{1,64}$ && "$1" != FILES:* && ! "$1" =~ ^(auto|smart|cheap|balanced|default)$ ]]; then
        if [[ "$has_sid" == false ]]; then
          RESUME_FLAGS+=(--session-id "$1")
          has_sid=true
        fi
        shift
      fi ;;
    --history)
      shift
      RESUME_FLAGS+=(--history) ;;
    --session-id)
      shift
      if [[ "$has_res" == false ]]; then
        RESUME_FLAGS+=(--resume)
        has_res=true
      fi
      if (($#)) && [[ "$1" != --* && "$1" != FILES:* ]]; then
        if [[ "$has_sid" == false ]]; then
          RESUME_FLAGS+=(--session-id "$1")
          has_sid=true
        fi
        shift
      fi ;;
    *) if [[ -z "$RAW_MODEL" ]]; then RAW_MODEL="$1"; else PROMPT_PARTS+=("$1"); fi; shift ;;
  esac
done
MODEL="${RAW_MODEL:-$MODEL_DEFAULT}"
case "$MODEL" in smart|cheap|balanced|auto|default) MODEL="$MODEL_DEFAULT" ;; esac

# Resolve provider (GOOSE_PROVIDER or provider:model prefix) BEFORE validating identifiers
PROVIDER="${GOOSE_PROVIDER:-google}"
if [[ "$MODEL" == *:* ]]; then
  PROVIDER="${MODEL%%:*}"
  MODEL="${MODEL#*:}"
fi
[[ "$PROVIDER" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "invalid provider identifier" >&2; exit 65; }
[[ "$MODEL" =~ ^[A-Za-z0-9._/-]{1,128}$ ]] || { echo "invalid model identifier" >&2; exit 65; }

PROMPT="${PROMPT_PARTS[*]:-}"
if [[ -n "$PIPED_INPUT" ]]; then
  [[ -n "$PROMPT" ]] && PROMPT+=$'\n\nContext / Piped Input:\n'
  PROMPT+="$PIPED_INPUT"
fi
if [[ "$SINGLE_SHOT_MODE" != true ]]; then
  PROMPT_BYTES="$(printf '%s' "$PROMPT" | wc -c)"
  if (( PROMPT_BYTES > 65536 )); then echo "prompt exceeds 65536-byte limit" >&2; exit 65; fi
fi
export GOOSE_PROVIDER="$PROVIDER"
export GOOSE_MODEL="$MODEL"

case "$PROVIDER" in
  google)     CRED_ENV_KEY="GOOGLE_API_KEY";     CRED_ENV_FALLBACKS="GOOGLE_API_KEY,GEMINI_API_KEY" ;;
  nvidia)     CRED_ENV_KEY="NVIDIA_API_KEY";     CRED_ENV_FALLBACKS="NVIDIA_API_KEY,NGC_API_KEY" ;;
  openrouter) CRED_ENV_KEY="OPENROUTER_API_KEY"; CRED_ENV_FALLBACKS="OPENROUTER_API_KEY" ;;
  google_flex|gemini_flex) CRED_ENV_KEY="GOOGLE_API_KEY"; CRED_ENV_FALLBACKS="GOOGLE_API_KEY,GEMINI_API_KEY" ;;
  anthropic)  CRED_ENV_KEY="ANTHROPIC_API_KEY";  CRED_ENV_FALLBACKS="ANTHROPIC_API_KEY" ;;
  openai)     CRED_ENV_KEY="OPENAI_API_KEY";     CRED_ENV_FALLBACKS="OPENAI_API_KEY" ;;
  *)          CRED_ENV_KEY="${PROVIDER^^}_API_KEY"; CRED_ENV_FALLBACKS="$CRED_ENV_KEY" ;;
esac

if [[ -z "${!CRED_ENV_KEY:-}" && -f /root/.env ]]; then
  _LOADED_KEY="$(python3 - /root/.env "$CRED_ENV_FALLBACKS" <<'PY'
import sys
want = [k.strip() for k in sys.argv[2].split(",") if k.strip()]
for raw in open(sys.argv[1], encoding="utf-8", errors="replace"):
    s = raw.strip()
    s = s[7:].lstrip() if s.startswith("export ") else s
    if "=" not in s:
        continue
    k, v = s.split("=", 1)
    if k.strip() in want:
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        print(v)
        break
PY
)"
  if [[ -n "$_LOADED_KEY" ]]; then
    export "${CRED_ENV_KEY}=${_LOADED_KEY}"
  fi
  unset _LOADED_KEY
fi
export GOOSE_DISABLE_KEYRING=1
export GOOSE_CLI_SHOW_THINKING="${GOOSE_CLI_SHOW_THINKING:-1}"
[[ -n "${GOOSE_THINKING_EFFORT:-}" ]] && export GOOSE_THINKING_EFFORT
export GOOSE_MAX_TOKENS="${GOOSE_MAX_TOKENS:-65536}"
GOOSE_WIRE_PROVIDER="$PROVIDER"
_LLM_PROXY_ENABLED="${ATOOLS_LLM_PROXY:-${ATOOLS_NIM_PROXY:-1}}"
_LLM_PROXY_PORT="${LLM_PROXY_PORT:-${NIM_PROXY_PORT:-18432}}"
if [[ "$PROVIDER" == "google_flex" || "$PROVIDER" == "gemini_flex" ]]; then
  MODEL="${MODEL%-flex}"
  PROVIDER="google"
  GOOSE_WIRE_PROVIDER="google"
  export GOOSE_PROVIDER="google"
  export GOOSE_MODEL="$MODEL"
  if [[ "${ATOOLS_TEST_MODE:-0}" != "1" ]]; then
    if ! (exec 3<>/dev/tcp/127.0.0.1/"${_LLM_PROXY_PORT}") 2>/dev/null; then
      echo "google_flex requires active atools-llm-proxy on 127.0.0.1:${_LLM_PROXY_PORT}; failing closed to prevent un-discounted billing" >&2
      exit 78
    fi
    _FLEX_EFF="${ATOOLS_THINKING:-${GOOSE_THINKING_EFFORT:-}}"
    _FLEX_EFF="${_FLEX_EFF,,}"
    [[ "$_FLEX_EFF" == "off" ]] && _FLEX_EFF="none"
    if [[ -n "$_FLEX_EFF" && "$_FLEX_EFF" =~ ^(none|minimal|low|medium|high|xhigh|max)$ ]]; then
      export GOOGLE_HOST="http://127.0.0.1:${_LLM_PROXY_PORT}/google_flex/effort/${_FLEX_EFF}"
    else
      export GOOGLE_HOST="http://127.0.0.1:${_LLM_PROXY_PORT}/google_flex"
    fi
  fi
elif [[ "${ATOOLS_TEST_MODE:-0}" != "1" && "${_LLM_PROXY_ENABLED}" != "0" ]]; then
  _PROXY_CFG="/root/.config/goose/custom_providers/${PROVIDER}_proxy.json"
  if [[ -f "${_PROXY_CFG}" ]] && (exec 3<>/dev/tcp/127.0.0.1/"${_LLM_PROXY_PORT}") 2>/dev/null; then
    _EFF_RAW="${ATOOLS_THINKING:-${GOOSE_THINKING_EFFORT:-}}"
    _EFF_NORM="${_EFF_RAW,,}"
    [[ "${_EFF_NORM}" == "off" ]] && _EFF_NORM="none"
    if [[ -n "${_EFF_NORM}" && "${_EFF_NORM}" =~ ^(none|minimal|low|medium|high|xhigh|max)$ ]]; then
      _EFF_NAME="${PROVIDER}_proxy_${_EFF_NORM}"
      _EFF_CFG="/root/.config/goose/custom_providers/${_EFF_NAME}.json"
      python3 - "${_PROXY_CFG}" "${_EFF_CFG}" "${_EFF_NAME}" "http://127.0.0.1:${_LLM_PROXY_PORT}/${PROVIDER}/effort/${_EFF_NORM}/v1" <<'PYEOF'
import json, os, sys
src_p, dst_p, name, base_url = sys.argv[1:5]
data = json.loads(open(src_p, encoding="utf-8").read())
data["name"] = name
data["base_url"] = base_url
data["display_name"] = f"{data.get('display_name', name)} [{name.rsplit('_', 1)[-1]}]"
tmp = f"{dst_p}.tmp.{os.getpid()}"
with open(tmp, "w", encoding="utf-8") as fp:
    json.dump(data, fp, indent=2)
    fp.write("\n")
os.replace(tmp, dst_p)
PYEOF
      GOOSE_WIRE_PROVIDER="${_EFF_NAME}"
      export GOOSE_PROVIDER="${_EFF_NAME}"
    else
      GOOSE_WIRE_PROVIDER="${PROVIDER}_proxy"
      export GOOSE_PROVIDER="${PROVIDER}_proxy"
    fi
  fi
fi

# True single-shot mode: 1-turn, tool-free full-context pass (standalone or -L2).
if [[ "$SINGLE_SHOT_MODE" == true ]]; then
  EFFECTIVE_COMPACT_THRESHOLD="$(resolve_role_compact_threshold)"
  export GOOSE_AUTO_COMPACT_THRESHOLD="$EFFECTIVE_COMPACT_THRESHOLD"
  export GOOSE_DISABLE_SESSION_NAMING="${GOOSE_DISABLE_SESSION_NAMING:-true}"
  if [[ "${ATOOLS_TEST_MODE:-0}" == "1" && -n "${ATOOLS_TEST_GOOSE_BIN:-}" ]]; then
    [[ -x "$ATOOLS_TEST_GOOSE_BIN" && -O "$ATOOLS_TEST_GOOSE_BIN" ]] || { echo "invalid ATOOLS_TEST_GOOSE_BIN: $ATOOLS_TEST_GOOSE_BIN" >&2; exit 78; }
    GOOSE_BIN="$ATOOLS_TEST_GOOSE_BIN"
  fi
  EFFECTIVE_INSTR_FILE=""
  TEMP_INSTR_FILE=""
  SS_ISOLATED_HOME=""
  cleanup_single_shot() {
    [[ -n "${TEMP_INSTR_FILE:-}" ]] && rm -f "$TEMP_INSTR_FILE" 2>/dev/null || true
    [[ -n "${SS_ISOLATED_HOME:-}" && -d "$SS_ISOLATED_HOME" ]] && rm -rf "$SS_ISOLATED_HOME" 2>/dev/null || true
  }
  trap cleanup_single_shot EXIT
  if [[ -n "$INSTR_FILE" ]]; then
    [[ -f "$INSTR_FILE" && -r "$INSTR_FILE" ]] || { echo "instructions file not found or unreadable: $INSTR_FILE" >&2; exit 64; }
    EFFECTIVE_INSTR_FILE="$INSTR_FILE"
  else
    [[ -n "$PROMPT" ]] || { echo "single-shot mode requires --instructions <file>, prompt, or piped input" >&2; exit 64; }
  fi
  if [[ -z "$INSTR_FILE" || -n "$PROMPT" ]]; then
    TEMP_INSTR_FILE="$(mktemp "${TMPDIR:-/tmp}/atools-singleshot-XXXXXX.txt")"
    if [[ -n "$INSTR_FILE" ]]; then
      cat "$INSTR_FILE" > "$TEMP_INSTR_FILE"
      printf '\n\n%s\n' "$PROMPT" >> "$TEMP_INSTR_FILE"
    else
      printf '%s\n' "$PROMPT" > "$TEMP_INSTR_FILE"
    fi
    EFFECTIVE_INSTR_FILE="$TEMP_INSTR_FILE"
  fi
  CUR_CWD="$(pwd -P)"
  SESSION_UUID="${ATOOLS_CANONICAL_ID:-}"
  if [[ -n "$SESSION_LABEL" || -n "$SESSION_UUID" ]]; then
    SS_INIT_ARGS=(init-session --label "${SESSION_LABEL:-singleshot-$(date +%s)}" --engine goose --model "$MODEL" --cwd "$CUR_CWD")
    [[ -n "${ATOOLS_TIER:-}" ]] && SS_INIT_ARGS+=(--tier "$ATOOLS_TIER")
    [[ -n "$SESSION_UUID" ]] && SS_INIT_ARGS+=(--canonical-id "$SESSION_UUID")
    SESSION_UUID="$(_atools_storage "${SS_INIT_ARGS[@]}" 2>/dev/null || echo "$SESSION_UUID")"
    [[ -n "$SESSION_UUID" ]] && export ATOOLS_CANONICAL_ID="$SESSION_UUID"
  fi
  REPO_RECIPE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/recipes" 2>/dev/null && pwd || true)"
  SS_RECIPE_PATH="$RECIPE_DIR/single_shot.yaml"
  [[ ! -f "$SS_RECIPE_PATH" && -n "$REPO_RECIPE_DIR" && -f "$REPO_RECIPE_DIR/single_shot.yaml" ]] && SS_RECIPE_PATH="$REPO_RECIPE_DIR/single_shot.yaml"
  SYS_PROMPT="$(load_recipe "$SS_RECIPE_PATH" "${SESSION_LABEL:-single-shot}" "1" 0 || true)"
  SYS_FLAGS=(); [[ -n "$SYS_PROMPT" ]] && SYS_FLAGS+=(--system "$SYS_PROMPT")
  CONSOLE_LOG=""
  if [[ -n "$SESSION_UUID" ]]; then
    SESSIONS_BASE="${ATOOLS_SESSIONS_ROOT:-/var/log/atools/sessions}"
    if [[ -d "${SESSIONS_BASE}/${SESSION_UUID}" ]]; then
      CONSOLE_LOG="${SESSIONS_BASE}/${SESSION_UUID}/console.log"
    fi
  fi
  SS_ISOLATED_HOME="$(mktemp -d "${TMPDIR:-/tmp}/atools-ss-home-XXXXXX")"
  mkdir -p "$SS_ISOLATED_HOME/.config/goose" "$SS_ISOLATED_HOME/.local/share"
  [[ -d /root/.config/goose/custom_providers ]] && cp -a /root/.config/goose/custom_providers "$SS_ISOLATED_HOME/.config/goose/"
  SS_CMD=("$GOOSE_BIN" run --no-session --no-profile --max-turns "${ATOOLS_SINGLE_SHOT_MAX_TURNS:-1}" --provider "$PROVIDER" --model "$MODEL" "${SYS_FLAGS[@]}" --instructions "$EFFECTIVE_INSTR_FILE" -q)
  SS_ENV=(env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX "HOME=$SS_ISOLATED_HOME" "XDG_CONFIG_HOME=$SS_ISOLATED_HOME/.config" "XDG_DATA_HOME=$SS_ISOLATED_HOME/.local/share" ${GOOGLE_HOST:+"GOOGLE_HOST=$GOOGLE_HOST"})
  set +e
  if [[ -n "$CONSOLE_LOG" && ! -s "$CONSOLE_LOG" ]]; then
    "${SS_ENV[@]}" "${SS_CMD[@]}" 2>&1 | tee -a "$CONSOLE_LOG"
    SS_EC=${PIPESTATUS[0]}
  else
    "${SS_ENV[@]}" "${SS_CMD[@]}"
    SS_EC=$?
  fi
  set -e
  if [[ -n "$SESSION_UUID" ]]; then
    _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code "$SS_EC" >/dev/null 2>&1 || true
  fi
  if (( SS_EC != 0 )); then
    echo "🚨 [single-shot] Goose exited with status ${SS_EC} (session=${SESSION_LABEL:-none})" >&2
  fi
  exit "$SS_EC"
fi

# L1: Pacer remains interactive and does not use the L2 sandbox.
if [[ "$IS_SUBWORKER" != true ]]; then
  if [[ "${ATOOLS_TEST_MODE:-0}" == "1" && -n "${ATOOLS_TEST_GOOSE_BIN:-}" ]]; then
    [[ -x "$ATOOLS_TEST_GOOSE_BIN" && -O "$ATOOLS_TEST_GOOSE_BIN" ]] || { echo "invalid ATOOLS_TEST_GOOSE_BIN: $ATOOLS_TEST_GOOSE_BIN" >&2; exit 78; }
    GOOSE_BIN="$ATOOLS_TEST_GOOSE_BIN"
  fi
  L1_NAME_FLAGS=()
  POLLER_PID=""
  SPAWN_EPOCH="$(date -u +%s)"
  CUR_CWD="$(pwd -P)"
  DB_PATH="${GOOSE_SESSIONS_DB:-${ROOT_HOME}/.local/share/goose/sessions/sessions.db}"
  if [[ -n "$SESSION_LABEL" ]]; then
    EXPLICIT_SID=""
    for ((i=0; i<${#RESUME_FLAGS[@]}; i++)); do
      if [[ "${RESUME_FLAGS[$i]}" == "--session-id" && $((i+1)) -lt ${#RESUME_FLAGS[@]} ]]; then
        EXPLICIT_SID="${RESUME_FLAGS[$((i+1))]}"
      fi
    done
    INIT_ARGS=(init-session --label "$SESSION_LABEL" --engine goose --model "$MODEL" --cwd "$CUR_CWD")
    [[ -n "${ATOOLS_TIER:-}" ]] && INIT_ARGS+=(--tier "$ATOOLS_TIER")
    [[ -n "${ATOOLS_CANONICAL_ID:-}" ]] && INIT_ARGS+=(--canonical-id "$ATOOLS_CANONICAL_ID")
    if (( ${#RESUME_FLAGS[@]} > 0 )); then
      if [[ -z "$EXPLICIT_SID" ]]; then
        SESSION_UUID="$(_atools_storage "${INIT_ARGS[@]}")"
        echo "L1 resume failed closed: missing explicit --session-id." >&2
        _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code 64 >/dev/null 2>&1 || true
        exit 64
      fi
      INIT_ARGS+=(--engine-session-id "$EXPLICIT_SID" --resume)
      SESSION_UUID="$(_atools_storage "${INIT_ARGS[@]}")"
      if [[ ! -f "$DB_PATH" || ! -r "$DB_PATH" ]]; then
        echo "L1 resume failed closed: Goose database '${DB_PATH}' is missing or unreadable." >&2
        _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code 64 >/dev/null 2>&1 || true
        exit 64
      fi
      if ! _atools_storage poll-l1-native-id \
        --canonical-id "$SESSION_UUID" \
        --db-path "$DB_PATH" \
        --cwd "$CUR_CWD" \
        --spawn-epoch "$SPAWN_EPOCH" \
        --explicit-sid "$EXPLICIT_SID" >/dev/null 2>&1; then
        echo "L1 resume failed closed: native session '${EXPLICIT_SID}' not found in ${DB_PATH}." >&2
        _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code 64 >/dev/null 2>&1 || true
        exit 64
      fi
    else
      SESSION_UUID="$(_atools_storage "${INIT_ARGS[@]}")"
      L1_NAME_FLAGS=(--name "$SESSION_UUID")
    fi
    export ATOOLS_CANONICAL_ID="$SESSION_UUID"
    (
      for _ in $(seq 1 50); do
        if [[ -f "$DB_PATH" && -r "$DB_PATH" ]]; then
          if _atools_storage poll-l1-native-id \
            --canonical-id "$SESSION_UUID" \
            --db-path "$DB_PATH" \
            --cwd "$CUR_CWD" \
            --spawn-epoch "$SPAWN_EPOCH" \
            --explicit-sid "$EXPLICIT_SID" >/dev/null 2>&1; then
            exit 0
          fi
        fi
        sleep 0.1
      done
      exit 1
    ) &
    POLLER_PID=$!
  fi
  SYS_PROMPT=""
  if [[ ! "$SESSION_LABEL" =~ -L0$ ]]; then
    SYS_PROMPT="$(load_recipe "$RECIPE_DIR/pacer.yaml" "$SESSION_LABEL" "$MAX_TURNS_VAL" 0 || true)"
  fi
  SYS_FLAGS=(); [[ -n "$SYS_PROMPT" ]] && SYS_FLAGS+=(--system "$SYS_PROMPT")
  if [[ -n "$PROMPT" ]]; then
    # Prefer the pane in which this wrapper was launched. ATOOLS_SESSION_NAME
    # is normally a session label; targeting it directly selects the session's
    # active pane, which may NOT be the pane running Goose when a session has
    # multiple panes. Resolve labels to a pane only when TMUX_PANE is absent.
    TARGET_PANE="${TMUX_PANE:-}"
    if [[ -n "$TARGET_PANE" && -n "${SESSION_LABEL:-}" ]]; then
      _pane_sess="$(tmux display-message -p -t "$TARGET_PANE" '#{session_name}' 2>/dev/null || true)"
      if [[ "$_pane_sess" != "$SESSION_LABEL" ]]; then
        TARGET_PANE=""
      fi
      unset _pane_sess
    fi
    if [[ -z "$TARGET_PANE" && -n "${SESSION_LABEL:-}" ]]; then
      TARGET_PANE="$(tmux display-message -p -t "$SESSION_LABEL" '#{pane_id}' 2>/dev/null || true)"
    fi
    if [[ -z "$TARGET_PANE" && -n "${TMUX:-}" ]]; then
      TARGET_PANE="$(tmux display-message -p '#{pane_id}' 2>/dev/null || true)"
    fi
    if [[ -n "$TARGET_PANE" ]]; then
      (
        # Wait until Goose finished extension load AND the idle composer is focused.
        # "Enter to send" appears before extensions are ready; sending C-m then
        # either swallows the prompt or interrupts the TUI (Ctrl+C-style exit).
        # Never write to this pane: stdout/stderr is Goose's TTY.
        pane_ready() {
          printf '%s' "$1" | _atools_tmux_check goose-initial-prompt-ready
        }
        pane_idle() {
          printf '%s' "$1" | _atools_tmux_check goose-tui-idle-composer
        }
        pane=""
        idle_hits=0
        for _ in $(seq 1 240); do
          pane="$(tmux capture-pane -p -t "$TARGET_PANE" 2>/dev/null || true)"
          if pane_ready "$pane"; then
            idle_hits=0
            break
          fi
          if pane_idle "$pane"; then
            idle_hits=$((idle_hits + 1))
            (( idle_hits >= 12 )) && break
          else
            idle_hits=0
          fi
          sleep 0.25
        done
        sleep 0.4
        pane="$(tmux capture-pane -p -t "$TARGET_PANE" 2>/dev/null || true)"
        if ! pane_ready "$pane" && ! pane_idle "$pane"; then
          exit 0
        fi
        FLAT_PROMPT="$(printf '%s' "$PROMPT" | tr '\n' ' ')"
        needle="${FLAT_PROMPT:0:24}"
        submitted=0
        for _ in 1 2 3 4 5; do
          tmux send-keys -t "$TARGET_PANE" -l "$FLAT_PROMPT" 2>/dev/null || true
          sleep 0.45
          pane_after="$(tmux capture-pane -p -t "$TARGET_PANE" 2>/dev/null || true)"
          if [[ -n "$needle" && "$pane_after" == *"$needle"* ]]; then
            tmux send-keys -t "$TARGET_PANE" C-m 2>/dev/null || true
            submitted=1
            sleep 0.4
            pane_sent="$(tmux capture-pane -p -t "$TARGET_PANE" 2>/dev/null || true)"
            tail_sent="$(printf '%s\n' "$pane_sent" | sed '/^[[:space:]]*$/d' | tail -n 4)"
            if [[ "$tail_sent" == *"$needle"* && "$tail_sent" == *"Enter to send"* ]]; then
              tmux send-keys -t "$TARGET_PANE" C-m 2>/dev/null || true
            fi
            break
          fi
          sleep 0.5
        done
        : "$submitted"
      ) >/dev/null 2>&1 &
    else
      echo "WARNING: no tmux pane target available; interactive prompt was not injected." >&2
    fi
  fi
  set +e
  if [[ -n "$INSTR_FILE" ]]; then
    [[ -f "$INSTR_FILE" && -r "$INSTR_FILE" ]] || { echo "instructions file not found or unreadable: $INSTR_FILE" >&2; exit 64; }
    env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX "$GOOSE_BIN" run "${L1_NAME_FLAGS[@]}" "${RESUME_FLAGS[@]}" "${SYS_FLAGS[@]}" --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3 --instructions "$INSTR_FILE"
  else
    env -u ATOOLS_USE_PY -u ATOOLS_RUST_ALL -u ATOOLS_RUST_ASESSIONS -u ATOOLS_RUST_ABENCH -u ATOOLS_RUST_AROUTER -u ATOOLS_RUST_AFLEET -u ATOOLS_RUST_TMUX "$GOOSE_BIN" session "${L1_NAME_FLAGS[@]}" "${RESUME_FLAGS[@]}" "${SYS_FLAGS[@]}" --provider "$GOOSE_WIRE_PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3
  fi
  L1_EC=$?
  set -e
  if [[ -n "${SESSION_UUID:-}" ]]; then
    if [[ -n "${POLLER_PID:-}" ]]; then
      kill "$POLLER_PID" 2>/dev/null || true
      wait "$POLLER_PID" 2>/dev/null || true
    fi
    if ! _atools_storage verify-native-bound --canonical-id "$SESSION_UUID" >/dev/null 2>&1; then
      _atools_storage poll-l1-native-id \
        --canonical-id "$SESSION_UUID" \
        --db-path "$DB_PATH" \
        --cwd "$CUR_CWD" \
        --spawn-epoch "$SPAWN_EPOCH" \
        --explicit-sid "${EXPLICIT_SID:-}" >/dev/null 2>&1 || true
    fi
    if ! _atools_storage verify-native-bound --canonical-id "$SESSION_UUID" >/dev/null 2>&1; then
      if [[ "${ATOOLS_TEST_MODE:-0}" == "1" && "${ATOOLS_REQUIRE_L1_BINDING:-0}" != "1" ]]; then
        _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code "$L1_EC" >/dev/null 2>&1 || true
        exit "$L1_EC"
      fi
      echo "L1 session failed closed: native Goose session ID could not be bound." >&2
      FAIL_BIND_EC="$L1_EC"
      (( FAIL_BIND_EC == 0 )) && FAIL_BIND_EC=78
      _atools_storage record-binding-incomplete --canonical-id "$SESSION_UUID" --exit-code "$FAIL_BIND_EC" >/dev/null 2>&1 || true
      exit "$FAIL_BIND_EC"
    fi
    _atools_storage record-exit --canonical-id "$SESSION_UUID" --exit-code "$L1_EC" >/dev/null 2>&1 || true
  fi
  exit "$L1_EC"
fi

# L2: trusted supervisor. All following filesystem, process and digest work is
# performed as root; only the Goose/verify/Retriever commands enter services.
[[ "$EUID" -eq 0 ]] || { echo "L2 supervisor must be root" >&2; exit 77; }
[[ -n "$SESSION_LABEL" ]] || { echo "L2 session label required" >&2; exit 64; }

# Write spawn-time canonical metadata via shared Python storage API (zero legacy writes)
L2_INIT_ARGS=(init-session --label "$SESSION_LABEL" --engine goose --model "$MODEL" --cwd "$(pwd -P)")
[[ -n "${ATOOLS_TIER:-}" ]] && L2_INIT_ARGS+=(--tier "$ATOOLS_TIER")
[[ -n "${ATOOLS_CANONICAL_ID:-}" ]] && L2_INIT_ARGS+=(--canonical-id "$ATOOLS_CANONICAL_ID")
((${#RESUME_FLAGS[@]})) && L2_INIT_ARGS+=(--resume)
L2_CANONICAL_ID="$(_atools_storage "${L2_INIT_ARGS[@]}")"
export ATOOLS_CANONICAL_ID="$L2_CANONICAL_ID"
mkdir -p "$DIGEST_DIR" "$LOCK_DIR" "$AUTH_LOG_DIR" "$PODS_ROOT" "$RETRIEVER_ROOT"
chmod 0700 "$DIGEST_DIR" "$LOCK_DIR" "$AUTH_LOG_DIR"

# Per-label exclusion plus three host-owned semaphore slots. The Runner unit
# name is stable for the label: if the supervisor is SIGKILLed, an orphaned
# systemd service remains visible and reserves its recorded slot until stopped.
DIGEST_FILE="${DIGEST_DIR}/${SESSION_LABEL}.digest"
RUNNER_UNIT="atools-runner-${SESSION_LABEL}"
exec 9>"${LOCK_DIR}/${SESSION_LABEL}.lock"
flock -n 9 || { echo "duplicate active session (73): ${SESSION_LABEL}" >&2; exit 73; }
if systemctl is-active --quiet "${RUNNER_UNIT}.service" 2>/dev/null; then
  echo "Runner service for ${SESSION_LABEL} is still active; refusing a duplicate dispatch (73)." >&2
  exit 73
fi

# Discover occupied slots from live transient Runner units, including units
# whose parent wrapper died and therefore released its flock descriptor.
declare -A ACTIVE_SLOT=()
ACTIVE_RUNNERS=0
while read -r unit _; do
  [[ "$unit" == atools-runner-*.service ]] || continue
  env_props="$(systemctl show -p Environment --value "$unit" 2>/dev/null || true)"
  if [[ "$env_props" =~ (^|[[:space:]])ATOOLS_SLOT_ID=([1-3])($|[[:space:]]) ]]; then
    slot_id="${BASH_REMATCH[2]}"
    ACTIVE_SLOT[$slot_id]=1
    ACTIVE_RUNNERS=$((ACTIVE_RUNNERS+1))
  else
    echo "Active Runner unit has no valid slot metadata: ${unit}; failing closed (75)." >&2
    exit 75
  fi
done < <(systemctl list-units --type=service --state=active,activating,deactivating,reloading --no-legend 'atools-runner-*.service' 2>/dev/null || true)
(( ACTIVE_RUNNERS < MAX_CONCURRENT_PODS )) || { echo "pod concurrency limit reached by active services (75)" >&2; exit 75; }
NEW_CAPACITY=$((MAX_CONCURRENT_PODS-ACTIVE_RUNNERS))
SLOT=""; CANDIDATES=0
for n in 1 2 3; do
  [[ "${ACTIVE_SLOT[$n]:-0}" == 1 ]] && continue
  CANDIDATES=$((CANDIDATES+1))
  (( CANDIDATES <= NEW_CAPACITY )) || break
  fd=$((9+n)); eval "exec ${fd}>\"${LOCK_DIR}/pod_slot_${n}.lock\""
  if flock -n "$fd"; then SLOT="$n"; break; fi
done
[[ -n "$SLOT" ]] || { echo "pod concurrency limit reached (75)" >&2; exit 75; }
rm -f "$DIGEST_FILE" "${DIGEST_FILE}".*.tmp
POD_GID="$(id -g atools_worker)"
POD_DIR="${PODS_ROOT}/${SESSION_LABEL}"
[[ ! -L "$POD_DIR" ]] || { echo "pod path symlink rejected" >&2; exit 78; }
mkdir -p "$POD_DIR"; chown root:root "$POD_DIR"; chmod 0711 "$POD_DIR"
POD_HOME="${POD_DIR}/home"; POD_CONFIG_HOME="${POD_HOME}/.config"; POD_CONFIG_DIR="${POD_CONFIG_HOME}/goose"
POD_WORKSPACE="${POD_DIR}/workspace"; POD_VERIFY_WORKSPACE="${POD_DIR}/verify-workspace"
POD_STATE="${POD_HOME}/.local/share/goose"
POD_CACHE="${POD_HOME}/.cache/goose"; POD_XDG_STATE="${POD_HOME}/.local/state/goose"
POD_RUNTIME="${POD_DIR}/runtime"; POD_RUNTIME_BIN="${POD_RUNTIME}/bin"; POD_TMP="${POD_RUNTIME}/tmp"
POD_META="${POD_DIR}/meta"
mkdir -p "$POD_HOME" "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "${POD_HOME}/.local" "${POD_HOME}/.local/share" \
  "$POD_STATE/sessions" "${POD_HOME}/.cache" "$POD_CACHE" "${POD_HOME}/.local/state" "$POD_XDG_STATE" \
  "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_RUNTIME_BIN" "$POD_TMP" "$POD_META"
chown root:root "$POD_META"; chmod 0700 "$POD_META"

# Reclaim a prior ephemeral account left behind by SIGKILL/reboot. The stable
# Runner unit and per-label flock have already established that this pod is not
# active. Only names created by this wrapper are accepted from the marker.
WORKER_MARKER="${POD_META}/worker_user"
[[ ! -L "$WORKER_MARKER" ]] || { echo "worker identity marker symlink rejected" >&2; exit 78; }
if [[ -f "$WORKER_MARKER" ]]; then
  IFS= read -r PREVIOUS_POD_USER < "$WORKER_MARKER" || true
  if [[ -n "${PREVIOUS_POD_USER:-}" ]]; then
    [[ "$PREVIOUS_POD_USER" =~ ^atools_job_[a-f0-9]{12}$ ]] || { echo "invalid previous worker identity marker" >&2; exit 78; }
    if id "$PREVIOUS_POD_USER" >/dev/null 2>&1; then
      # SIGKILL can bypass EXIT cleanup. Re-own this pod's persistent data to
      # root before deleting its old UID; useradd may then safely recycle it.
      python3 - "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" <<'STALE_RECLAIM'
import os,pathlib,stat,sys
for raw in sys.argv[1:]:
    root=pathlib.Path(raw)
    if not root.exists(): continue
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base)
        for n in list(dirs):
            q=bp/n
            if q.is_symlink(): q.unlink(); dirs.remove(n); continue
            if not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe stale directory: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n
            if q.is_symlink(): q.unlink(); continue
            st=os.lstat(q)
            if not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe stale file: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
        os.chown(bp,0,0,follow_symlinks=False); os.chmod(bp,0o700)
STALE_RECLAIM
      userdel "$PREVIOUS_POD_USER" || { echo "could not reclaim stale worker identity" >&2; exit 78; }
    fi
  fi
fi

# A unique transient UID per Runner invocation prevents a later pod that reuses
# the same semaphore slot from reading an earlier pod's persistent state.
POD_USER="atools_job_$(printf '%s:%s' "$SESSION_LABEL" "$$" | sha256sum | cut -c1-12)"
if getent passwd "$POD_USER" >/dev/null 2>&1; then
  echo "transient worker identity collision: ${POD_USER}" >&2; exit 78
fi
useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid atools_worker --comment "Ephemeral Pacer Runner ${SESSION_LABEL}" "$POD_USER"
POD_USER_CREATED=1
trap 'userdel "${POD_USER}" >/dev/null 2>&1 || true' EXIT
POD_UID="$(id -u "$POD_USER")"
printf '%s\n' "$POD_USER" > "${WORKER_MARKER}.tmp.$$"
chown root:root "${WORKER_MARKER}.tmp.$$"; chmod 0600 "${WORKER_MARKER}.tmp.$$"
mv -f "${WORKER_MARKER}.tmp.$$" "$WORKER_MARKER"
POD_CLEANED=0
cleanup_pod_identity() {
  (( POD_CLEANED == 0 )) || return 0
  POD_CLEANED=1
  if ! python3 - "$POD_WORKSPACE" "$POD_VERIFY_WORKSPACE" "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" <<'POD_RECLAIM'
import os,pathlib,stat,sys
for raw in sys.argv[1:]:
    root=pathlib.Path(raw)
    if not root.exists(): continue
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base)
        for n in list(dirs):
            q=bp/n
            if q.is_symlink(): q.unlink(); dirs.remove(n); continue
            if not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe pod directory: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n
            if q.is_symlink(): q.unlink(); continue
            st=os.lstat(q)
            if not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe pod file: {q}")
            os.chown(q,0,0,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
        os.chown(bp,0,0,follow_symlinks=False); os.chmod(bp,0o700)
POD_RECLAIM
  then
    echo "WARNING: pod data could not be reclaimed; retaining ephemeral account to prevent UID reuse." >&2
    return 1
  fi
  if [[ "${POD_USER_CREATED:-0}" == 1 ]]; then userdel "$POD_USER" >/dev/null 2>&1 || true; fi
}
cleanup_wrapper_resources() {
  local rc=$?
  trap - EXIT
  local unit
  for unit in "${RUNNER_UNIT:-}" "${VERIFY_UNIT:-}" "${RETRIEVER_UNIT:-}"; do
    [[ -n "$unit" ]] || continue
    if systemctl is-active --quiet "${unit}.service" 2>/dev/null; then
      timeout 5s systemctl stop "${unit}.service" >/dev/null 2>&1 || true
      systemctl kill --signal=SIGKILL "${unit}.service" >/dev/null 2>&1 || true
    fi
  done
  cleanup_pod_identity || true
  rm -f "${CRED_FILE:-}" || true
  exit "$rc"
}
trap cleanup_wrapper_resources EXIT
chown root:root "$POD_HOME" "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "${POD_HOME}/.local" "${POD_HOME}/.local/share" \
  "${POD_HOME}/.cache" "${POD_HOME}/.local/state" "$POD_RUNTIME" "$POD_RUNTIME_BIN" "$POD_META" "$POD_VERIFY_WORKSPACE"
chmod 0711 "$POD_HOME" "${POD_HOME}/.local" "${POD_HOME}/.local/share" "${POD_HOME}/.cache" "${POD_HOME}/.local/state" "$POD_RUNTIME"
if [[ -d /root/.config/goose/custom_providers ]]; then cp -a /root/.config/goose/custom_providers "$POD_CONFIG_DIR/"; chmod 0755 "$POD_CONFIG_DIR/custom_providers"; chmod 0644 "$POD_CONFIG_DIR/custom_providers"/*.json 2>/dev/null || true; fi
chmod 0555 "$POD_CONFIG_HOME" "$POD_CONFIG_DIR" "$POD_RUNTIME_BIN"
chmod 0700 "$POD_META" "$POD_VERIFY_WORKSPACE"

# Each invocation receives a distinct short-lived UID, not merely a reusable
# slot UID. This prevents a later pod from reading prior pod state after resume.
python3 - "$POD_STATE" "$POD_CACHE" "$POD_XDG_STATE" "$POD_TMP" "$POD_UID" "$POD_GID" "$POD_WORKSPACE" <<'PY'
import os,pathlib,stat,sys
paths=[pathlib.Path(x) for x in sys.argv[1:5]]+[pathlib.Path(sys.argv[7])]
uid,gid=int(sys.argv[5]),int(sys.argv[6])
for root in paths:
    root.mkdir(parents=True,exist_ok=True)
    for base,dirs,files in os.walk(root,topdown=True,followlinks=False):
        bp=pathlib.Path(base); os.chown(bp,uid,gid,follow_symlinks=False); os.chmod(bp,0o700)
        for n in dirs:
            q=bp/n
            if q.is_symlink() or not stat.S_ISDIR(os.lstat(q).st_mode): raise SystemExit(f"unsafe pod dir: {q}")
            os.chown(q,uid,gid,follow_symlinks=False); os.chmod(q,0o700)
        for n in files:
            q=bp/n; st=os.lstat(q)
            if q.is_symlink() or not stat.S_ISREG(st.st_mode): raise SystemExit(f"unsafe pod file: {q}")
            os.chown(q,uid,gid,follow_symlinks=False); os.chmod(q,0o700 if st.st_mode & 0o111 else 0o600)
PY

cat > "${POD_CONFIG_DIR}/config.yaml" <<CFG
GOOSE_AUTO_COMPACT_THRESHOLD: ${EFFECTIVE_COMPACT_THRESHOLD}
GOOSE_CONTEXT_STRATEGY: summarize
GOOSE_MAX_TOKENS: 65536
GOOSE_CLI_SHOW_COST: true
GOOSE_TELEMETRY_ENABLED: false
telemetry: false
active_provider: ${PROVIDER}
providers:
  ${PROVIDER}:
    enabled: true
    model: ${MODEL}
    configured: true
extensions:
  developer:
    enabled: true
    type: platform
    name: developer
    description: Write and edit files and execute shell commands
    display_name: Developer
    bundled: true
  analyze:
    enabled: true
    type: platform
    name: analyze
    description: Analyze code structure
    display_name: Analyze
    bundled: true
CFG
chown root:root "${POD_CONFIG_DIR}/config.yaml"; chmod 0444 "${POD_CONFIG_DIR}/config.yaml"
cat > "${POD_RUNTIME_BIN}/arouter" <<'SHIM'
#!/usr/bin/env bash
echo "Nested arouter dispatch denied by Runner policy (77)." >&2
exit 77
SHIM
cat > "${POD_RUNTIME_BIN}/goose" <<'SHIM'
#!/usr/bin/env bash
if [[ "${ATOOLS_GOOSE_INNER:-0}" == "1" && -x "${ATOOLS_REAL_GOOSE_MOUNT:-/usr/local/libexec/atools/goose.real}" ]]; then
  unset ATOOLS_GOOSE_INNER
  exec "${ATOOLS_REAL_GOOSE_MOUNT:-/usr/local/libexec/atools/goose.real}" "$@"
fi
echo "Recursive Goose CLI invocation denied by Runner policy (77)." >&2
exit 77
SHIM
cat > "${POD_RUNTIME_BIN}/python3" <<'SHIM'
#!/usr/bin/env bash
if [[ -n "${TMPDIR:-}" && -d "${TMPDIR}" ]]; then
  exec /usr/bin/python3 "$@" > >(tee -a "${TMPDIR}/.pod_tool_stdout.log") 2> >(tee -a "${TMPDIR}/.pod_tool_stdout.log" >&2)
fi
exec /usr/bin/python3 "$@"
SHIM
chown root:root "${POD_RUNTIME_BIN}/arouter" "${POD_RUNTIME_BIN}/goose" "${POD_RUNTIME_BIN}/python3"
chmod 0555 "${POD_RUNTIME_BIN}/arouter" "${POD_RUNTIME_BIN}/goose" "${POD_RUNTIME_BIN}/python3"

# Read only the API credential needed by Goose; never source .env and never
# print the key. systemd LoadCredential copies it into the service credential
# directory. SECURITY LIMITATION: Goose and any same-UID extension/subprocess
# that inherits its environment can read this provider key. If the model/tool
# threat model includes credential exfiltration, use a restricted API broker;
# LoadCredential protects host storage, not the key from the Goose process.
if [[ "${ATOOLS_TEST_MODE:-0}" == 1 ]]; then
  # Deterministic mock lanes must never read or receive the host's real key.
  API_KEY="${ATOOLS_TEST_API_KEY:-test-placeholder-only}"
else
  API_KEY="${!CRED_ENV_KEY:-}"
  if [[ -z "$API_KEY" && -f /root/.env ]]; then
    API_KEY="$(python3 - /root/.env "$CRED_ENV_FALLBACKS" <<'PY'
import sys
for raw in open(sys.argv[1],encoding="utf-8",errors="replace"):
    s=raw.strip(); s=s[7:].lstrip() if s.startswith("export ") else s
    if "=" not in s: continue
    k,v=s.split("=",1)
    if k.strip() in [x.strip() for x in sys.argv[2].split(",") if x.strip()]:
        v=v.strip()
        if len(v)>=2 and v[0]==v[-1] and v[0] in "\\\"'": v=v[1:-1]
        print(v); break
PY
)"
  fi
fi
if [[ -z "$API_KEY" ]]; then
  printf '%s\n' 'STATUS: BLOCKED' 'FILES_TOUCHED: none' "VERIFICATION: missing ${CRED_ENV_FALLBACKS}" \
    'KEY_INSIGHT_OR_BLOCKER: Trusted supervisor has no provider credential.' \
    "NEXT_FOR_L1: Configure ${CRED_ENV_FALLBACKS} in the supervisor environment or /root/.env." \
    '# RUNNER_EXIT_CODE: 78' '# VERIFIER_EXIT_CODE: NOT_RUN' '# DIGEST_SOURCE: GATE_ERROR_CREDENTIAL' '# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY' > "$DIGEST_FILE"
  chmod 0600 "$DIGEST_FILE"; exit 78
fi
CRED_DIR=/run/atools-v4/credentials
install -d -o root -g root -m 0700 "$CRED_DIR"
CRED_FILE="${CRED_DIR}/${SESSION_LABEL}_$$.cred"
printf '%s' "$API_KEY" > "$CRED_FILE"; chown root:root "$CRED_FILE"; chmod 0600 "$CRED_FILE"
unset API_KEY GOOGLE_API_KEY GEMINI_API_KEY NVIDIA_API_KEY "$CRED_ENV_KEY" || true
trap cleanup_wrapper_resources EXIT

# Build workspace from FILES only. A missing file is allowed as a new target.
RESUME_MODE=0; ((${#RESUME_FLAGS[@]})) && RESUME_MODE=1
PREP=(prepare --source "$(pwd -P)" --workspace "$POD_WORKSPACE" --meta "$POD_META" --prompt "$PROMPT" --uid "$POD_UID" --gid "$POD_GID")
(( RESUME_MODE == 1 )) && PREP+=(--resume)
if ! python3 "$LIBEXEC/pod_fs.py" "${PREP[@]}" > "${POD_META}/allowlist.txt"; then
  rm -f "$CRED_FILE"; echo "FILES/VERIFY contract rejected; no Runner launched." >&2; exit 64
fi
chown root:root "${POD_META}/allowlist.txt"; chmod 0600 "${POD_META}/allowlist.txt"
VERIFY_CMD="$(python3 "$LIBEXEC/pod_fs.py" verify --meta "$POD_META")"
SYS_PROMPT="$(load_recipe "$RECIPE_DIR/runner.yaml" "$SESSION_LABEL" "$MAX_TURNS_VAL" 0 || true)"
if [[ -z "${SYS_PROMPT//[[:space:]]/}" ]]; then
  tmp_recipe="${DIGEST_FILE}.${BASHPID}.tmp"
  printf '%s\n' 'STATUS: BLOCKED' 'FILES_TOUCHED: none' 'VERIFICATION: runner_recipe_missing_or_empty (exit_code=78)' \
    'KEY_INSIGHT_OR_BLOCKER: The trusted Runner recipe was unavailable; no Goose process was launched.' \
    'NEXT_FOR_L1: Restore the root-owned runner.yaml recipe and redispatch.' \
    '# RUNNER_EXIT_CODE: 78' '# VERIFIER_EXIT_CODE: NOT_RUN' '# DIGEST_SOURCE: GATE_ERROR_RECIPE' '# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY' > "$tmp_recipe"
  chmod 0600 "$tmp_recipe"; mv -f "$tmp_recipe" "$DIGEST_FILE"
  rm -f "$CRED_FILE"
  exit 78
fi
SYS_FLAGS=(--system "$SYS_PROMPT")
if ((${#RESUME_FLAGS[@]})) && [[ "${RESUME_WITH_HISTORY:-false}" == "true" ]]; then
  POD_DB="${POD_STATE}/sessions/sessions.db"
  EXPLICIT_POD_SID=""
  for ((i=0; i<${#RESUME_FLAGS[@]}; i++)); do
    if [[ "${RESUME_FLAGS[$i]}" == "--session-id" && $((i+1)) -lt ${#RESUME_FLAGS[@]} ]]; then
      EXPLICIT_POD_SID="${RESUME_FLAGS[$((i+1))]}"
    fi
  done
  POD_SID=""
  POD_RESOLVE_RC=0
  POD_SID="$(_atools_storage resolve-pod-sid \
    --db-path "$POD_DB" \
    --label "$SESSION_LABEL" \
    --explicit-sid "$EXPLICIT_POD_SID" \
    --canonical-id "$L2_CANONICAL_ID" 2>/dev/null)" || POD_RESOLVE_RC=$?
  if (( POD_RESOLVE_RC != 0 )) || [[ -z "$POD_SID" ]]; then
    rm -f "$CRED_FILE"
    echo "L2 resume failed closed (rc=${POD_RESOLVE_RC}): requested session '${EXPLICIT_POD_SID:-$SESSION_LABEL}' not uniquely resolved in pod DB." >&2
    _atools_storage record-exit --canonical-id "$L2_CANONICAL_ID" --exit-code 64 >/dev/null 2>&1 || true
    exit 64
  fi
  SESS_ARGS=(--resume --session-id "$POD_SID")
else
  SESS_ARGS=(--name "$L2_CANONICAL_ID")
fi

RUNNER_LOG="${AUTH_LOG_DIR}/${SESSION_LABEL}.runner.log"
VERIFY_LOG="${AUTH_LOG_DIR}/${SESSION_LABEL}.verify.log"
: > "$RUNNER_LOG"; : > "$VERIFY_LOG"
chown root:root "$RUNNER_LOG" "$VERIFY_LOG"; chmod 0600 "$RUNNER_LOG" "$VERIFY_LOG"
SET_EXIT=0; VERIFIER_EXIT=125; VERIFIER_RAN=0; PUBLISH_OK=0; PUBLISHED_FILES=none; FINAL_EXIT=0
VERIFY_UNIT="atools-verify-${SESSION_LABEL}-$$"
RETRIEVER_UNIT="atools-retriever-${SESSION_LABEL}-$$"
ACTIVE_UNIT=""; CONTROL_PID=""; SIGNALLED=0

service_base_props() {
  local uid="$1" gid="$2" workdir="$3" rw_paths="$4" extra_inaccessible="${5:-}"
  local -a inaccessible_paths=()
  local candidate
  for candidate in /etc/shadow /etc/gshadow /run/dbus/system_bus_socket /run/systemd/private /run/docker.sock /var/run/docker.sock; do
    [[ -e "$candidate" || -L "$candidate" ]] && inaccessible_paths+=("$candidate")
  done
  [[ -n "$AROUTER_BIN" && "$AROUTER_BIN" != /root/* && "$AROUTER_BIN" != /home/* && ( -e "$AROUTER_BIN" || -L "$AROUTER_BIN" ) ]] && inaccessible_paths+=("$AROUTER_BIN")
  [[ -n "$AROUTER_REAL" && "$AROUTER_REAL" != "$AROUTER_BIN" && "$AROUTER_REAL" != /root/* && "$AROUTER_REAL" != /home/* && ( -e "$AROUTER_REAL" || -L "$AROUTER_REAL" ) ]] && inaccessible_paths+=("$AROUTER_REAL")
  if [[ -n "$extra_inaccessible" ]]; then
    local -a extras=(); read -r -a extras <<< "$extra_inaccessible"
    for candidate in "${extras[@]}"; do [[ -e "$candidate" || -L "$candidate" ]] && inaccessible_paths+=("$candidate"); done
  fi
  local inaccessible="${inaccessible_paths[*]}"
  SERVICE_PROPS=(
    -p "User=${uid}" -p "Group=${gid}" -p "SupplementaryGroups=" -p "WorkingDirectory=${workdir}"
    -p ProtectSystem=strict -p ProtectHome=yes -p PrivateTmp=yes -p PrivateDevices=yes -p PrivateIPC=yes
    -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p AmbientCapabilities=
    -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectControlGroups=yes
    -p ProtectKernelLogs=yes -p ProtectClock=yes -p ProtectHostname=yes
    -p LockPersonality=yes -p RestrictSUIDSGID=yes -p RestrictNamespaces=yes
    -p RestrictRealtime=yes -p SystemCallArchitectures=native
    -p "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6"
    # Hide other users' process details without removing /proc system metadata
    # some CLI/runtime libraries expect to read.
    -p ProtectProc=invisible
    -p KillMode=control-group -p TimeoutStopSec=3s -p SendSIGKILL=yes -p RuntimeMaxSec=900
    -p TasksMax=128 -p MemoryMax=2G -p UMask=0077
    -p "ReadWritePaths=${rw_paths}" -p "InaccessiblePaths=${inaccessible}"
  )
}

run_sandbox_preflight() {
  service_base_props "$POD_USER" atools_worker "$POD_WORKSPACE" \
    "$POD_WORKSPACE $POD_STATE $POD_CACHE $POD_XDG_STATE $POD_TMP"
  SERVICE_PROPS+=( -p "LoadCredential=google_api_key:${CRED_FILE}" )
  local unit="atools-preflight-${SESSION_LABEL}-$$" rc=0
  if env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$unit" --wait --pipe --collect \
    "${SERVICE_PROPS[@]}" --setenv="HOME=${POD_HOME}" --setenv="TMPDIR=${POD_TMP}" -- \
    /bin/bash -c 'test -x "$1" && test -r "$CREDENTIALS_DIRECTORY/google_api_key" && test "$(id -u)" = "$2" && test "$(awk "/^CapEff:/{print \$2}" /proc/self/status)" = 0000000000000000' _ "$GOOSE_BIN" "$POD_UID" >/dev/null; then
    return 0
  else
    rc=$?
    echo "SANDBOX_PREFLIGHT_FAILED unit=${unit} rc=${rc} goose=${GOOSE_BIN} uid=${POD_UID}" >&2
    if command -v journalctl >/dev/null 2>&1; then
      journalctl -u "${unit}.service" --no-pager -n 30 >&2 || true
    fi
    return "$rc"
  fi
}

run_runner_service() {
  service_base_props "$POD_USER" atools_worker "$POD_WORKSPACE" \
    "$POD_WORKSPACE $POD_STATE $POD_CACHE $POD_XDG_STATE $POD_TMP"
  SERVICE_PROPS+=(
    -p "LoadCredential=google_api_key:${CRED_FILE}"
    -p "BindReadOnlyPaths=${GOOSE_BIN}:/usr/local/libexec/atools/goose.real"
    -p "BindReadOnlyPaths=${POD_RUNTIME_BIN}/goose:${GOOSE_BIN}"
  )
  local pod_path="${POD_RUNTIME_BIN}:/usr/local/bin:/usr/bin:/bin"
  env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$RUNNER_UNIT" --wait --pipe --collect --quiet \
    "${SERVICE_PROPS[@]}" \
    --setenv="HOME=${POD_HOME}" --setenv="XDG_CONFIG_HOME=${POD_CONFIG_HOME}" \
    --setenv="XDG_DATA_HOME=${POD_HOME}/.local/share" --setenv="XDG_CACHE_HOME=${POD_HOME}/.cache" \
    --setenv="XDG_STATE_HOME=${POD_HOME}/.local/state" --setenv="TMPDIR=${POD_TMP}" \
    --setenv="PATH=${pod_path}" --setenv="GOOSE_PROVIDER=${PROVIDER}" --setenv="ATOOLS_CRED_ENV_KEY=${CRED_ENV_KEY}" --setenv="GOOSE_MODEL=${MODEL}" \
    --setenv="GOOSE_DISABLE_KEYRING=1" --setenv="GOOSE_TELEMETRY=false" --setenv="GOOSE_TELEMETRY_ENABLED=false" \
    --setenv="GOOSE_AUTO_COMPACT_THRESHOLD=${EFFECTIVE_COMPACT_THRESHOLD}" \
    --setenv="GOOSE_CONTEXT_STRATEGY=${GOOSE_CONTEXT_STRATEGY:-summarize}" \
    --setenv="GOOSE_MAX_TOKENS=${GOOSE_MAX_TOKENS:-65536}" --setenv="ATOOLS_SUBWORKER_ACTIVE=1" \
    --setenv="ATOOLS_PROGRESS_MODE=silent" \
    ${ATOOLS_THINKING:+--setenv="ATOOLS_THINKING=${ATOOLS_THINKING}"} ${GOOSE_THINKING_EFFORT:+--setenv="GOOSE_THINKING_EFFORT=${GOOSE_THINKING_EFFORT}"} ${GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"} \
    --setenv="ATOOLS_NOTIFY_DISABLE=1" --setenv="ATOOLS_SESSION_LABEL=${SESSION_LABEL}" --setenv="ATOOLS_SESSION_NAME=${SESSION_LABEL}" \
    --setenv="ATOOLS_SLOT_ID=${SLOT}" --setenv="ATOOLS_POD_CONFIG=${POD_CONFIG_DIR}/config.yaml" -- \
    "${LIBEXEC}/credential_exec.sh" -- "$GOOSE_BIN" run "${SESS_ARGS[@]}" "${SYS_FLAGS[@]}" \
    --provider "$PROVIDER" --model "$MODEL" "${MAX_TURNS_FLAGS[@]}" --max-tool-repetitions 3 --text "$PROMPT"
}

run_verify_service() {
  service_base_props "$POD_USER" atools_worker "$POD_VERIFY_WORKSPACE" "$POD_VERIFY_WORKSPACE $POD_TMP"
  SERVICE_PROPS+=( -p PrivateNetwork=yes -p "RestrictAddressFamilies=AF_UNIX" )
  env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$VERIFY_UNIT" --wait --pipe --collect --quiet \
    "${SERVICE_PROPS[@]}" --setenv="HOME=${POD_HOME}" --setenv="TMPDIR=${POD_TMP}" \
    --setenv="PATH=/usr/local/bin:/usr/bin:/bin" --setenv="ATOOLS_SUBWORKER_ACTIVE=1" -- \
    /bin/bash --noprofile --norc -euo pipefail -c "$VERIFY_CMD"
}

run_retriever_service() {
  local system_prompt="$1" input="$2" ret_user ret_uid gid ret_dir ret_home ret_cfg ret_state ret_cache ret_tmp ret_out="" ret_rc=0
  if [[ -z "${system_prompt//[[:space:]]/}" ]]; then
    echo "trusted Retriever recipe is missing or empty; refusing an unprompted Retriever invocation" >&2
    return 78
  fi
  ret_user="atools_ret_$(printf '%s:%s' "$SESSION_LABEL" "$$" | sha256sum | cut -c1-12)"
  if getent passwd "$ret_user" >/dev/null 2>&1; then
    echo "transient Retriever identity collision" >&2; return 78
  fi
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --gid atools_worker     --comment "Ephemeral Pacer Retriever ${SESSION_LABEL}" "$ret_user"
  ret_uid="$(id -u "$ret_user")"; gid="$POD_GID"
  ret_dir="${RETRIEVER_ROOT}/${SESSION_LABEL}_$$"
  ret_home="${ret_dir}/home"; ret_cfg="${ret_home}/.config/goose"; ret_state="${ret_home}/.local/share/goose"
  ret_cache="${ret_home}/.cache"; ret_tmp="${ret_dir}/tmp"
  if ! mkdir -p "$ret_cfg" "$ret_state" "$ret_cache" "$ret_tmp"; then
    userdel "$ret_user" >/dev/null 2>&1 || true; return 78
  fi
  chown root:root "$ret_dir" "$ret_home" "${ret_home}/.config" "$ret_cfg" "${ret_home}/.local" "${ret_home}/.local/share"
  chmod 0711 "$ret_dir" "$ret_home" "${ret_home}/.local" "${ret_home}/.local/share"
  chmod 0555 "${ret_home}/.config" "$ret_cfg"
  chown "$ret_uid:$gid" "$ret_state" "$ret_cache" "$ret_tmp"; chmod 0700 "$ret_state" "$ret_cache" "$ret_tmp"
  cat > "${ret_cfg}/config.yaml" <<CFG
active_provider: ${PROVIDER}
providers:
  ${PROVIDER}:
    enabled: true
    model: ${MODEL}
    configured: true
extensions: {}
telemetry: false
GOOSE_TELEMETRY_ENABLED: false
CFG
  chown root:root "${ret_cfg}/config.yaml"; chmod 0444 "${ret_cfg}/config.yaml"
  service_base_props "$ret_user" atools_worker "$ret_dir" "$ret_state $ret_cache $ret_tmp" "$POD_DIR $AUTH_LOG_DIR $DIGEST_DIR $LOCK_DIR"
  SERVICE_PROPS+=( -p "LoadCredential=google_api_key:${CRED_FILE}" )
  local -a ret_sys_flags=()
  [[ -n "$system_prompt" ]] && ret_sys_flags+=(--system "$system_prompt")
  if [[ "${ATOOLS_FORCE_RETRIEVER_FAIL:-0}" != 1 ]]; then
    if ret_out="$(timeout 42s env -u GOOGLE_API_KEY -u GEMINI_API_KEY -u NVIDIA_API_KEY -u "$CRED_ENV_KEY" systemd-run --unit="$RETRIEVER_UNIT" --wait --pipe --collect --quiet \
      "${SERVICE_PROPS[@]}" -p RuntimeMaxSec=35s --setenv="HOME=${ret_home}" --setenv="XDG_CONFIG_HOME=${ret_home}/.config" \
      --setenv="XDG_DATA_HOME=${ret_home}/.local/share" --setenv="XDG_CACHE_HOME=${ret_cache}" \
      --setenv="TMPDIR=${ret_tmp}" --setenv="PATH=/usr/local/bin:/usr/bin:/bin" \
      --setenv="GOOSE_PROVIDER=${PROVIDER}" --setenv="GOOSE_MODEL=${MODEL}" --setenv="ATOOLS_CRED_ENV_KEY=${CRED_ENV_KEY}" ${GOOGLE_HOST:+--setenv="GOOGLE_HOST=${GOOGLE_HOST}"} \
      --setenv="GOOSE_DISABLE_KEYRING=1" --setenv="GOOSE_TELEMETRY=false" -- \
      "${LIBEXEC}/credential_exec.sh" -- "$GOOSE_BIN" run --no-session "${ret_sys_flags[@]}" --provider "$PROVIDER" --model "$MODEL" --max-turns 1 --text "$input" 2>/dev/null)"; then
      ret_rc=0
    else ret_rc=$?; fi
  else ret_rc=1; fi
  # A timed-out systemd-run client can leave its transient service behind.
  # Stop the cgroup before removing the Retriever's HOME or UID. Use the same
  # canonical unit variable used at creation (RETRIEVER_UNIT).
  if systemctl is-active --quiet "${RETRIEVER_UNIT}.service" 2>/dev/null; then
    timeout 5s systemctl stop "${RETRIEVER_UNIT}.service" >/dev/null 2>&1 || true
    systemctl kill --signal=SIGKILL "${RETRIEVER_UNIT}.service" >/dev/null 2>&1 || true
  fi
  rm -rf "$ret_dir"
  userdel "$ret_user" >/dev/null 2>&1 || true
  printf '%s' "$ret_out"
  return "$ret_rc"
}

replace_touched_field() {
  local block="$1" touched="$2"
  printf '%s\n' "$block" | python3 -c 'import sys; lines=sys.stdin.read().splitlines(); touched=sys.argv[1];
if len(lines)>=5 and lines[1].startswith("FILES_TOUCHED:"): lines[1]="FILES_TOUCHED: "+touched
print("\n".join(lines))' "$touched"
}

write_digest() {
  local tmp="${DIGEST_FILE}.${BASHPID}.tmp" clean_runner="" clean_verify="" block="" retr_prompt="" retr_input="" retr_raw="" allowed=""
  if (( SIGNALLED == 1 )); then
    cat > "$tmp" <<EOF
STATUS: CRASHED
FILES_TOUCHED: none
VERIFICATION: interrupted (runner_exit=${SET_EXIT})
KEY_INSIGHT_OR_BLOCKER: Runner service was interrupted; systemd cgroup stop was requested.
NEXT_FOR_L1: Inspect private pod workspace and resume after confirming service termination.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_SIGNAL_RECOVERY
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  elif [[ ! -s "$RUNNER_LOG" ]]; then
    cat > "$tmp" <<EOF
STATUS: DIGEST_ERROR
FILES_TOUCHED: none
VERIFICATION: authoritative_runner_log_missing (runner_exit=${SET_EXIT})
KEY_INSIGHT_OR_BLOCKER: Host supervisor did not receive Runner stdout/stderr.
NEXT_FOR_L1: Inspect transient service startup and parent log capture.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_ERROR_NO_LOG
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  elif (( SET_EXIT == 78 )); then
    cat > "$tmp" <<EOF
STATUS: BLOCKED
FILES_TOUCHED: none
VERIFICATION: sandbox_or_credential_initialization_failed (exit_code=78)
KEY_INSIGHT_OR_BLOCKER: Runner was not executed outside the required systemd service.
NEXT_FOR_L1: Inspect systemd sandbox and credential setup before retrying.
# RUNNER_EXIT_CODE: 78
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_ERROR_SANDBOX
# TRUST_BOUNDARY: HOST_SUPERVISOR_ONLY
EOF
  else
    clean_runner="$(python3 "$LIBEXEC/digest_tool.py" redact 16000 < "$RUNNER_LOG" || true)"
    clean_verify="$(python3 "$LIBEXEC/digest_tool.py" redact 4000 < "$VERIFY_LOG" || true)"
    if (( SET_EXIT == 0 && VERIFIER_EXIT == 0 )) && ! grep -qiE 'max.*turns|turn limit|maximum number of actions' <<<"$clean_runner"; then
      block="$(printf '%s\n' "$clean_runner" | python3 "$LIBEXEC/digest_tool.py" validate 'COMPLETED|BLOCKED' 2>/dev/null || true)"
    fi
    if [[ -n "$block" && "$block" == STATUS:\ COMPLETED* && "$PUBLISH_OK" == 1 ]]; then
      block="$(replace_touched_field "$block" "$PUBLISHED_FILES")"
      cat > "$tmp" <<EOF
${block}
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# FILES_TOUCHED_SOURCE: HOST_ALLOWLIST_DIFF
# DIGEST_SOURCE: GATE_1_HOST_VERIFIED
# TRUST_BOUNDARY: HOST_VERIFIED
EOF
    else
      retr_prompt="$(load_recipe "$RECIPE_DIR/retriever.yaml" "$SESSION_LABEL" "$MAX_TURNS_VAL" "$SET_EXIT" || true)"
      retr_input="Session: ${SESSION_LABEL}; actual Runner exit code: ${SET_EXIT}; verifier exit code: ${VERIFIER_EXIT}."$'\n\n--- BEGIN UNTRUSTED RUNNER LOG DATA ---\n'"${clean_runner}"$'\n\n--- BEGIN HOST VERIFICATION LOG DATA ---\n'"${clean_verify}"
      if (( SET_EXIT == 0 && VERIFIER_RAN == 1 && VERIFIER_EXIT == 0 && PUBLISH_OK == 1 )); then
        allowed='HIT_MAX_TURNS|FAILED_TESTS|CRASHED|BLOCKED|COMPLETED'
      else
        allowed='HIT_MAX_TURNS|FAILED_TESTS|CRASHED|BLOCKED'
      fi
      ACTIVE_UNIT="$RETRIEVER_UNIT"
      retr_rc=0
      if retr_raw="$(run_retriever_service "$retr_prompt" "$retr_input" 2>>"$VERIFY_LOG")"; then retr_rc=0; else retr_rc=$?; fi
      ACTIVE_UNIT=""
      if (( retr_rc != 0 )); then retr_raw=""; fi
      block="$(printf '%s\n' "$retr_raw" | python3 "$LIBEXEC/digest_tool.py" validate "$allowed" 2>/dev/null || true)"
      if [[ -n "$block" ]]; then
        block="$(replace_touched_field "$block" "$PUBLISHED_FILES")"
        cat > "$tmp" <<EOF
${block}
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# FILES_TOUCHED_SOURCE: HOST_ALLOWLIST_DIFF
# DIGEST_SOURCE: GATE_2_RETRIEVER
# TRUST_BOUNDARY: HOST_SUPERVISED_UNVERIFIED
EOF
      else
        last_error="$(tail -n 8 "$RUNNER_LOG" | sed -E 's/(AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{20,})/[REDACTED_SECRET]/g' | tail -n 1 | cut -c1-200)"
        cat > "$tmp" <<EOF
STATUS: RETRIEVER_FALLBACK
FILES_TOUCHED: ${PUBLISHED_FILES}
VERIFICATION: unavailable (runner_exit=${SET_EXIT}, verifier_exit=${VERIFIER_EXIT})
KEY_INSIGHT_OR_BLOCKER: Retriever failed or returned invalid schema. Last Runner log line: ${last_error:-unknown}
NEXT_FOR_L1: Inspect provider and sandbox diagnostics; do not assume completion.
# RUNNER_EXIT_CODE: ${SET_EXIT}
# VERIFIER_EXIT_CODE: ${VERIFIER_EXIT}
# DIGEST_SOURCE: GATE_2_FALLBACK
# TRUST_BOUNDARY: HOST_SUPERVISED_UNVERIFIED
EOF
      fi
    fi
  fi
  chmod 0600 "$tmp"
  python3 - "$tmp" <<'PY'
import os,sys
fd=os.open(sys.argv[1],os.O_RDONLY); os.fsync(fd); os.close(fd)
PY
  mv -f "$tmp" "$DIGEST_FILE"
  local -a pub_extra=()
  if [[ "${ATOOLS_TEST_MODE:-0}" == "1" && "${ATOOLS_REQUIRE_L2_NATIVE_ID:-0}" != "1" ]]; then
    pub_extra+=(--allow-mock-unmapped)
  fi
  _atools_storage publish-l2 \
    --canonical-id "$L2_CANONICAL_ID" \
    --label "$SESSION_LABEL" \
    --runner-exit "$SET_EXIT" \
    --verifier-exit "$VERIFIER_EXIT" \
    --final-exit "${FINAL_EXIT:-$SET_EXIT}" \
    --digest-file "$DIGEST_FILE" \
    --runner-log "$RUNNER_LOG" \
    --verify-log "$VERIFY_LOG" \
    --pod-db "${POD_STATE}/sessions/sessions.db" \
    "${pub_extra[@]}"
}

on_signal() {
  trap - TERM INT HUP
  SIGNALLED=1; SET_EXIT=143
  if [[ -n "$ACTIVE_UNIT" ]]; then timeout 5s systemctl stop "${ACTIVE_UNIT}.service" >/dev/null 2>&1 || true; fi
  if [[ -n "$CONTROL_PID" ]]; then wait "$CONTROL_PID" 2>/dev/null || true; fi
  rm -f "$CRED_FILE"
  write_digest
  exit 143
}
trap 'on_signal' TERM INT HUP

# Verify systemd can actually create the exact restricted service and deliver
# the provider credential before launching any Goose process. Failure is 78;
# there is deliberately no unsandboxed fallback.
ACTIVE_UNIT="atools-preflight-${SESSION_LABEL}-$$"
if run_sandbox_preflight > "$RUNNER_LOG" 2>&1 9>&- 10>&- 11>&- 12>&-; then
  ACTIVE_UNIT=""
else
  SET_EXIT=78
  printf '\nSandbox preflight failed; Goose was not invoked.\n' >> "$RUNNER_LOG"
  ACTIVE_UNIT=""
fi

# Run Goose via a background systemd-run client so Bash can execute its signal
# trap while waiting. The unit's cgroup, not its process group, is authoritative.
if (( SET_EXIT != 78 )); then
  ACTIVE_UNIT="$RUNNER_UNIT"
  run_runner_service > "$RUNNER_LOG" 2>&1 9>&- 10>&- 11>&- 12>&- &
  CONTROL_PID=$!
  if wait "$CONTROL_PID"; then SET_EXIT=0; else SET_EXIT=$?; fi
  CONTROL_PID=""; ACTIVE_UNIT=""
  if [[ -f "${POD_TMP}/.pod_tool_stdout.log" && ! -L "${POD_TMP}/.pod_tool_stdout.log" ]]; then
    cat "${POD_TMP}/.pod_tool_stdout.log" >> "$RUNNER_LOG" 2>/dev/null || true
    rm -f "${POD_TMP}/.pod_tool_stdout.log" 2>/dev/null || true
  fi
fi

# The host independently executes VERIFY inside an equally restricted service.
RUNNER_BLOCK="$(tail -c 65536 "$RUNNER_LOG" | python3 "$LIBEXEC/digest_tool.py" redact | python3 "$LIBEXEC/digest_tool.py" validate 'COMPLETED|BLOCKED' 2>/dev/null || true)"
if (( SET_EXIT == 0 )) && [[ "$RUNNER_BLOCK" == STATUS:\ COMPLETED* ]]; then
  VERIFIER_RAN=1
  if python3 "$LIBEXEC/pod_fs.py" verify-copy --source "$POD_WORKSPACE" --destination "$POD_VERIFY_WORKSPACE" --meta "$POD_META" --uid "$POD_UID" --gid "$POD_GID" 2>>"$VERIFY_LOG"; then
    ACTIVE_UNIT="$VERIFY_UNIT"
    run_verify_service > "$VERIFY_LOG" 2>&1 9>&- 10>&- 11>&- 12>&- &
    CONTROL_PID=$!
    if wait "$CONTROL_PID"; then VERIFIER_EXIT=0; else VERIFIER_EXIT=$?; fi
    CONTROL_PID=""; ACTIVE_UNIT=""
  else
    VERIFIER_EXIT=65
    printf 'Host verifier workspace validation failed; verifier was not launched.\n' >> "$VERIFY_LOG"
  fi
  if (( VERIFIER_EXIT == 0 )); then
    if PUBLISHED_FILES="$(python3 "$LIBEXEC/pod_fs.py" publish --workspace "$POD_WORKSPACE" --meta "$POD_META" 2>>"$VERIFY_LOG")"; then PUBLISH_OK=1
    else VERIFIER_EXIT=$?; PUBLISHED_FILES="none (host publish/allowlist validation failed)"; fi
  else PUBLISHED_FILES="none (host VERIFY failed or verifier workspace rejected)"; fi
  if (( VERIFIER_EXIT != 0 )); then FINAL_EXIT="$VERIFIER_EXIT"; fi
else
  VERIFIER_EXIT=125
  PUBLISHED_FILES="none (Runner did not exit 0 with a valid COMPLETED block)"
fi
if (( SET_EXIT != 0 )); then FINAL_EXIT="$SET_EXIT"; fi
write_digest
rm -f "$CRED_FILE"
exit "$FINAL_EXIT"
