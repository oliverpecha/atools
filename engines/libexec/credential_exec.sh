#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${1:-}" == -- ]] && shift
(($#)) || exit 64
d="${CREDENTIALS_DIRECTORY:-}"
[[ -n "$d" && -r "${d}/google_api_key" ]] || { echo "provider credential unavailable" >&2; exit 78; }
GOOGLE_API_KEY="$(cat "${d}/google_api_key")"
[[ -n "$GOOGLE_API_KEY" ]] || exit 78
export GOOGLE_API_KEY GOOSE_DISABLE_KEYRING=1 ATOOLS_GOOSE_INNER=1
exec "$@"
