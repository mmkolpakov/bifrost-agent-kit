#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLI_PREFIX=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      if [[ $# -lt 2 || -z "$2" ]]; then
        echo "Error: --prefix requires a directory argument." >&2
        exit 2
      fi
      CLI_PREFIX="$2"
      shift 2
      ;;
    --prefix=*)
      CLI_PREFIX="${1#--prefix=}"
      shift
      ;;
    *)
      echo "Usage: $0 [--prefix DIR]" >&2
      exit 2
      ;;
  esac
done

BIFROST_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/bifrost"
if [[ -n "$CLI_PREFIX" ]]; then
  BIN_DIR="$CLI_PREFIX/bin"
else
  BIN_DIR="${BIFROST_BIN_DIR:-${AGENT_BIN_DIR:-${BIFROST_PREFIX:-${PREFIX:-$HOME/.local}}/bin}}"
fi
SYSTEMD_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

mkdir -p "$BIN_DIR" "$BIFROST_DIR/providers.d" "$BIFROST_DIR/mcp-presets" "$SYSTEMD_DIR"
chmod 700 "$BIFROST_DIR" "$BIFROST_DIR/providers.d"
install -m 644 "$REPO_DIR/presets/mcp/"*.json "$BIFROST_DIR/mcp-presets/"
if [[ -f "$REPO_DIR/presets/clients.json" ]]; then
  install -m 644 "$REPO_DIR/presets/clients.json" "$BIFROST_DIR/clients.json"
fi

# 1. Install CLI scripts to $BIN_DIR (default ~/.local/bin, overridable via --prefix / PREFIX / BIFROST_BIN_DIR / AGENT_BIN_DIR)
install -m 755 "$REPO_DIR/scripts/bifrost_health.py" "$BIN_DIR/bifrost_health.py"
ln -sf "$BIN_DIR/bifrost_health.py" "$BIN_DIR/bifrost-health"
install -m 755 "$REPO_DIR/scripts/bifrost-mcp-server.py" "$BIN_DIR/bifrost-mcp-server"
install -m 755 "$REPO_DIR/scripts/bifrost-mcp-http.py" "$BIN_DIR/bifrost-mcp-http"
install -m 755 "$REPO_DIR/scripts/oauth-token-broker.py" "$BIN_DIR/bifrost-oauth-broker"
install -m 755 "$REPO_DIR/scripts/sync-ai-policy.py" "$BIN_DIR/sync-ai-policy"
install -m 755 "$REPO_DIR/scripts/probe-models.py" "$BIN_DIR/bifrost-probe-models"
install -m 755 "$REPO_DIR/scripts/sync-codex-catalog.py" "$BIN_DIR/bifrost-sync-codex-catalog"
install -m 755 "$REPO_DIR/scripts/sync-roles.py" "$BIN_DIR/bifrost-sync-roles"
ln -sf "$BIN_DIR/bifrost-sync-roles" "$BIN_DIR/bifrost-resolve-role"
install -m 755 "$REPO_DIR/scripts/roles-bench.py" "$BIN_DIR/bifrost-roles-bench"
install -m 755 "$REPO_DIR/scripts/ai-skills-sync.py" "$BIN_DIR/ai-skills-sync"
install -m 755 "$REPO_DIR/scripts/install-clients.py" "$BIN_DIR/bifrost-install-clients"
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

if [[ ! -f "$BIFROST_DIR/skills-guardrail.md" && -f "$REPO_DIR/presets/skills/AGENTS-skills-guardrail.md" ]]; then
  install -m 644 "$REPO_DIR/presets/skills/AGENTS-skills-guardrail.md" "$BIFROST_DIR/skills-guardrail.md"
  echo "Created $BIFROST_DIR/skills-guardrail.md from preset."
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

# 4. Non-destructive schema compatibility check on existing configs (guards mixed-version upgrades)
python3 - "$BIFROST_DIR/roles.json" "${XDG_CACHE_HOME:-$HOME/.cache}/bifrost/health.json" "$AI_SKILLS_DIR/skills.lock" <<'PY'
import json, os, re, sys
roles_p, health_p, lock_p = sys.argv[1:4]
hdr_re = re.compile(r"^#\s*schema_version\s*=\s*(\d+)(?:\s*(?:#.*)?)?$")
for label, p in (("roles.json", roles_p), ("health.json", health_p)):
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as fh:
                sv = json.load(fh).get("schema_version", 1)
            if not isinstance(sv, int) or isinstance(sv, bool) or sv < 1 or sv > 1:
                print(f"WARNING: {label} ({p}) has unsupported schema_version={sv!r} (expected 1).", file=sys.stderr)
        except Exception as exc:
            print(f"WARNING: Could not parse {label} ({p}): {exc}", file=sys.stderr)
if os.path.isfile(lock_p):
    with open(lock_p, encoding="utf-8") as fh:
        for ln in fh:
            m = hdr_re.match(ln.strip())
            if m:
                sv = int(m.group(1))
                if sv < 1 or sv > 1:
                    print(f"WARNING: skills.lock ({lock_p}) has unsupported schema_version={sv} (expected 1).", file=sys.stderr)
                break
PY

cat <<EOF

Installed bifrost-agent-kit to $BIN_DIR and $BIFROST_DIR.

Next steps:
  1. Install tested Bifrost release if not already present:  npm i -g @maximhq/bifrost@1.6.3
  2. Put provider keys in $BIFROST_DIR/providers.d/*.env (chmod 600)
     and edit $BIFROST_DIR/config.json (see presets/ and examples/providers/).
  3. Enable gateway:   systemctl --user enable --now bifrost.service
  4. Sync SSOT rules:  $BIN_DIR/sync-ai-policy
  5. Verify setup:     $BIN_DIR/bifrost-doctor

For session backup, cross-machine restore, and cross-agent handoff, see:
  https://github.com/mmkolpakov/agent-session-kit
EOF
