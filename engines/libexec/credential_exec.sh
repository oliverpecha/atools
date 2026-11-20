#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${1:-}" == -- ]] && shift
(($#)) || exit 64
d="${CREDENTIALS_DIRECTORY:-}"
CRED_PATH="${d}/provider_api_key"
[[ -r "$CRED_PATH" ]] || CRED_PATH="${d}/google_api_key"
[[ -n "$d" && -r "$CRED_PATH" ]] || { echo "provider credential unavailable" >&2; exit 78; }
API_KEY_VAL="$(cat "$CRED_PATH")"
[[ -n "$API_KEY_VAL" ]] || exit 78
TARGET_KEY="${ATOOLS_CRED_ENV_KEY:-GOOGLE_API_KEY}"
export "${TARGET_KEY}=${API_KEY_VAL}"
export GOOSE_DISABLE_KEYRING=1 ATOOLS_GOOSE_INNER=1
exec "$@"
