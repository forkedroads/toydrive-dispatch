#!/usr/bin/env bash
# ToyDrive Dispatch — one-command setup.
#
# First run bootstraps a private .venv (installing uv only with your consent
# when no Python 3.11+ is available), then launches the setup wizard:
#   ./setup.sh                 # interactive questionnaire
#   ./setup.sh --defaults      # non-interactive demo answers
#   ./setup.sh --answers FILE  # non-interactive answers JSON
#   ./setup.sh --bootstrap-only  # just create .venv + install dependencies
#   ./setup.sh --help          # wizard options
set -euo pipefail
cd "$(dirname "$0")"
REPO_ROOT="$PWD"

BOOTSTRAP_ONLY=0
SKIP_DEPS=0
ASSUME_YES=0
WIZARD_ARGS=()

for arg in "$@"; do
  case "$arg" in
    --bootstrap-only) BOOTSTRAP_ONLY=1 ;;
    --skip-deps) SKIP_DEPS=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    *) WIZARD_ARGS+=("$arg") ;;
  esac
done

if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
  C_RESET=$'\033[0m'; C_RED=$'\033[1;31m'; C_GREEN=$'\033[1;32m'; C_DIM=$'\033[2m'
else
  C_RESET=""; C_RED=""; C_GREEN=""; C_DIM=""
fi
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
fail() { printf '%s✗ %s%s\n' "$C_RED" "$*" "$C_RESET" >&2; }
dim()  { printf '%s%s%s\n' "$C_DIM" "$*" "$C_RESET"; }

VENV_PY="$REPO_ROOT/.venv/bin/python"

deps_ok() {
  [[ -x "$VENV_PY" ]] || return 1
  "$VENV_PY" - <<'PY' >/dev/null 2>&1
import bs4, cryptography, fastapi, httpx, jinja2, rich, uvicorn, yaml  # noqa: F401
PY
}

find_python() {
  local cand
  for cand in python3 python3.13 python3.12 python3.11; do
    if command -v "$cand" >/dev/null 2>&1 \
      && "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
      command -v "$cand"
      return 0
    fi
  done
  return 1
}

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  local cand
  for cand in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [[ -x "$cand" ]]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

# Show help immediately without bootstrapping .venv first.
for arg in "$@"; do
  if [[ "$arg" == "--help" || "$arg" == "-h" ]]; then
    sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
    printf '\nBootstrap flags: --bootstrap-only, --skip-deps, --yes (allow automatic uv install)\n\n'
    PY="$(find_python || command -v python3 || true)"
    if [[ -n "$PY" ]]; then
      exec "$PY" -m setup.wizard --help
    fi
    exit 0
  fi
done

confirm() { # prompt, default_yes(1/0)
  local prompt="$1" default_yes="${2:-1}" reply=""
  if [[ "$ASSUME_YES" == "1" ]]; then return 0; fi
  if [[ ! -t 0 ]]; then return 1; fi
  local suffix="[Y/n]"
  [[ "$default_yes" == "1" ]] || suffix="[y/N]"
  while true; do
    read -r -p "$prompt $suffix " reply || true
    reply="$(printf '%s' "$reply" | tr '[:upper:]' '[:lower:]')"
    case "$reply" in
      "") [[ "$default_yes" == "1" ]] && return 0 || return 1 ;;
      y|yes) return 0 ;;
      n|no) return 1 ;;
      *) fail "Please answer 'y' or 'n'." ;;
    esac
  done
}

install_uv() {
  say "uv (fast Python package manager) is not installed."
  if confirm "Install uv now with the official installer (https://astral.sh/uv)?" 1; then
    if ! command -v curl >/dev/null 2>&1; then
      fail "curl is required to install uv automatically. Install curl or uv, then re-run ./setup.sh."
      return 1
    fi
    dim "Downloading uv…"
    curl -fsSL https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    if find_uv >/dev/null 2>&1; then
      ok "uv installed."
      return 0
    fi
    fail "uv installed but could not be found on PATH. Open a new terminal and re-run ./setup.sh."
    return 1
  fi
  fail "uv is required when Python 3.11+ is not installed. See https://docs.astral.sh/uv/ and re-run."
  return 1
}

if ! deps_ok; then
  if [[ "$SKIP_DEPS" == "1" ]]; then
    fail "Python environment is not ready (.venv missing or dependencies incomplete). Re-run without --skip-deps."
    exit 1
  fi

  say ""
  say "Setting up the Python environment (first run only)…"
  PY="$(find_python || true)"
  UV_BIN="$(find_uv || true)"
  PY_LABEL=""
  if [[ -n "$PY" ]]; then
    PY_LABEL="$("$PY" -c 'import sys; print("Python %d.%d.%d" % sys.version_info[:3])' 2>/dev/null || printf '%s' "$PY")"
  fi
  BOOT_LOG="$(mktemp "${TMPDIR:-/tmp}/toydrive-bootstrap.XXXXXX")"
  trap 'rm -f "$BOOT_LOG"' EXIT

  if [[ -z "$PY" && -z "$UV_BIN" ]]; then
    if [[ "$ASSUME_YES" == "1" || -t 0 ]]; then
      install_uv || exit 1
      UV_BIN="$(find_uv || true)"
    else
      fail "Python 3.11+ (or uv) is required. Install Python 3.11+ or uv, then re-run ./setup.sh."
      exit 1
    fi
  fi

  if [[ ! -x "$VENV_PY" ]]; then
    if [[ -n "$UV_BIN" ]]; then
      if [[ -n "$PY" ]]; then
        dim "Creating .venv with ${PY_LABEL}…"
        if ! "$UV_BIN" venv .venv --python "$PY" >"$BOOT_LOG" 2>&1; then
          cat "$BOOT_LOG" >&2
          fail "Could not create .venv. See the output above."
          exit 1
        fi
      else
        dim "No Python 3.11+ found; letting uv provision Python 3.12 for .venv…"
        if ! "$UV_BIN" venv .venv --python 3.12 >"$BOOT_LOG" 2>&1; then
          cat "$BOOT_LOG" >&2
          fail "Could not provision Python 3.12 with uv. See the output above."
          exit 1
        fi
      fi
    elif [[ -n "$PY" ]]; then
      dim "Creating .venv with ${PY_LABEL}…"
      if ! "$PY" -m venv .venv >"$BOOT_LOG" 2>&1; then
        cat "$BOOT_LOG" >&2
        fail "Could not create .venv (on Debian/Ubuntu: sudo apt-get install python3-venv, or install uv)."
        exit 1
      fi
    fi
  fi

  if [[ ! -x "$VENV_PY" ]]; then
    fail "Failed to create .venv. Install uv (https://docs.astral.sh/uv/) and re-run ./setup.sh."
    exit 1
  fi

  dim "Installing ToyDrive Dispatch and dependencies…"
  if [[ -n "$UV_BIN" ]]; then
    if ! "$UV_BIN" pip install --python "$VENV_PY" -e ".[dev]" >"$BOOT_LOG" 2>&1; then
      cat "$BOOT_LOG" >&2
      fail "Dependency installation failed. See the output above."
      exit 1
    fi
  else
    "$VENV_PY" -m pip install --quiet --upgrade pip >"$BOOT_LOG" 2>&1 || true
    if ! "$VENV_PY" -m pip install --quiet -e ".[dev]" >"$BOOT_LOG" 2>&1; then
      cat "$BOOT_LOG" >&2
      fail "Dependency installation failed. See the output above."
      exit 1
    fi
  fi

  if ! deps_ok; then
    fail "Dependency installation did not complete. Run: $VENV_PY -m pip install -e '.[dev]'"
    exit 1
  fi
  rm -f "$BOOT_LOG"
  ok "Python environment ready (.venv)."
fi

if [[ "$BOOTSTRAP_ONLY" == "1" ]]; then
  exit 0
fi

if [[ ${#WIZARD_ARGS[@]} -gt 0 ]]; then
  exec "$VENV_PY" -m setup.wizard "${WIZARD_ARGS[@]}"
else
  exec "$VENV_PY" -m setup.wizard
fi
