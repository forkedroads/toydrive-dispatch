#!/usr/bin/env bash
# ToyDrive Dispatch — end-to-end smoke test (no network / no real SMTP needed).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PY="$REPO_ROOT/.venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

CLI="$REPO_ROOT/skills/toydrive/toydrive_cli.py"
TMP_DIR="$(mktemp -d)"
SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

export TOYDRIVE_DB_PATH="$TMP_DIR/toydrive.db"
export TOYDRIVE_ICS_DIR="$TMP_DIR/ics"
export BOARD_PIN="1225"
export ENABLE_SCALEDOWN="false"
export TOYDRIVE_SKIP_DOTENV="1"
unset TEST_RECIPIENT_EMAIL || true

json_field() { # usage: echo "$JSON" | json_field "inserted_ids.0"
  "$PY" -c 'import json,sys
data = json.load(sys.stdin)
for part in sys.argv[1].split("."):
    data = data[int(part)] if isinstance(data, list) else data[part]
print(data)' "$1"
}

echo "  ✓ [1/8] init-db"
# Self-contained: seed a throwaway sources file with the fixture source so
# the smoke test passes on any generated config (wizard setups have no
# curated cityteam-sj source).
cat > "$TMP_DIR/sources.yaml" <<'YAML'
sources:
  - id: cityteam-sj
    name: CityTeam San Jose Holiday Giving
    url: https://www.cityteam.org/get-involved/sj-holiday-giving
    kind: html
    region: South Bay
    neighborhood: North San Jose
    enabled: true
YAML
"$PY" "$CLI" init-db --seed-config "$TMP_DIR/sources.yaml" >/dev/null

echo "  ✓ [2/8] fetch fixture"
FETCH_JSON="$("$PY" "$CLI" fetch --source-id cityteam-sj --fixture tests/fixtures/sample_cityteam.html)"
CHANGED="$(echo "$FETCH_JSON" | json_field changed_sources)"
[[ "$CHANGED" != "[]" ]] || { echo "FAIL: expected changed source from fixture"; exit 1; }

echo "  ✓ [3/8] upsert need"
UPSERT_JSON="$(cat <<'JSON' | "$PY" "$CLI" upsert-needs --stdin-json
[
  {
    "source_id": "cityteam-sj",
    "title": "Unwrapped STEM kits and board games for teens",
    "category": "toy",
    "age_group": "teens",
    "urgency": "high",
    "description": "Smoke test need from sample_cityteam.html fixture.",
    "location_name": "CityTeam San Jose",
    "address": "1297 North 13th Street, San Jose, CA 95112",
    "hours_text": "Mon-Fri 09:00-16:00; Sat 10:00-14:00",
    "deadline_iso": "2026-12-22",
    "action_url": "https://www.cityteam.org/get-involved/sj-holiday-giving",
    "quantity_needed": 1
  }
]
JSON
)"
NEED_ID="$(echo "$UPSERT_JSON" | json_field inserted_ids.0)"

echo "  ✓ [4/8] claim need #$NEED_ID"
CLAIM_JSON="$("$PY" "$CLI" claim --need-id "$NEED_ID" --claimer "Smoke Tester" --qty 1)"
CLAIM_ID="$(echo "$CLAIM_JSON" | json_field claim_id)"

echo "  ✓ [5/8] make-ics"
ICS_JSON="$("$PY" "$CLI" make-ics --need-id "$NEED_ID")"
ICS_PATH="$(echo "$ICS_JSON" | json_field ics_path)"
[[ -f "$ICS_PATH" ]] || { echo "FAIL: ics file missing at $ICS_PATH"; exit 1; }
grep -q "BEGIN:VCALENDAR" "$ICS_PATH" || { echo "FAIL: invalid ics"; exit 1; }
grep -q "TRIGGER:-PT24H" "$ICS_PATH" || { echo "FAIL: missing VALARM"; exit 1; }

echo "  ✓ [6/8] create draft (no send)"
DRAFT_JSON="$("$PY" "$CLI" create-draft --need-id "$NEED_ID" \
  --intended-org "CityTeam San Jose" \
  --intended-contact "holiday@cityteam.org" \
  --subject "Volunteer inquiry for holiday toy drive" \
  --body "Hello CityTeam team, I would like to volunteer for the holiday toy drive.")"
DRAFT_ID="$(echo "$DRAFT_JSON" | json_field draft_id)"
[[ "$DRAFT_ID" -ge 1 ]] || { echo "FAIL: draft not created"; exit 1; }

echo "  ✓ [7/8] start web board + verify GET /health"
PORT="$("$PY" -c 'import socket
s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
"$PY" -m uvicorn web.app:app --host 127.0.0.1 --port "$PORT" >"$TMP_DIR/uvicorn.log" 2>&1 &
SERVER_PID=$!
HEALTH=""
for _ in $(seq 1 40); do
  if HEALTH="$(curl -fsS "http://127.0.0.1:$PORT/health" 2>/dev/null)"; then
    break
  fi
  sleep 0.25
done
[[ -n "$HEALTH" ]] || { echo "FAIL: /health did not respond"; cat "$TMP_DIR/uvicorn.log"; exit 1; }
echo "$HEALTH" | grep -q '"status":"ok"' || { echo "FAIL: bad /health: $HEALTH"; exit 1; }

echo "  ✓ [8/8] verify board renders and .ics downloads"
curl -fsS "http://127.0.0.1:$PORT/?tab=needs" | grep -q "Unwrapped STEM kits" || { echo "FAIL: board missing need"; exit 1; }
curl -fsS -D "$TMP_DIR/ics_headers.txt" -o "$TMP_DIR/download.ics" "http://127.0.0.1:$PORT/needs/$NEED_ID/calendar.ics"
grep -qi "content-type: text/calendar" "$TMP_DIR/ics_headers.txt" || { echo "FAIL: ics content-type"; exit 1; }
grep -q "BEGIN:VCALENDAR" "$TMP_DIR/download.ics" || { echo "FAIL: downloaded ics invalid"; exit 1; }

echo "  ✓ SMOKE TEST PASSED (need=$NEED_ID claim=$CLAIM_ID draft=$DRAFT_ID)"
