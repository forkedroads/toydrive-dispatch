#!/usr/bin/env bash
# One-command local trial: create/seed the DB (with sample needs if empty),
# run the offline smoke test, then open the board (Ctrl-C to stop).
#
# Usage: ./try-local.sh [--config-dir DIR] [--port 8080] [--no-open]
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

CONFIG_DIR="$REPO_ROOT"
PORT="8080"
OPEN_BROWSER=1

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config-dir) CONFIG_DIR="${2:?--config-dir needs a directory}"; shift 2 ;;
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --no-open) OPEN_BROWSER=0; shift ;;
    -h|--help)
      sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
done

if [[ ! -d "$CONFIG_DIR" ]]; then
  echo "Config directory not found: $CONFIG_DIR" >&2
  exit 2
fi
CONFIG_DIR="$(cd "$CONFIG_DIR" && pwd)"

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  C_RESET=$'\033[0m'; C_RED=$'\033[1;31m'; C_GREEN=$'\033[1;32m'; C_GOLD=$'\033[1;33m'; C_DIM=$'\033[2m'
else
  C_RESET=""; C_RED=""; C_GREEN=""; C_GOLD=""; C_DIM=""
fi
ok()   { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
info() { printf '%s\n' "$*"; }
dim()  { printf '%s%s%s\n' "$C_DIM" "$*" "$C_RESET"; }
fail() { printf '%s✗ %s%s\n' "$C_RED" "$*" "$C_RESET" >&2; }

# 1. Make sure the Python environment exists (reuses ./setup.sh bootstrap).
if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import yaml, fastapi, uvicorn, httpx, rich' >/dev/null 2>&1; then
  dim "Python environment missing — bootstrapping it first…"
  bash setup.sh --bootstrap-only
fi
PY="$REPO_ROOT/.venv/bin/python"
CLI="$REPO_ROOT/skills/toydrive/toydrive_cli.py"

# 2. Point every component at the chosen config directory.
export TOYDRIVE_CONFIG_DIR="$CONFIG_DIR"

# Load KEY=VALUE lines from .env without overriding variables already set.
if [[ -f "$CONFIG_DIR/.env" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    value="${line#*=}"
    key="${key//[[:space:]]/}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    if [[ ${#value} -ge 2 ]]; then
      first="${value:0:1}"; last="${value: -1}"
      if [[ ( "$first" == '"' || "$first" == "'" ) && "$last" == "$first" ]]; then
        value="${value:1:${#value}-2}"
      fi
    fi
    if [[ -n "$key" && -z "${!key:-}" && -n "$value" ]]; then
      export "$key=$value"
    fi
  done < "$CONFIG_DIR/.env"
fi

# A local trial always uses local paths (even if .env targets InstaBox /data).
if [[ -z "${TOYDRIVE_DB_PATH:-}" || "${TOYDRIVE_DB_PATH}" == /data/* ]]; then
  export TOYDRIVE_DB_PATH="$CONFIG_DIR/.local/toydrive.db"
fi
if [[ -z "${TOYDRIVE_ICS_DIR:-}" || "${TOYDRIVE_ICS_DIR}" == /data/* ]]; then
  export TOYDRIVE_ICS_DIR="$CONFIG_DIR/.local/ics"
fi
export BOARD_PIN="${BOARD_PIN:-1225}"
mkdir -p "$(dirname "$TOYDRIVE_DB_PATH")" "$TOYDRIVE_ICS_DIR"

if [[ ! -f "$CONFIG_DIR/config/sources.yaml" ]]; then
  fail "No config found in $CONFIG_DIR/config/. Run ./setup.sh first to generate it."
  exit 1
fi

# 3. Initialise DB + seed sources, and add sample needs if the board is empty.
INIT_JSON="$("$PY" "$CLI" init-db --seed-config "$CONFIG_DIR/config/sources.yaml")"
SEEDED="$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1]).get("seeded_sources", 0))' "$INIT_JSON")"
ok "Database ready ($SEEDED configured source$( [[ "$SEEDED" == "1" ]] || echo "s" ))"

NEED_COUNT="$("$PY" "$CLI" query-needs --status any --limit 1 | "$PY" -c 'import json,sys; d=json.load(sys.stdin); print(d.get("count", len(d.get("needs", []))))')"
if [[ "${NEED_COUNT:-0}" == "0" ]]; then
  DEMO_CFG="$CONFIG_DIR/config/demo_needs.yaml"
  [[ -f "$DEMO_CFG" ]] || DEMO_CFG="$REPO_ROOT/config/demo_needs.yaml"
  DEMO_JSON="$("$PY" "$CLI" seed-demo --config "$DEMO_CFG")"
  DEMO_N="$("$PY" -c 'import json,sys; d=json.loads(sys.argv[1]); print(len(d.get("inserted_ids", [])))' "$DEMO_JSON")"
  ok "Seeded $DEMO_N labeled sample needs ([DEMO SEED]) so the board is not empty"
fi

# 4. Offline end-to-end smoke test.
info ""
info "${C_GOLD}Running offline smoke test…${C_RESET}"
bash scripts/smoke_test.sh

# 5. Pick a free port (starting from the requested one).
REQUESTED_PORT="$PORT"
PORT="$("$PY" - "$PORT" <<'PY'
import socket, sys
start = int(sys.argv[1])
for port in range(start, start + 20):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        print(port)
        break
    except OSError:
        continue
    finally:
        s.close()
else:
    raise SystemExit(f"no free port near {start}")
PY
)"
if [[ "$PORT" != "$REQUESTED_PORT" ]]; then
  dim "Port $REQUESTED_PORT was busy — using $PORT instead."
fi
URL="http://127.0.0.1:$PORT"

# 6. Start the board, wait for /health, optionally open the browser.
"$PY" -m uvicorn web.app:app --host 127.0.0.1 --port "$PORT" >/dev/null 2>&1 &
SERVER_PID=$!
cleanup() {
  if [[ -n "${SERVER_PID:-}" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

HEALTHY=0
for _ in $(seq 1 60); do
  if curl -fsS "$URL/health" 2>/dev/null | grep -q '"status":"ok"'; then
    HEALTHY=1
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    break
  fi
  sleep 0.25
done
if [[ "$HEALTHY" != "1" ]]; then
  fail "The board did not start. Try running manually: $PY -m uvicorn web.app:app --host 127.0.0.1 --port $PORT"
  exit 1
fi

METRO="$(sed -n 's/^metro:[[:space:]]*//p' "$CONFIG_DIR/config/regions.yaml" 2>/dev/null | head -1)"
[[ -n "$METRO" ]] || METRO="your area"
RULE="────────────────────────────────────────────────────────────"
info ""
info "${C_GREEN}${RULE}${C_RESET}"
info "  🎁  ${C_GOLD}ToyDrive Dispatch is live!${C_RESET}"
info "${C_GREEN}${RULE}${C_RESET}"
info "  Board:     $URL"
info "  Board PIN: $BOARD_PIN"
info "  Metro:     $METRO"
info "${C_GREEN}${RULE}${C_RESET}"
info "  Claim a sample need, then explore My Claims, Test Outbox, and Security Log."
info "  Press ${C_GOLD}Ctrl-C${C_RESET} to stop."

if [[ "$OPEN_BROWSER" == "1" && -t 1 && -z "${TOYDRIVE_NO_OPEN:-}" ]]; then
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi

wait "$SERVER_PID" 2>/dev/null || true
info ""
info "Board stopped. 🎁"
