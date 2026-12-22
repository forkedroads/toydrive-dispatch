#!/usr/bin/env bash
# ToyDrive Dispatch — InstaBox Linux VM bootstrap (Ubuntu/Debian, 4 vCPU / 8 GiB).
# Run on the VM from the repo root:  sudo bash scripts/bootstrap_instabox.sh
#
# Parameterized and idempotent: user/home/repo paths come from the environment
# (or the sudo caller), existing installs are reused, and .env / keys / DB are
# never overwritten. Usually invoked automatically by `./setup.sh --deploy instabox`.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    exec sudo bash "$0" "$@"
  fi
  echo "Please run as root or with sudo: sudo bash scripts/bootstrap_instabox.sh" >&2
  exit 1
fi

APP_USER="${APP_USER:-${SUDO_USER:-$(id -un)}}"
if ! id "$APP_USER" >/dev/null 2>&1; then
  echo "APP_USER '$APP_USER' does not exist on this VM." >&2
  exit 1
fi
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6 || true)"
[[ -n "$APP_HOME" ]] || APP_HOME="/data/home"
DATA_DIR="/data"
ICS_DIR="/data/ics"

log()  { echo "==> $*"; }
warn() { echo "WARN: $*" >&2; }

log "Bootstrapping for user '$APP_USER' (home $APP_HOME, repo $REPO_ROOT)"

log "Installing system packages (Python, curl, git, ca-certificates)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip curl git ca-certificates gnupg

log "Installing uv (if missing)"
if ! command -v uv >/dev/null 2>&1; then
  curl -fsSL https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  for cand in /root/.local/bin/uv "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [[ -x "$cand" ]]; then ln -sf "$cand" /usr/local/bin/uv; break; fi
  done
fi

log "Installing Node.js 22+ (if missing)"
if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 22 ]]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi

log "Installing OpenClaw (if missing)"
if ! command -v openclaw >/dev/null 2>&1; then
  curl -fsSL https://openclaw.ai/install.sh | bash
  for cand in /root/.openclaw/bin/openclaw /root/.local/bin/openclaw "$HOME/.openclaw/bin/openclaw" "$HOME/.local/bin/openclaw"; do
    if [[ -x "$cand" ]]; then ln -sf "$cand" /usr/local/bin/openclaw; break; fi
  done
fi
OPENCLAW_BIN="$(command -v openclaw || true)"
if [[ -z "$OPENCLAW_BIN" ]]; then
  for cand in "$APP_HOME/.local/bin/openclaw" "$APP_HOME/.openclaw/bin/openclaw" /usr/local/bin/openclaw; do
    if [[ -x "$cand" ]]; then OPENCLAW_BIN="$cand"; break; fi
  done
fi
if [[ -z "$OPENCLAW_BIN" ]]; then
  OPENCLAW_BIN="/usr/local/bin/openclaw"
  warn "OpenClaw binary not found after install; systemd unit will use $OPENCLAW_BIN."
fi

log "Preparing $DATA_DIR and $ICS_DIR owned by $APP_USER"
mkdir -p "$DATA_DIR" "$ICS_DIR"
chown -R "$APP_USER:$APP_USER" "$DATA_DIR" "$REPO_ROOT"

log "Creating Python virtualenv and installing ToyDrive Dispatch as $APP_USER"
runuser -u "$APP_USER" -- env HOME="$APP_HOME" PATH="/usr/local/bin:/usr/bin:/bin:$APP_HOME/.local/bin" bash -lc "
  set -euo pipefail
  cd '$REPO_ROOT'
  if [[ ! -x .venv/bin/python ]]; then
    if command -v uv >/dev/null 2>&1; then uv venv .venv --python python3 >/dev/null
    else python3 -m venv .venv; fi
  fi
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -e '.[dev]' >/dev/null
  else
    .venv/bin/python -m pip install --quiet -e '.[dev]'
  fi
"

if [[ ! -f "$REPO_ROOT/.env" ]]; then
  log "No .env found; creating one from .env.example (prefer running ./setup.sh first)"
  cp "$REPO_ROOT/.env.example" "$REPO_ROOT/.env"
fi
chmod 600 "$REPO_ROOT/.env"
chown "$APP_USER:$APP_USER" "$REPO_ROOT/.env"
if [[ -d "$REPO_ROOT/keys" ]]; then
  chown -R "$APP_USER:$APP_USER" "$REPO_ROOT/keys"
  find "$REPO_ROOT/keys" -type f -exec chmod 600 {} + 2>/dev/null || true
fi

log "Initializing SQLite database + seeding configured sources"
runuser -u "$APP_USER" -- env HOME="$APP_HOME" TOYDRIVE_CONFIG_DIR="$REPO_ROOT" \
  "$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/skills/toydrive/toydrive_cli.py" \
  init-db --seed-config "$REPO_ROOT/config/sources.yaml" >/dev/null

log "Installing NVIDIA OpenShell (v0.1.12) + workload image (best effort)"
if command -v loginctl >/dev/null 2>&1; then
  loginctl enable-linger "$APP_USER" >/dev/null 2>&1 || true
fi
if ! command -v openshell >/dev/null 2>&1 && [[ ! -x "$APP_HOME/.local/bin/openshell" ]]; then
  runuser -u "$APP_USER" -- env HOME="$APP_HOME" bash -lc '
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
    export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
    curl -LsSf https://raw.githubusercontent.com/NVIDIA/OpenShell/main/install.sh | OPENSHELL_VERSION=v0.1.12 sh
  ' || warn "OpenShell install failed; the board still works and you can install OpenShell later."
fi
if command -v docker >/dev/null 2>&1 && [[ -f "$REPO_ROOT/openshell/Dockerfile.sandbox" ]]; then
  docker build -t toydrive-sandbox:latest -f "$REPO_ROOT/openshell/Dockerfile.sandbox" "$REPO_ROOT/openshell" >/dev/null \
    || warn "Could not build toydrive-sandbox image; check Docker and rebuild with: docker build -t toydrive-sandbox:latest -f openshell/Dockerfile.sandbox openshell"
else
  warn "Docker not found; skipping OpenShell workload image build."
fi
if [[ -x "$OPENCLAW_BIN" || -n "$(command -v openclaw || true)" ]]; then
  runuser -u "$APP_USER" -- env HOME="$APP_HOME" bash -lc "
    '$OPENCLAW_BIN' plugins install @openclaw/openshell-sandbox >/dev/null 2>&1 || true
  " || true
fi

log "Rendering systemd units for $APP_USER at $REPO_ROOT"
render_unit() {
  local src="$1" dest="$2"
  sed -e "s|__APP_USER__|${APP_USER}|g" \
      -e "s|__REPO_DIR__|${REPO_ROOT}|g" \
      -e "s|__APP_HOME__|${APP_HOME}|g" \
      -e "s|__OPENCLAW_BIN__|${OPENCLAW_BIN}|g" \
      "$src" > "$dest"
  chmod 644 "$dest"
}
render_unit "$REPO_ROOT/systemd/toydrive-web.service" /etc/systemd/system/toydrive-web.service
render_unit "$REPO_ROOT/systemd/openclaw-gateway.service" /etc/systemd/system/openclaw-gateway.service
systemctl daemon-reload
systemctl enable toydrive-web.service openclaw-gateway.service >/dev/null 2>&1 || true
systemctl restart toydrive-web.service || warn "Could not start toydrive-web.service yet."
if [[ -f "$APP_HOME/.openclaw/openclaw.json" ]]; then
  systemctl restart openclaw-gateway.service || warn "Could not restart openclaw-gateway.service."
else
  log "OpenClaw config not installed yet; the deploy step will install the workspace + model config, then restart the gateway."
fi

log "Bootstrap complete for $APP_USER."
cat <<'EOF'
  Remaining (manual/guided) steps:
  - Tailscale/VPN: reuse an existing tailnet if present; otherwise install Tailscale on the VM + phone,
    run `sudo tailscale up --hostname=<machine>`, enable HTTPS certs, set gateway.tailscale.mode=serve
    (never Funnel), and pair the OpenClaw Android app with `openclaw qr`.
  - Free-plan machines pause after 30 min idle: use `bash scripts/keepalive.sh` while demoing.
EOF
