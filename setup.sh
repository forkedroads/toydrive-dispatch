#!/usr/bin/env bash
# ToyDrive Dispatch setup wizard: ./setup.sh [--answers answers.json --out DIR]
set -euo pipefail
cd "$(dirname "$0")"
PY=python3
[[ -x .venv/bin/python ]] && PY=.venv/bin/python
exec "$PY" -m setup.wizard "$@"
