#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIFROST_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/bifrost"
BIN_DIR="$HOME/.local/bin"
SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

mkdir -p "$BIN_DIR" "$BIFROST_DIR/providers.d" "$SYSTEMD_DIR"
chmod 700 "$BIFROST_DIR" "$BIFROST_DIR/providers.d"

# 1. Install CLI scripts to ~/.local/bin
install -m 755 "$REPO_DIR/scripts/bifrost_health.py" "$BIN_DIR/bifrost_health.py"
ln -sf "$BIN_DIR/bifrost_health.py" "$BIN_DIR/bifrost-health"
install -m 755 "$REPO_DIR/scripts/bifrost-mcp-server.py" "$BIN_DIR/bifrost-mcp-server"
install -m 755 "$REPO_DIR/scripts/sync-ai-policy.py" "$BIN_DIR/sync-ai-policy"
install -m 755 "$REPO_DIR/scripts/probe-models.py" "$BIN_DIR/bifrost-probe-models"
install -m 755 "$REPO_DIR/scripts/sync-codex-catalog.py" "$BIN_DIR/bifrost-sync-codex-catalog"
install -m 755 "$REPO_DIR/scripts/sync-roles.py" "$BIN_DIR/bifrost-sync-roles"
install -m 755 "$REPO_DIR/scripts/roles-bench.py" "$BIN_DIR/bifrost-roles-bench"
install -m 755 "$REPO_DIR/scripts/ai-skills-sync.py" "$BIN_DIR/ai-skills-sync"
install -m 755 "$REPO_DIR/scripts/doctor.py" "$BIN_DIR/bifrost-doctor"
install -m 700 "$REPO_DIR/bifrost/run-bifrost.sh" "$BIFROST_DIR/run-bifrost.sh"

# 2. Seed config.json, admin.env, and SSOT policy only if not already present
if [[ ! -f "$BIFROST_DIR/config.json" ]]; then
  install -m 600 "$REPO_DIR/bifrost/config.template.json" "$BIFROST_DIR/config.json"
  echo "Created $BIFROST_DIR/config.json from template."
else
  echo "Keeping existing $BIFROST_DIR/config.json."
fi

if [[ ! -f "$BIFROST_DIR/admin.env" ]]; then
  umask 077
  SETUP_TOK="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  ADMIN_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  cat > "$BIFROST_DIR/admin.env" <<EOF
export BIFROST_SETUP_TOKEN="$SETUP_TOK"
export BIFROST_ADMIN_PASSWORD="$ADMIN_PW"
EOF
  chmod 600 "$BIFROST_DIR/admin.env"
  echo "Generated $BIFROST_DIR/admin.env (mode 600)."
else
  echo "Keeping existing $BIFROST_DIR/admin.env."
fi

if [[ ! -f "$BIFROST_DIR/ai-providers-policy.md" ]]; then
  install -m 644 "$REPO_DIR/examples/policy/ai-providers-policy.example.md" "$BIFROST_DIR/ai-providers-policy.md"
  echo "Created $BIFROST_DIR/ai-providers-policy.md from example."
fi

if [[ ! -f "$BIFROST_DIR/roles.json" ]]; then
  install -m 644 "$REPO_DIR/examples/roles/roles.example.json" "$BIFROST_DIR/roles.json"
  echo "Created $BIFROST_DIR/roles.json from example."
fi

AI_SKILLS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/ai"
mkdir -p "$AI_SKILLS_DIR"
if [[ ! -f "$AI_SKILLS_DIR/skills.lock" ]]; then
  install -m 644 "$REPO_DIR/presets/skills/skills.lock.example" "$AI_SKILLS_DIR/skills.lock"
  echo "Created $AI_SKILLS_DIR/skills.lock from example."
fi

# 3. Install systemd --user service and catalog sync timer templates
sed "s|__HOME__|$HOME|g" "$REPO_DIR/systemd/bifrost.service.template" > "$SYSTEMD_DIR/bifrost.service"
sed "s|__HOME__|$HOME|g" "$REPO_DIR/systemd/bifrost-sync-catalog.service.template" > "$SYSTEMD_DIR/bifrost-sync-catalog.service"
install -m 644 "$REPO_DIR/systemd/bifrost-sync-catalog.timer" "$SYSTEMD_DIR/bifrost-sync-catalog.timer"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload || true
fi

cat <<EOF

Installed bifrost-agent-kit to $BIN_DIR and $BIFROST_DIR.

Next steps:
  1. Install Bifrost if not already present:  npm i -g @maximhq/bifrost
  2. Put provider keys in $BIFROST_DIR/providers.d/*.env (chmod 600)
     and edit $BIFROST_DIR/config.json (see presets/ and examples/providers/).
  3. Enable gateway:   systemctl --user enable --now bifrost.service
  4. Sync SSOT rules:  $BIN_DIR/sync-ai-policy
  5. Verify setup:     $BIN_DIR/bifrost-doctor

For session backup, cross-machine restore, and cross-agent handoff, see:
  https://github.com/mmkolpakov/agent-session-kit
EOF
