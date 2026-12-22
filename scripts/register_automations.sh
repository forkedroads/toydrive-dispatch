#!/usr/bin/env bash
# Register the ToyDrive Dispatch OpenClaw automation (every 3h, waking hours, silent if nothing new).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPENCLAW_BIN="${OPENCLAW_BIN:-openclaw}"
CONFIG_DIR="${TOYDRIVE_CONFIG_DIR:-$REPO_ROOT}"

# Load TELEGRAM_ALLOWED_USER_ID (and other env) without printing secrets.
if [[ -f "$CONFIG_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$CONFIG_DIR/.env"
  set +a
fi

ALLOWED_USER_ID="${TELEGRAM_ALLOWED_USER_ID:?TELEGRAM_ALLOWED_USER_ID must be set in .env}"
JOB_NAME="${TOYDRIVE_JOB_NAME:-toydrive-fetch-3h}"

# Timezone + metro come from the wizard-generated config (no hard-coded city/tz).
TZ_NAME="$(grep -E '^[[:space:]]+timezone:' "$CONFIG_DIR/config/preferences.yaml" 2>/dev/null | head -1 | sed -E 's/^[^:]+:[[:space:]]*//; s/^["'\'']//; s/["'\'']$//')"
[[ -n "$TZ_NAME" ]] || TZ_NAME="America/Los_Angeles"
METRO="$(sed -n 's/^metro:[[:space:]]*//p' "$CONFIG_DIR/config/regions.yaml" 2>/dev/null | head -1)"
[[ -n "$METRO" ]] || METRO="local"
AGENT_NAME="${TOYDRIVE_AGENT_NAME:-toydrive-dispatch}"

# Remove an existing job with the same name so re-running is idempotent.
if command -v python3 >/dev/null 2>&1; then
  EXISTING_IDS="$("$OPENCLAW_BIN" automations list --json 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
jobs = data.get("jobs", data) if isinstance(data, dict) else data
for job in jobs:
    if isinstance(job, dict) and job.get("name") == name:
        print(job.get("id", ""))
' "$JOB_NAME" || true)"
  for job_id in $EXISTING_IDS; do
    [[ -n "$job_id" ]] && "$OPENCLAW_BIN" automations rm "$job_id" >/dev/null 2>&1 || true
  done
fi

# Run every 3 hours during local waking hours; stay silent if nothing new.
"$OPENCLAW_BIN" automations add \
  --name "$JOB_NAME" \
  --description "Fetch ${METRO} holiday sources every 3h; silent unless new preference-matching needs are inserted." \
  --every 3h \
  --active-hours-start 08:00 \
  --active-hours-end 21:00 \
  --active-hours-timezone "$TZ_NAME" \
  --agent "$AGENT_NAME" \
  --session isolated \
  --announce \
  --channel telegram \
  --to "$ALLOWED_USER_ID" \
  --timeout-seconds 600 \
  --message "Follow the toydrive skill cron workflow efficiently: run fetch --all --upsert-feed once, log the run, and reply with a concise Telegram alert (max 5 items + board link) ONLY if new high-urgency or preference-matching needs were inserted; otherwise reply exactly NO_REPLY."
