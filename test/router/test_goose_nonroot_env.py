"""goose_env.sh honors a custom env file and XDG proxy JSON when /root is inaccessible."""
from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GOOSE_ENV = REPO_ROOT / "engines" / "libexec" / "goose_env.sh"

_DRIVER = r"""
set -euo pipefail
[[ -r /root/.env || -w /root/.config ]] && { echo "ROOT_REACHABLE"; exit 86; }
# shellcheck disable=SC1090
source "$SCRIPT"
goose_load_supervisor_env
[[ -z "${OTHER_SECRET:-}" ]] || { echo "BLIND_SOURCE"; exit 87; }
[[ ! -e "$PWN" ]] || { echo "SOURCED_INJECTION"; exit 88; }
goose_export_missing_cred
[[ -z "${OTHER_SECRET:-}" ]] || { echo "BLIND_SOURCE"; exit 87; }
[[ ! -e "$PWN" ]] || { echo "SOURCED_INJECTION"; exit 88; }
printf 'KEY=%s\n' "${QCTLISO_API_KEY:-}"
goose_setup_dynamic_proxy
[[ ! -e "$XDG/goose/custom_providers/qctliso_proxy_low.json" ]]
mkdir -p "$READ_DIR"
cat > "$READ_DIR/qctliso_proxy.json" <<'EOF'
{
  "name": "qctliso_proxy",
  "engine": "openai",
  "display_name": "QCTL ISO Proxy",
  "api_key_env": "QCTLISO_API_KEY",
  "base_url": "http://127.0.0.1:9/qctliso/v1"
}
EOF
goose_setup_dynamic_proxy
printf 'WIRE=%s\n' "${GOOSE_WIRE_PROVIDER:-}"
printf 'PROV=%s\n' "${GOOSE_PROVIDER:-}"
"""


def _chmod_traverse(path: Path) -> None:
    current = path.resolve()
    while current != Path("/") and str(current).startswith("/tmp"):
        mode = current.stat().st_mode
        if stat.S_ISDIR(mode) and (mode & 0o005) != 0o005:
            current.chmod(mode | 0o005)
        current = current.parent


def test_goose_env_sh_is_at_most_90_lines():
    assert len(GOOSE_ENV.read_text(encoding="utf-8").splitlines()) <= 90


def test_nonroot_custom_env_file_and_xdg_proxy(tmp_path: Path):
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    read_dir = tmp_path / "providers"
    for directory in (home, xdg, read_dir):
        directory.mkdir()
        directory.chmod(0o777)
    _chmod_traverse(tmp_path)
    env_file = tmp_path / "custom.env"
    pwn = tmp_path / "pwned"
    env_file.write_text(
        "\n".join(
            [
                "OTHER_SECRET=do-not-export",
                "QCTLISO_ALT_KEY='quoted-key'",
                f"PWNED=$(touch {pwn})",
                "",
            ]
        ),
        encoding="utf-8",
    )
    env_file.chmod(0o644)
    script = tmp_path / "goose_env.sh"
    script.write_bytes(GOOSE_ENV.read_bytes())
    script.chmod(0o755)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]

    def _accept() -> None:
        try:
            conn, _addr = sock.accept()
            conn.close()
        except OSError:
            return

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "ATOOLS_ENV_FILE": str(env_file),
        "ATOOLS_GOOSE_PROVIDERS_DIR": str(read_dir),
        "PROVIDER": "qctliso",
        "CRED_ENV_KEY": "QCTLISO_API_KEY",
        "CRED_ENV_FALLBACKS": "QCTLISO_API_KEY,QCTLISO_ALT_KEY",
        "ATOOLS_THINKING": "low",
        "LLM_PROXY_PORT": str(port),
        "PWN": str(pwn),
        "SCRIPT": str(script),
        "READ_DIR": str(read_dir),
        "XDG": str(xdg),
    }
    cmd = ["env", "-i", *[f"{k}={v}" for k, v in env.items()], "bash", "-s"]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", "nobody", "--", *cmd]
    try:
        proc = subprocess.run(
            cmd,
            input=_DRIVER,
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        sock.close()
        thread.join(timeout=2)

    assert proc.returncode == 0, proc.stderr
    lines = dict(part.split("=", 1) for part in proc.stdout.splitlines() if "=" in part)
    assert lines["KEY"] == "quoted-key"
    assert lines["WIRE"] == "qctliso_proxy_low"
    assert lines["PROV"] == "qctliso_proxy_low"
    assert not pwn.exists()

    written = xdg / "goose" / "custom_providers" / "qctliso_proxy_low.json"
    assert written.is_file()
    mode = stat.S_IMODE((written.parent).stat().st_mode)
    assert mode == 0o700
    payload = json.loads(written.read_text(encoding="utf-8"))
    assert payload["name"] == "qctliso_proxy_low"
    assert payload["base_url"] == f"http://127.0.0.1:{port}/qctliso/effort/low/v1"
    assert payload["display_name"] == "QCTL ISO Proxy [low]"
    assert not (read_dir / "qctliso_proxy_low.json").exists()
    try:
        root_polluted = Path("/root/.config/goose/custom_providers/qctliso_proxy_low.json").exists()
    except PermissionError:
        root_polluted = False
    assert not root_polluted
