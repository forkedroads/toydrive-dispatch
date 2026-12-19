#!/usr/bin/env bash
# ToyDrive Dispatch — InstaBox Linux VM bootstrap (Ubuntu/Debian, 4 vCPU / 8 GiB).
# Run on the InstaBox VM from the repo root:  sudo bash scripts/bootstrap_instabox.sh
#
# MANUAL STEPS (cannot be scripted):
#   1. In InstaBox machine settings: DISABLE inactivity auto-pause (keeps cron alive 24/7).
#   2. Publish ONLY port 8080 as an InstaBox HTTPS port; put that URL in .env PUBLIC_BOARD_URL.
#      NEVER publish the OpenClaw Gateway port (bound to 127.0.0.1 / Tailscale only).
#   3. Install Tailscale on the VM and your Android phone, sign into the same tailnet.
#   4. Fill .env (chmod 600) with API keys, Telegram token, SMTP app password, etc.
#   5. Run scripts/register_automations.sh and pair the OpenClaw Android app over Tailscale.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="${APP_USER:-forkedroads}"
DATA_DIR="/data"
ICS_DIR="/data/ics"

log() { echo "==> $*"; }

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run with sudo: sudo bash scripts/bootstrap_instabox.sh" >&2
  exit 1
fi

log "Installing system packages (Python, curl, git, ca-certificates)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip curl git ca-certificates gnupg

log "Installing uv (if missing)"
if ! command -v uv >/dev/null 2>&1; then
  curl -fsSL https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  if [[ -x /root/.local/bin/uv ]]; then
    ln -sf /root/.local/bin/uv /usr/local/bin/uv
  fi
fi

log "Installing Node.js 22+ (if missing)"
if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 22 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi

log "Installing OpenClaw (if missing)"
if ! command -v openclaw >/dev/null 2>&1; then
  curl -fsSL https://openclaw.ai/install.sh | bash
  if [[ -x /root/.openclaw/bin/openclaw ]]; then
    ln -sf /root/.openclaw/bin/openclaw /usr/local/bin/openclaw
  fi
fi

log "Creating /data and /data/ics owned by ${APP_USER}"
mkdir -p "$DATA_DIR" "$ICS_DIR"
if id "$APP_USER" >/dev/null 2>&1; then
  chown -R "$APP_USER:$APP_USER" "$DATA_DIR"
fi

log "Creating Python virtualenv and installing ToyDrive Dispatch"
cd "$REPO_ROOT"
if [[ ! -d .venv ]]; then
  uv venv .venv --python python3
fi
uv pip install --python .venv/bin/python -e ".[dev]"

if [[ ! -f .env ]]; then
  log "Creating .env from .env.example (EDIT IT before going live)"
  cp .env.example .env
  chmod 600 .env
  if id "$APP_USER" >/dev/null 2>&1; then
    chown "$APP_USER:$APP_USER" .env
  fi
fi
chmod 600 .env

log "Initializing SQLite database + seeding 14 Bay Area sources"
set -a; source .env; set +a
.venv/bin/python skills/toydrive/toydrive_cli.py init-db --seed-config config/sources.yaml

log "Installing systemd units"
cp systemd/openclaw-gateway.service /etc/systemd/system/openclaw-gateway.service
cp systemd/toydrive-web.service /etc/systemd/system/toydrive-web.service
systemctl daemon-reload
systemctl enable toydrive-web.service openclaw-gateway.service

log "Bootstrap complete. Next steps:"
cat <<'EOF'
  1. Edit /workspace/toydrive-dispatch/.env (chmod 600) with keys, Telegram token,
     SMTP relay credentials (Brevo), and PUBLIC_BOARD_URL from the InstaBox published HTTPS port (8080 only).
  2. openclaw onboard --auth-choice nvidia-api-key --nvidia-api-key "$NVIDIA_API_KEY"
     (and configure Gemini fallback + Telegram channel restricted to your user ID).
  3. Copy skills/toydrive/SKILL.md into the OpenClaw skills directory and enable the toydrive skill.
  4. Apply openshell/policy.yaml (see openshell/setup-openshell.md).
  5. sudo systemctl start toydrive-web.service openclaw-gateway.service
  6. bash scripts/register_automations.sh
  7. Install Tailscale on VM + Android phone; pair the OpenClaw Android app over Tailscale.
EOF
