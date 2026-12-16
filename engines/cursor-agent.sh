#!/usr/bin/env bash
set -euo pipefail

echo "⚠️  [DEPRECATED] engines/cursor-agent.sh is retired; forwarding to engines/grok.sh." >&2
SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
exec "$SCRIPT_DIR/grok.sh" "$@"
