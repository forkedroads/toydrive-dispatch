#!/usr/bin/env bash
# ToyDrive Dispatch — manual/cloud keep-alive for the InstaBox free-plan VM.
#
# The free plan pauses an idle machine after 30 minutes and caps continuous runs
# (120 min growing to 480 min, then a cooldown). Running this while testing or
# demoing pings the VM so it stays awake. It can also be scheduled by cron /
# GitHub Actions / UptimeRobot later.
#
# Usage:
#   scripts/keepalive.sh                 # ping every 10 min until Ctrl-C
#   scripts/keepalive.sh --interval 300  # custom interval (seconds)
#   scripts/keepalive.sh --once          # single ping (for cron / launchd)
#   scripts/keepalive.sh --url https://your-board/health --once
#
# Auth (first match wins):
#   1. --url URL / PUBLIC_BOARD_URL env  -> HTTP GET /health (no API key needed)
#   2. INSTABOX_API_KEY env, or keys/instabox -> instabox exec <machine> -- true
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MACHINE="${TOYDRIVE_MACHINE:-toydrive}"
INTERVAL="${KEEPALIVE_INTERVAL:-600}"
ONCE=0
EXEC_ONLY=0
URL="${PUBLIC_BOARD_URL:-}"
# shellcheck disable=SC2034
SKIP_DOTENV=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --once) ONCE=1; shift ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    --machine) MACHINE="$2"; shift 2 ;;
    --url) URL="$2"; shift 2 ;;
    --exec-only) EXEC_ONLY=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$URL" && "$EXEC_ONLY" != "1" && -f "$REPO_ROOT/.env" ]]; then
  # Only read PUBLIC_BOARD_URL from .env; never print secrets.
  URL="$(grep -E '^PUBLIC_BOARD_URL=' "$REPO_ROOT/.env" | tail -1 | cut -d= -f2- || true)"
  [[ "$URL" == *"your-instabox"* ]] && URL=""
fi

ping_once() {
  local ts; ts="$(date '+%Y-%m-%d %H:%M:%S')"
  if [[ -n "$URL" ]]; then
    local health_url="${URL%/}/health"
    if curl -fsS --max-time 60 "$health_url" >/dev/null 2>&1; then
      echo "[$ts] OK (health) $health_url"
      return 0
    fi
    echo "[$ts] WARN health ping failed: $health_url" >&2
    return 1
  fi

  local key="${INSTABOX_API_KEY:-}"
  if [[ -z "$key" && -f "$REPO_ROOT/keys/instabox" ]]; then
    key="$(tr -d '[:space:]' < "$REPO_ROOT/keys/instabox")"
  fi
  if [[ -z "$key" ]] && ! command -v instabox >/dev/null 2>&1 && ! command -v npx >/dev/null 2>&1; then
    echo "No PUBLIC_BOARD_URL and no InstaBox CLI/INSTABOX_API_KEY/keys/instabox available." >&2
    return 2
  fi
  if command -v instabox >/dev/null 2>&1; then
    if [[ -n "$key" ]]; then
      INSTABOX_API_KEY="$key" INSTABOX_NO_UPDATE_CHECK=1 instabox exec "$MACHINE" --timeout 60 -- true >/dev/null 2>&1
    else
      INSTABOX_NO_UPDATE_CHECK=1 instabox exec "$MACHINE" --timeout 60 -- true >/dev/null 2>&1
    fi
  else
    if [[ -n "$key" ]]; then
      INSTABOX_API_KEY="$key" INSTABOX_NO_UPDATE_CHECK=1 npx -y instabox@latest exec "$MACHINE" --timeout 60 -- true >/dev/null 2>&1
    else
      INSTABOX_NO_UPDATE_CHECK=1 npx -y instabox@latest exec "$MACHINE" --timeout 60 -- true >/dev/null 2>&1
    fi
  fi
  local rc=$?
  if [[ $rc -eq 0 ]]; then
    echo "[$ts] OK (exec) $MACHINE awake"
  else
    echo "[$ts] WARN exec ping failed (rc=$rc) — machine may be in max-run cooldown" >&2
  fi
  return $rc
}

if [[ "$ONCE" -eq 1 ]]; then
  ping_once
  exit $?
fi

echo "Keep-alive started for '$MACHINE' every ${INTERVAL}s (Ctrl-C to stop)."
while true; do
  ping_once || true
  sleep "$INTERVAL"
done
