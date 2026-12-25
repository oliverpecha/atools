#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUDO=""
if [[ $(id -u) -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
fi
echo "=== Installing atools Framework ==="

# 1. Symlink local binaries
mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT_DIR/bin/arouter" "$HOME/.local/bin/arouter"
ln -sf "$ROOT_DIR/bin/abash" "$HOME/.local/bin/abash"
ln -sf "$ROOT_DIR/bin/asessions" "$HOME/.local/bin/asessions"
ln -sf "$ROOT_DIR/bin/actl" "$HOME/.local/bin/actl"
ln -sf "$ROOT_DIR/bin/abench" "$HOME/.local/bin/abench"
ln -sf "$ROOT_DIR/bin/areset" "$HOME/.local/bin/areset"
chmod +x "$ROOT_DIR/bin/arouter" "$ROOT_DIR/bin/abash" "$ROOT_DIR/bin/abench" "$ROOT_DIR/bin/areset" "$ROOT_DIR"/engines/*.sh "$ROOT_DIR"/proof/*.sh "$ROOT_DIR"/audit/*.sh "$ROOT_DIR"/tests/bash/*.sh

# 1b. Deploy Engine Libexec Helpers, Recipes, and Pod Roots
echo "Deploying engine helpers, recipes, and sandbox directories..."
$SUDO mkdir -p /usr/local/libexec/atools /root/.config/goose/recipes
$SUDO mkdir -p /var/lib/atools/pods /var/lib/atools/retrievers /var/log/atools/authoritative
$SUDO chown root:root /var/lib/atools /var/lib/atools/pods /var/lib/atools/retrievers /var/log/atools/authoritative
$SUDO chmod 0755 /var/lib/atools /var/lib/atools/pods /var/lib/atools/retrievers
$SUDO chmod 0700 /var/log/atools/authoritative

if ! getent group atools_worker >/dev/null 2>&1; then
    $SUDO groupadd -r atools_worker
fi
if ! getent passwd atools_worker >/dev/null 2>&1; then
    $SUDO useradd -r -g atools_worker -s /usr/sbin/nologin -d /nonexistent -c "Pacer Worker" atools_worker
fi

if [[ -d "$ROOT_DIR/engines/libexec" ]]; then
    for helper in "$ROOT_DIR/engines/libexec"/*; do
        [[ -f "$helper" ]] || continue
        $SUDO cp -pf "$helper" /usr/local/libexec/atools/
        $SUDO chmod 0755 "/usr/local/libexec/atools/$(basename "$helper")"
    done
fi
if [[ -d "$ROOT_DIR/engines/recipes" ]]; then
    for recipe in "$ROOT_DIR/engines/recipes"/*; do
        [[ -f "$recipe" ]] || continue
        $SUDO cp -pf "$recipe" /root/.config/goose/recipes/
        $SUDO chmod 0644 "/root/.config/goose/recipes/$(basename "$recipe")"
    done
fi

# 2. System Dispatchers in /usr/local/bin

echo "Deploying system dispatchers to /usr/local/bin..."
$SUDO ln -sf "$ROOT_DIR/bin/arouter" /usr/local/bin/arouter
$SUDO ln -sf "$ROOT_DIR/bin/abash" /usr/local/bin/abash
$SUDO ln -sf "$ROOT_DIR/bin/asessions" /usr/local/bin/asessions
$SUDO ln -sf "$ROOT_DIR/bin/actl" /usr/local/bin/actl
$SUDO ln -sf "$ROOT_DIR/bin/abench" /usr/local/bin/abench
$SUDO ln -sf "$ROOT_DIR/bin/areset" /usr/local/bin/areset
$SUDO ln -sf "$ROOT_DIR/bin/atools-sync-agent-auth" /usr/local/bin/atools-sync-agent-auth
mkdir -p "$HOME/.atools/logs" "$HOME/.atools/sessions"
for tier in acheap abalanced asmart; do
    $SUDO tee "/usr/local/bin/$tier" >/dev/null <<EOF
#!/usr/bin/env bash
for arg in "\$@"; do
    if [[ "\$arg" == "--help" || "\$arg" == "-h" || "\$arg" == "help" ]]; then
        echo "CURSOR TIER WRAPPER: $tier"
        echo "======================================================================"
        echo "Default Tier : ${tier#a}"
        echo "Usage        : $tier [options] [\"prompt...\"]"
        echo ""
        echo "Examples:"
        echo "  $tier \"Explain this module\""
        echo "  $tier -d -n my-task -t 30m \"Run test suites and fix regressions\""
        echo "  git diff | $tier \"Review staged changes\""
        echo "======================================================================"
        echo ""
        exec /usr/local/bin/arouter --help
    fi
done
exec /usr/local/bin/arouter "${tier#a}" "\$@"
EOF
    $SUDO chmod +x "/usr/local/bin/$tier"
done

# 3. Synchronize Global Rules & Hooks
mkdir -p "$HOME/.cursor/rules" "$HOME/.config/git/hooks"
cp "$ROOT_DIR/rules/git-safety.md" "$HOME/.cursor/rules/git-safety.md"
cp "$ROOT_DIR/rules/modular-hygiene.md" "$HOME/.cursor/rules/modular-hygiene.md"
cp "$ROOT_DIR/hooks/pre-commit" "$HOME/.config/git/hooks/pre-commit"
chmod +x "$HOME/.config/git/hooks/pre-commit"
cp "$ROOT_DIR/hooks/commit-msg" "$HOME/.config/git/hooks/commit-msg"
chmod +x "$HOME/.config/git/hooks/commit-msg"
cp "$ROOT_DIR/hooks/pre-push" "$HOME/.config/git/hooks/pre-push"
chmod +x "$HOME/.config/git/hooks/pre-push"
cp "$ROOT_DIR/hooks/reference-transaction" "$HOME/.config/git/hooks/reference-transaction"
chmod +x "$HOME/.config/git/hooks/reference-transaction"
git -C "$ROOT_DIR" config atools.guardMain true
git config --global core.hooksPath "$HOME/.config/git/hooks"
mkdir -p "$HOME/.config/goose"
cp "$ROOT_DIR/rules/goosehints" "$HOME/.config/goose/.goosehints"

# 4. Synchronize In-Repo Worker Skill to global Cursor store
mkdir -p "$HOME/.cursor/skills/atools-repair"
cp "$ROOT_DIR/.cursor/skills/atools-repair/SKILL.md" "$HOME/.cursor/skills/atools-repair/SKILL.md"

# 5. Non-destructively merge permissions into ~/.cursor/cli-config.json
python3 - <<'PY_INNER'
import json, os
path = os.path.expanduser("~/.cursor/cli-config.json")
os.makedirs(os.path.dirname(path), exist_ok=True)
try:
    with open(path, "r", encoding="utf-8") as f: cfg = json.load(f)
except Exception: cfg = {"version": 1}

cfg["approvalMode"] = "allowlist"
perms = cfg.setdefault("permissions", {})

allow_rules = [
    "Shell(ls)", "Shell(ls *)", "Shell(dir)", "Shell(cat *)", "Shell(head *)", "Shell(tail *)",
    "Shell(grep *)", "Shell(find *)", "Shell(wc *)", "Shell(diff *)", "Shell(sha256sum *)",
    "Shell(git status)", "Shell(git status *)", "Shell(git diff)", "Shell(git diff *)",
    "Shell(git log)", "Shell(git log *)", "Shell(git show)", "Shell(git show *)",
    "Shell(git rev-parse *)", "Shell(git branch)", "Shell(git branch *)",
    "Shell(git checkout *)", "Shell(git checkout -b *)", "Shell(git switch *)", "Shell(git switch -c *)",
    "Shell(git add *)", "Shell(git commit -m *)", "Shell(git commit -F *)",
    "Shell(mkdir -p *)", "Shell(chmod +x proof/*.sh)",
    "Shell(python3 -m compileall *)", "Shell(python3 -m py_compile *)", "Shell(python3 -c *)",
    "Shell(pytest)", "Shell(pytest *)",
    "Shell(bash proof/*.sh)", "Shell(bash proof/run_suite_*.sh)"
]
deny_rules = [
    "Shell(rm -rf /)", "Shell(rm -rf /*)", "Shell(rm -rf ~*)",
    "Shell(git push*)", "Shell(git push)", "Shell(git clean -fdx)",
    "Shell(reboot)", "Shell(shutdown*)", "Shell(init 0)",
    "Shell(mkfs*)", "Shell(dd if=*)", "Shell(iptables*)", "Shell(ufw*)",
    "Shell(passwd*)", "Shell(visudo*)",
    "Shell(git commit *--no-verify*)", "Shell(git commit *-n *)", "Shell(git commit *-n)",
    "Shell(git -c *hooksPath*)", "Shell(git *-c *commit*)"
]

perms["allow"] = sorted(list(set(perms.get("allow", []) + allow_rules)))
perms["deny"] = sorted(list(set(perms.get("deny", []) + deny_rules)))

with open(path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
print("✅ Permissive rules merged into ~/.cursor/cli-config.json")
PY_INNER

echo ""
echo "=== Installation complete. Running verification suite ==="
bash "$ROOT_DIR/proof/run_suite_engines.sh"
