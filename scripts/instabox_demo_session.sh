#!/usr/bin/env bash
# Ready an existing InstaBox deployment for a demo recording session.
#
# Wakes/resumes the VM, checks the board health + reads its private link/PIN
# from the VM .env, and runs scripts/keepalive.sh for a few hours so the
# free-plan VM does not pause mid-recording. It never deploys, edits config,
# restarts services, or publishes/unpublishes ports.
#
# Usage:
#   bash scripts/instabox_demo_session.sh                     # 3h foreground; Ctrl-C stops keepalive
#   bash scripts/instabox_demo_session.sh --hours 4           # custom duration
#   bash scripts/instabox_demo_session.sh --machine toydrive --interval 600
#   bash scripts/instabox_demo_session.sh --detach --hours 4  # run in background
#   bash scripts/instabox_demo_session.sh --status
#   bash scripts/instabox_demo_session.sh --stop
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCAL_DIR="$REPO_ROOT/.local"
PIDFILE="$LOCAL_DIR/instabox-demo-keepalive.pid"
LOGFILE="$LOCAL_DIR/instabox-demo-keepalive.log"

MACHINE="${TOYDRIVE_MACHINE:-toydrive}"
HOURS=3
INTERVAL=600
MODE="run"

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  C_RESET=$'\033[0m'; C_RED=$'\033[1;31m'; C_GREEN=$'\033[1;32m'; C_GOLD=$'\033[1;33m'; C_DIM=$'\033[2m'
else
  C_RESET=""; C_RED=""; C_GREEN=""; C_GOLD=""; C_DIM=""
fi
info() { printf '%s\n' "$*"; }
pass() { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn() { printf '%s! %s%s\n' "$C_GOLD" "$*" "$C_RESET" >&2; }
fail() { printf '%s✗ %s%s\n' "$C_RED" "$*" "$C_RESET" >&2; }
dim()  { printf '%s%s%s\n' "$C_DIM" "$*" "$C_RESET"; }

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --machine) MACHINE="${2:?--machine needs a name}"; shift 2 ;;
    --hours) HOURS="${2:?--hours needs a number}"; shift 2 ;;
    --interval) INTERVAL="${2:?--interval needs seconds}"; shift 2 ;;
    --detach) MODE="detach"; shift ;;
    --stop) MODE="stop"; shift ;;
    --status) MODE="status"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
done

case "$HOURS" in
  ''|*[!0-9]*) fail "--hours must be a positive whole number (e.g. 3)."; exit 2 ;;
esac
if [[ "$HOURS" -lt 1 ]]; then
  fail "--hours must be a positive whole number (e.g. 3)."
  exit 2
fi
case "$INTERVAL" in
  ''|*[!0-9]*) fail "--interval must be a positive number of seconds (e.g. 600)."; exit 2 ;;
esac
if [[ "$INTERVAL" -lt 1 ]]; then
  fail "--interval must be a positive number of seconds (e.g. 600)."
  exit 2
fi

mkdir -p "$LOCAL_DIR"

read_pid() {
  [[ -f "$PIDFILE" ]] || return 1
  tr -dc '0-9' < "$PIDFILE"
}

if [[ "$MODE" == "status" ]]; then
  pid="$(read_pid || true)"
  if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
    pass "Keepalive session is running (pid $pid). Log: $LOGFILE"
    exit 0
  fi
  info "No keepalive session is running."
  exit 1
fi

if [[ "$MODE" == "stop" ]]; then
  pid="$(read_pid || true)"
  if [[ -z "${pid:-}" ]] || ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$PIDFILE"
    info "No keepalive session was running."
    exit 0
  fi
  kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -KILL "$pid" 2>/dev/null || true
  fi
  rm -f "$PIDFILE"
  pass "Keepalive session stopped (pid $pid)."
  exit 0
fi

# --- Resolve InstaBox CLI + optional API key (never printed) ---------------
if [[ -n "${TOYDRIVE_INSTABOX_BIN:-}" ]]; then
  # shellcheck disable=SC2206
  IBX_CMD=(${TOYDRIVE_INSTABOX_BIN})
elif command -v instabox >/dev/null 2>&1; then
  IBX_CMD=(instabox)
elif command -v npx >/dev/null 2>&1; then
  IBX_CMD=(npx -y instabox@latest)
else
  fail "InstaBox CLI not found. Run 'npx instabox@latest' once (signs in + installs the CLI), or install Node/npx."
  exit 1
fi

if [[ -z "${INSTABOX_API_KEY:-}" && -f "$REPO_ROOT/keys/instabox" ]]; then
  INSTABOX_API_KEY="$(tr -d '[:space:]' < "$REPO_ROOT/keys/instabox")"
  export INSTABOX_API_KEY
fi

ibx() {
  INSTABOX_NO_UPDATE_CHECK=1 "${IBX_CMD[@]}" "$@"
}

info ""
info "Preparing InstaBox demo session for machine '${C_GOLD}${MACHINE}${C_RESET}'…"
dim "Using CLI: ${IBX_CMD[*]}"

# --- Wake / resume the machine (no config changes) --------------------------
if ! ibx resume "$MACHINE" >/dev/null 2>&1; then
  ibx wake "$MACHINE" >/dev/null 2>&1 || true
fi

ping_machine() {
  ibx exec "$MACHINE" --timeout 30 -- true >/dev/null 2>&1
}

UP=0
for _ in $(seq 1 30); do
  if ping_machine; then UP=1; break; fi
  sleep 2
done
if [[ "$UP" != "1" ]]; then
  ibx start "$MACHINE" >/dev/null 2>&1 || true
  for _ in $(seq 1 30); do
    if ping_machine; then UP=1; break; fi
    sleep 2
  done
fi
if [[ "$UP" != "1" ]]; then
  fail "Could not reach InstaBox machine '$MACHINE'."
  info "Check sign-in/machine name: npx instabox@latest login; npx instabox@latest ls"
  info "Or put an API key in keys/instabox (chmod 600) and re-run."
  exit 1
fi
pass "Machine '$MACHINE' is awake and reachable."

# --- Read-only board checks -------------------------------------------------
HEALTH="$(ibx exec "$MACHINE" --timeout 30 -- bash -lc 'curl -fsS http://127.0.0.1:8080/health' 2>/dev/null | tr -d '\r' | tail -1 || true)"
BOARD_OK=0
if printf '%s' "$HEALTH" | grep -q '"status":"ok"'; then
  BOARD_OK=1
else
  warn "Board /health did not respond on the VM. The recording may need: instabox exec $MACHINE -- sudo systemctl status toydrive-web"
fi

VM_PUBLIC="$(ibx exec "$MACHINE" --timeout 30 -- bash -lc 'for f in /data/home/toydrive-dispatch/.env /workspace/toydrive-dispatch/.env; do [ -f "$f" ] && { grep -hE "^(PUBLIC_BOARD_URL|BOARD_PIN)=" "$f"; break; }; done' 2>/dev/null | tr -d '\r' || true)"
BOARD_URL="$(printf '%s\n' "$VM_PUBLIC" | grep -E '^PUBLIC_BOARD_URL=' | tail -1 | cut -d= -f2- || true)"
BOARD_PIN="$(printf '%s\n' "$VM_PUBLIC" | grep -E '^BOARD_PIN=' | tail -1 | cut -d= -f2- || true)"
[[ -n "$BOARD_PIN" ]] || BOARD_PIN="1225"

TOTAL_SECS=$((HOURS * 3600))

info ""
info "${C_GREEN}────────────────────────────────────────────────────────────${C_RESET}"
info "  ${C_GOLD}InstaBox demo session ready${C_RESET}"
info "${C_GREEN}────────────────────────────────────────────────────────────${C_RESET}"
info "  Machine:   $MACHINE"
info "  Board:     $([[ "$BOARD_OK" == "1" ]] && echo 'healthy (/health ok)' || echo 'NOT responding — check service')"
info "  Board PIN: $BOARD_PIN"
if [[ -n "$BOARD_URL" ]]; then
  info "  Private link (do not show full link on a public video):"
  info "             $BOARD_URL"
else
  info "  Private link: run 'npx instabox@latest port ls $MACHINE' to view it"
fi
info "  Keepalive: every ${INTERVAL}s for ${HOURS}h (log: .local/instabox-demo-keepalive.log)"
info "${C_GREEN}────────────────────────────────────────────────────────────${C_RESET}"
info "  Nothing on the VM was modified (wake + read-only checks + pings only)."
info ""

if [[ "$MODE" == "detach" ]]; then
  if pid="$(read_pid 2>/dev/null)" && [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    fail "A detached keepalive session is already running (pid $pid). Stop it first: $0 --stop"
    exit 1
  fi
  : > "$LOGFILE"
  nohup bash -c '
    set -u
    REPO="$1"; MACHINE="$2"; INTERVAL="$3"; SECS="$4"; LOG="$5"
    bash "$REPO/scripts/keepalive.sh" --machine "$MACHINE" --interval "$INTERVAL" --exec-only > "$LOG" 2>&1 &
    kp=$!
    cleanup() { kill "$kp" 2>/dev/null || true; wait "$kp" 2>/dev/null || true; }
    trap "cleanup; exit 0" TERM INT
    start=$(date +%s)
    while kill -0 "$kp" 2>/dev/null; do
      now=$(date +%s)
      if [ $((now - start)) -ge "$SECS" ]; then break; fi
      sleep 1
    done
    cleanup
  ' _ "$REPO_ROOT" "$MACHINE" "$INTERVAL" "$TOTAL_SECS" "$LOGFILE" >/dev/null 2>&1 &
  WRAP_PID=$!
  echo "$WRAP_PID" > "$PIDFILE"
  pass "Keepalive running in background (pid $WRAP_PID) for ${HOURS}h."
  info "Check: bash scripts/instabox_demo_session.sh --status"
  info "Stop:  bash scripts/instabox_demo_session.sh --stop"
  exit 0
fi

# --- Foreground session: keepalive child, stops on duration or Ctrl-C ------
: > "$LOGFILE"
bash "$REPO_ROOT/scripts/keepalive.sh" --machine "$MACHINE" --interval "$INTERVAL" --exec-only > "$LOGFILE" 2>&1 &
KP_PID=$!
cleanup() {
  if [[ -n "${KP_PID:-}" ]] && kill -0 "$KP_PID" 2>/dev/null; then
    kill "$KP_PID" 2>/dev/null || true
    wait "$KP_PID" 2>/dev/null || true
  fi
}
trap 'cleanup; info ""; info "Keepalive stopped. (The VM may auto-pause after 30 min idle.)"; exit 0' INT TERM

info "Keepalive running (pid $KP_PID, every ${INTERVAL}s for ${HOURS}h)."
info "You can now record. Press ${C_GOLD}Ctrl-C${C_RESET} to stop keepalive early."
START_TS=$(date +%s)
while kill -0 "$KP_PID" 2>/dev/null; do
  NOW_TS=$(date +%s)
  if [[ $((NOW_TS - START_TS)) -ge "$TOTAL_SECS" ]]; then
    break
  fi
  sleep 2
done
cleanup
pass "Demo session window complete (${HOURS}h). Keepalive stopped."
