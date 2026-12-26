#!/usr/bin/env bash
# Thin spend-metering wrapper for unattended fresh-context outer loops (e.g. askit sleep-loop).
#
# Measures the read-only SQLite cost delta in Bifrost's logs.db across one worker invocation
# and writes the USD delta to $TASK_SPEND_FILE (or $ASKIT_TASK_SPEND_FILE), preserving the
# wrapped command's exact exit code without coupling the outer loop to Bifrost internals.
#
# Note: when multiple concurrent agents share one Bifrost logs.db, the delta reflects total
# gateway spend during the wave (conservatively fail-safe for budget caps).
#
# Usage:
#   examples/recipes/sleep-loop-worker.sh codex exec "Task $ASKIT_TASK_ID: $ASKIT_TASK_GOAL"
#
# Environment variables:
#   BIFROST_LOGS_DB      Path to Bifrost logs.db (default: ${XDG_CONFIG_HOME:-$HOME/.config}/bifrost/logs.db)
#   TASK_SPEND_FILE      Destination file for wave USD delta (falls back to ASKIT_TASK_SPEND_FILE)

set -u

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <worker-command> [args...]" >&2
  exit 2
fi

LOGS_DB="${BIFROST_LOGS_DB:-${XDG_CONFIG_HOME:-$HOME/.config}/bifrost/logs.db}"
SPEND_FILE="${TASK_SPEND_FILE:-${ASKIT_TASK_SPEND_FILE:-}}"

read_total_cost() {
  python3 - "$1" <<'PY'
import os, sqlite3, sys
from urllib.parse import quote

db_path = sys.argv[1]
if not db_path or not os.path.isfile(db_path):
    print("0.0")
    sys.exit(0)
try:
    uri = f"file:{quote(os.path.abspath(db_path))}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        row = con.execute("SELECT COALESCE(SUM(cost), 0.0) FROM logs").fetchone()
        val = float(row[0] or 0.0) if row else 0.0
    finally:
        con.close()
    print(f"{val:.8f}")
except Exception:
    print("0.0")
PY
}

BEFORE_COST="$(read_total_cost "$LOGS_DB")"
"$@"
WORKER_RC=$?
AFTER_COST="$(read_total_cost "$LOGS_DB")"

if [ -n "$SPEND_FILE" ]; then
  python3 - "$BEFORE_COST" "$AFTER_COST" "$SPEND_FILE" <<'PY'
import math, os, sys, tempfile

before = float(sys.argv[1])
after = float(sys.argv[2])
out_path = sys.argv[3]
delta = after - before
if not math.isfinite(delta) or delta < 0.0:
    delta = 0.0

parent = os.path.dirname(os.path.abspath(out_path))
os.makedirs(parent, exist_ok=True)
fd, tmp = tempfile.mkstemp(prefix=".spend_", dir=parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"{delta:.6f}\n")
    os.replace(tmp, out_path)
except Exception:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    raise
PY
fi

exit "$WORKER_RC"
