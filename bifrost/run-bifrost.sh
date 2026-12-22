#!/usr/bin/env bash
set -euo pipefail

BIFROST_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/bifrost"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"

if [[ -d "$HOME/.local/share/fnm/aliases/default/bin" ]]; then
  export PATH="$HOME/.local/share/fnm/aliases/default/bin:$PATH"
fi

# Source admin credentials and provider env files (chmod 600).
set -a
for env_file in "$BIFROST_DIR"/admin.env "$BIFROST_DIR"/providers.d/*.env; do
  if [[ -f "$env_file" ]]; then
    # shellcheck source=/dev/null
    source "$env_file"
  fi
done
set +a

BIFROST_BIN="$(command -v bifrost || true)"
if [[ -z "$BIFROST_BIN" ]]; then
  echo "run-bifrost: 'bifrost' binary not found in PATH ($PATH)" >&2
  exit 127
fi

# Ensure local gateway traffic never passes through an ambient HTTP proxy.
for host in 127.0.0.1 localhost ::1; do
  case ",${NO_PROXY:-}," in
    *,"$host",*) ;;
    *) export NO_PROXY="${NO_PROXY:+${NO_PROXY},}${host}" ;;
  esac
done
export no_proxy="$NO_PROXY"

exec "$BIFROST_BIN" \
  -host "${BIFROST_HOST:-127.0.0.1}" \
  -port "${BIFROST_PORT:-8088}" \
  -app-dir "$BIFROST_DIR"
