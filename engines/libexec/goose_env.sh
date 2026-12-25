#!/usr/bin/env bash
# Provider env keys and dynamic Goose custom-provider JSON.
# Sourced by engines/goose.sh. A non-default ATOOLS_ENV_FILE is parsed, never sourced.
# shellcheck shell=bash

goose_env_file() {
  [[ -n "${ATOOLS_ENV_FILE:-}" ]] && { printf '%s' "$ATOOLS_ENV_FILE"; return; }
  local f="${ATOOLS_ETC_ENV_DIR:-/etc/atools}/uid-${EUID}.env"; [[ -f "$f" && -r "$f" ]] && { printf '%s' "$f"; return; }
  f="${HOME:-}/.env"; [[ -n "${HOME:-}" && -f "$f" && -r "$f" ]] && { printf '%s' "$f"; return; }
  printf '%s' /root/.env; }

goose_parse_env_keys() {
  [[ -f "$1" && -r "$1" ]] || return 0
  python3 - "$1" "$2" <<'PY'
import sys
want=[k.strip() for k in sys.argv[2].split(",") if k.strip()]
for raw in open(sys.argv[1], encoding="utf-8", errors="replace"):
    s=raw.strip(); s=s[7:].lstrip() if s.startswith("export ") else s
    if "=" not in s: continue
    k,v=s.split("=",1)
    if k.strip() in want:
        v=v.strip()
        if len(v)>=2 and v[0]==v[-1] and v[0] in ("'", '"'): v=v[1:-1]
        print(v); break
PY
}

goose_load_supervisor_env() {
  local env_file; env_file="$(goose_env_file)"
  if [[ "$env_file" == "/root/.env" && -f "$env_file" && -r "$env_file" ]]; then
    set -a; # shellcheck disable=SC1090
    source "$env_file"; set +a
  fi
  if [[ -z "${GOOGLE_API_KEY:-}" && -n "${GEMINI_API_KEY:-}" ]]; then
    export GOOGLE_API_KEY="$GEMINI_API_KEY"
  fi
}

goose_export_missing_cred() {
  local key
  [[ -n "${CRED_ENV_KEY:-}" && -z "${!CRED_ENV_KEY:-}" ]] || return 0
  key="$(goose_parse_env_keys "$(goose_env_file)" "${CRED_ENV_FALLBACKS:-$CRED_ENV_KEY}")"
  if [[ -n "$key" ]]; then
    export "${CRED_ENV_KEY}=${key}"
  fi
}

goose_resolve_api_key() {
  local key=""
  [[ -n "${CRED_ENV_KEY:-}" ]] && key="${!CRED_ENV_KEY:-}"
  [[ -z "$key" ]] && key="$(goose_parse_env_keys "$(goose_env_file)" "${CRED_ENV_FALLBACKS:-$CRED_ENV_KEY}")"
  printf '%s' "$key"
}

goose_setup_dynamic_proxy() {
  local port src fb read_dir eff name url write_dir
  port="${_LLM_PROXY_PORT:-${LLM_PROXY_PORT:-${NIM_PROXY_PORT:-18432}}}"
  read_dir="${ATOOLS_GOOSE_PROVIDERS_DIR:-${XDG_CONFIG_HOME:-${HOME:-/root}/.config}/goose/custom_providers}"
  src="${read_dir}/${PROVIDER}_proxy.json"
  if [[ ! -r "$src" ]]; then
    fb="/root/.config/goose/custom_providers/${PROVIDER}_proxy.json"
    [[ -r "$fb" ]] && src="$fb" || return 0
  fi
  (exec 3<>/dev/tcp/127.0.0.1/"${port}") 2>/dev/null || return 0
  eff="${ATOOLS_THINKING:-${GOOSE_THINKING_EFFORT:-}}"; eff="${eff,,}"
  [[ "$eff" == "off" ]] && eff="none"
  if [[ -n "$eff" && "$eff" =~ ^(none|minimal|low|medium|high|xhigh|max)$ ]]; then
    name="${PROVIDER}_proxy_${eff}"
    url="http://127.0.0.1:${port}/${PROVIDER}/effort/${eff}/v1"
    write_dir="${XDG_CONFIG_HOME:-${HOME:-/root}/.config}/goose/custom_providers"
    mkdir -p "$write_dir" && chmod 0700 "$write_dir"
    python3 - "$src" "${write_dir}/${name}.json" "$name" "$url" <<'PY'
import json, os, sys
src_p, dst_p, name, base_url = sys.argv[1:5]
data=json.loads(open(src_p, encoding="utf-8").read())
data["name"]=name; data["base_url"]=base_url
data["display_name"]=f"{data.get('display_name', name)} [{name.rsplit('_', 1)[-1]}]"
tmp=f"{dst_p}.tmp.{os.getpid()}"
with open(tmp, "w", encoding="utf-8") as fp:
    json.dump(data, fp, indent=2); fp.write("\n")
os.replace(tmp, dst_p)
PY
    GOOSE_WIRE_PROVIDER="$name"; export GOOSE_PROVIDER="$name"
  else
    GOOSE_WIRE_PROVIDER="${PROVIDER}_proxy"; export GOOSE_PROVIDER="${PROVIDER}_proxy"
  fi
}
