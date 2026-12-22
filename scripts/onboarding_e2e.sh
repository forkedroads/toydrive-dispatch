#!/usr/bin/env bash
# Fresh-clone onboarding rehearsal — safe for an existing deployment.
#
# Copies only tracked/unignored files into a temp directory, runs with an
# isolated empty HOME + minimal PATH (no existing .venv, .env, keys/, uv
# cache, or ~/.openclaw), then exercises setup.sh + try-local.sh end-to-end.
# Your real .env, keys/, database, and ~/.openclaw are never touched.
#
# Usage:
#   bash scripts/onboarding_e2e.sh                # automated (--answers JSON, no TTY)
#   bash scripts/onboarding_e2e.sh --interactive  # scripted interactive wizard via PTY
#   bash scripts/onboarding_e2e.sh --keep         # keep temp dir + logs for inspection
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="auto"
KEEP=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --interactive) MODE="interactive"; shift ;;
    --keep) KEEP=1; shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  C_RESET=$'\033[0m'; C_GREEN=$'\033[1;32m'; C_RED=$'\033[1;31m'; C_GOLD=$'\033[1;33m'
else
  C_RESET=""; C_GREEN=""; C_RED=""; C_GOLD=""
fi
pass() { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
fail() { printf '%s✗ %s%s\n' "$C_RED" "$*" "$C_RESET" >&2; exit 1; }
step() { printf '\n%s== %s ==%s\n' "$C_GOLD" "$*" "$C_RESET"; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/toydrive-onboarding.XXXXXX")"
cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then
    printf '\nLogs kept in: %s\n' "$TMP"
  else
    rm -rf "$TMP"
  fi
}
trap cleanup EXIT

FRESH_HOME="$TMP/home"
CLEAN_REPO="$TMP/repo"
mkdir -p "$FRESH_HOME" "$CLEAN_REPO"
MIN_PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin"

stat_mode() { # portable octal permissions
  if [[ "$(uname -s)" == "Darwin" ]]; then stat -f '%Lp' "$1"; else stat -c '%a' "$1"; fi
}

snapshot_state() {
  local out="$1"
  {
    echo "## git status"
    git -C "$REPO_ROOT" status --porcelain 2>/dev/null || true
    echo "## repo secrets/runtime state"
    for path in "$REPO_ROOT/.env" "$REPO_ROOT"/keys/* "$REPO_ROOT/.local/toydrive.db"; do
      [[ -f "$path" ]] || continue
      [[ "$(basename "$path")" == ".gitkeep" ]] && continue
      if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$path" 2>/dev/null || true
      else
        sha256sum "$path" 2>/dev/null || true
      fi
    done
    echo "## ~/.openclaw config files"
    if [[ -d "$HOME/.openclaw" ]]; then
      find "$HOME/.openclaw" -maxdepth 2 -type f \( -name '*.json' -o -name '*.md' \) -print 2>/dev/null | LC_ALL=C sort | while IFS= read -r f; do
        if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$f"; else sha256sum "$f"; fi
      done
    fi
  } > "$out"
}

step "Snapshot existing state (must stay untouched)"
snapshot_state "$TMP/before.state"
pass "Snapshot saved"

step "Copy clean working tree to isolated temp directory"
(cd "$REPO_ROOT" && git ls-files -z -co --exclude-standard | xargs -0 tar -cf -) | (cd "$CLEAN_REPO" && tar -xf -)
[[ ! -e "$CLEAN_REPO/.env" ]] || fail "copy unexpectedly contains .env"
[[ ! -d "$CLEAN_REPO/.venv" ]] || fail "copy unexpectedly contains .venv"
[[ ! -e "$CLEAN_REPO/.local" ]] || fail "copy unexpectedly contains .local"
if compgen -G "$CLEAN_REPO/keys/*" | grep -qv '\.gitkeep$' 2>/dev/null; then
  fail "copy unexpectedly contains secret key files"
fi
pass "Clean copy ready at $CLEAN_REPO (no .venv, .env, keys, or DB)"

run_fresh() { # run a command with isolated HOME/PATH (no inherited secrets)
  env -i HOME="$FRESH_HOME" PATH="$MIN_PATH" TERM="xterm-256color" LANG="en_US.UTF-8" "$@"
}

step "Run onboarding as a brand-new user (mode: $MODE)"
START_TS=$(date +%s)
if [[ "$MODE" == "interactive" ]]; then
  python3 "$CLEAN_REPO/scripts/onboarding_pty.py" \
    --cwd "$CLEAN_REPO" --log "$TMP/setup-interactive.log" --timeout 300 -- \
    env -i HOME="$FRESH_HOME" PATH="$MIN_PATH" TERM="xterm-256color" LANG="en_US.UTF-8" \
    ./setup.sh > "$TMP/setup.log" 2>&1 || { cat "$TMP/setup.log"; fail "interactive setup failed"; }
  grep -q "Step 8/8" "$TMP/setup.log" || { cat "$TMP/setup.log"; fail "wizard did not reach review step"; }
  grep -q "You're all set" "$TMP/setup.log" || { cat "$TMP/setup.log"; fail "wizard did not print final panel"; }
  grep -q "Database ready" "$TMP/setup.log" || { cat "$TMP/setup.log"; fail "database was not created"; }
  EXPECTED_NAME="Your Name"
  EXPECTED_REGION="Austin"
else
  cat > "$TMP/answers.json" <<'JSON'
{
  "display_name": "Alex Newcomer",
  "metro": "Austin, TX",
  "state": "TX",
  "home_area": "East Austin, TX",
  "timezone": "America/Chicago",
  "personality": "warm",
  "regions": [
    {"name": "Central Austin", "city": "Austin", "lat": 30.2672, "lng": -97.7431, "radius_m": 20000}
  ],
  "eventbrite_cities": ["Austin"],
  "extra_sources": [
    {"name": "Austin Sample Toy Drive", "url": "https://example.org/austin-toy-drive"}
  ],
  "models": {"preset": "skip"},
  "test_recipient_email": "newcomer@example.com",
  "deploy": "local"
}
JSON
  if ! (cd "$CLEAN_REPO" && run_fresh ./setup.sh --yes --answers "$TMP/answers.json" --init-db) > "$TMP/setup.log" 2>&1; then
    cat "$TMP/setup.log"; fail "setup.sh failed"
  fi
  grep -q "Database ready" "$TMP/setup.log" || { cat "$TMP/setup.log"; fail "database was not created"; }
  EXPECTED_NAME="Alex Newcomer"
  EXPECTED_REGION="Central Austin"
fi
SETUP_SECS=$(( $(date +%s) - START_TS ))

[[ -x "$CLEAN_REPO/.venv/bin/python" ]] || fail ".venv was not bootstrapped"
[[ -f "$CLEAN_REPO/.env" ]] || fail ".env missing"
[[ -f "$CLEAN_REPO/.local/toydrive.db" ]] || fail "SQLite DB missing"
for rel in config/preferences.yaml config/regions.yaml config/sources.yaml SOUL.md IDENTITY.md openclaw.models.json openshell/policy.yaml; do
  [[ -f "$CLEAN_REPO/$rel" ]] || fail "$rel missing"
done
if [[ "$MODE" == "auto" ]]; then
  grep -q "example.org" "$CLEAN_REPO/openshell/policy.yaml" || fail "generated policy missing user's local source host"
fi
grep -q "www.cityteam.org" "$CLEAN_REPO/openshell/policy.yaml" && fail "generated policy still contains Bay Area example hosts" || true
grep -q "TOYDRIVE_TIMEZONE=America/Chicago" "$CLEAN_REPO/.env" || fail ".env missing configured timezone"
grep -q "$EXPECTED_NAME" "$CLEAN_REPO/config/preferences.yaml" || fail "generated preferences missing expected name"
grep -q "metro: Austin" "$CLEAN_REPO/config/regions.yaml" || fail "generated regions not for Austin"
grep -q "state: TX" "$CLEAN_REPO/config/regions.yaml" || fail "generated regions missing state TX"
grep -q "America/Chicago" "$CLEAN_REPO/config/preferences.yaml" || fail "timezone not applied"
[[ "$(stat_mode "$CLEAN_REPO/.env")" == "600" ]] || fail ".env is not chmod 600"
if compgen -G "$CLEAN_REPO/keys/*" | grep -qv '\.gitkeep$' 2>/dev/null; then
  fail "secret key files were created despite no keys being provided"
fi
pass "setup.sh finished in ${SETUP_SECS}s: .venv + config + DB + sample needs ready"

step "Run ./try-local.sh and exercise the board"
PORT="$("$CLEAN_REPO/.venv/bin/python" -c 'import socket
s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
(
  cd "$CLEAN_REPO"
  exec env -i HOME="$FRESH_HOME" PATH="$MIN_PATH" TERM="xterm-256color" LANG="en_US.UTF-8" \
    ./try-local.sh --no-open --port "$PORT"
) > "$TMP/try-local.log" 2>&1 &
SERVER_PID=$!
HEALTHY=0
for _ in $(seq 1 120); do
  if curl -fsS "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"status":"ok"'; then
    HEALTHY=1; break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
  sleep 0.25
done
if [[ "$HEALTHY" != "1" ]]; then
  cat "$TMP/try-local.log"
  kill -TERM "$SERVER_PID" 2>/dev/null || true
  fail "try-local board did not become healthy"
fi
BOARD_HTML="$TMP/board.html"
curl -fsS "http://127.0.0.1:$PORT/" -o "$BOARD_HTML"
grep -q "All Austin" "$BOARD_HTML" || fail "board missing 'All Austin' region pill"
grep -q "$EXPECTED_REGION" "$BOARD_HTML" || fail "board missing wizard region '$EXPECTED_REGION'"
grep -q "DEMO SEED" "$BOARD_HTML" || fail "board has no labeled sample needs"
grep -Eq "Austin(, TX)? holiday needs" "$BOARD_HTML" || fail "board tagline not using wizard metro"
CLAIM_HTML="$TMP/claim.html"
curl -fsS -X POST "http://127.0.0.1:$PORT/claims" -H 'HX-Request: true' \
  -d 'need_id=1&claimer_name=Board+User&qty=1&pin=1225' -o "$CLAIM_HTML"
grep -q "Claimed 1" "$CLAIM_HTML" || fail "claiming a sample need via the board failed"
curl -fsS "http://127.0.0.1:$PORT/needs/1/calendar.ics" | grep -q "BEGIN:VCALENDAR" || fail ".ics download failed"
grep -q "SMOKE TEST PASSED" "$TMP/try-local.log" || fail "smoke test did not pass inside try-local"
kill -TERM "$SERVER_PID" 2>/dev/null || true
for _ in $(seq 1 30); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.1; done
kill -KILL "$SERVER_PID" 2>/dev/null || true
wait "$SERVER_PID" 2>/dev/null || true
# Check the live card after shutdown so the log is fully flushed (avoids a race).
grep -q "ToyDrive Dispatch is live" "$TMP/try-local.log" || { cat "$TMP/try-local.log"; fail "try-local did not print the live card"; }
grep -q "Port 8080 was busy" "$TMP/try-local.log" && fail "try-local printed a false port-conflict message"
pass "Board healthy: Austin regions, sample needs, claim + .ics work, smoke test passed"

if [[ "$MODE" == "auto" ]]; then
  step "Re-run safety: idempotent + backup"
  if ! (cd "$CLEAN_REPO" && run_fresh ./setup.sh --yes --answers "$TMP/answers.json") > "$TMP/setup-rerun.log" 2>&1; then
    cat "$TMP/setup-rerun.log"; fail "idempotent re-run failed"
  fi
  grep -q "already up to date" "$TMP/setup-rerun.log" || { cat "$TMP/setup-rerun.log"; fail "re-run was not idempotent"; }
  "$CLEAN_REPO/.venv/bin/python" - "$TMP/answers.json" "$TMP/answers-changed.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
data["display_name"] = "Alex Updated"
json.dump(data, open(sys.argv[2], "w"))
PY
  if ! (cd "$CLEAN_REPO" && run_fresh ./setup.sh --yes --answers "$TMP/answers-changed.json") > "$TMP/setup-backup.log" 2>&1; then
    cat "$TMP/setup-backup.log"; fail "changed re-run failed"
  fi
  grep -q "Saved previous versions" "$TMP/setup-backup.log" || { cat "$TMP/setup-backup.log"; fail "re-run did not back up changed files"; }
  grep -rq "Alex Newcomer" "$CLEAN_REPO/.local/setup-backups" || fail "backup does not contain previous preferences"
  grep -q "Alex Updated" "$CLEAN_REPO/config/preferences.yaml" || fail "updated name not written"
  pass "Re-run is idempotent; changed answers back up the old files first"
fi

step "Verify existing deployment state was untouched"
snapshot_state "$TMP/after.state"
if ! diff -u "$TMP/before.state" "$TMP/after.state" > "$TMP/state.diff"; then
  cat "$TMP/state.diff"
  fail "existing repo/~/.openclaw state changed during rehearsal!"
fi
pass "Existing .env, keys/, DB, ~/.openclaw and git status are byte-for-byte unchanged"

printf '\n%s🎁 ONBOARDING REHEARSAL PASSED%s (mode: %s, total: %ss)\n' \
  "$C_GREEN" "$C_RESET" "$MODE" "$(( $(date +%s) - START_TS ))"
if [[ "$KEEP" == "1" ]]; then
  printf 'Logs: %s/setup.log, %s/try-local.log\n' "$TMP" "$TMP"
fi
