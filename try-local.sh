#!/usr/bin/env bash
# One-command local trial: create/seed the DB, run the offline smoke test,
# then start the board at http://127.0.0.1:8080 (Ctrl-C to stop).
set -euo pipefail
cd "$(dirname "$0")"
PY=python3
[[ -x .venv/bin/python ]] && PY=.venv/bin/python

export TOYDRIVE_DB_PATH="$PWD/.local/toydrive.db"
export TOYDRIVE_ICS_DIR="$PWD/.local/ics"
export BOARD_PIN="${BOARD_PIN:-1225}"
mkdir -p .local

"$PY" skills/toydrive/toydrive_cli.py init-db --seed-config config/sources.yaml
bash scripts/smoke_test.sh
echo
echo "Board: http://127.0.0.1:8080  (Board PIN: $BOARD_PIN) — Ctrl-C to stop"
exec "$PY" -m uvicorn web.app:app --host 127.0.0.1 --port 8080
