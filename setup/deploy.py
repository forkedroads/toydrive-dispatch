"""Deployment helpers: OpenClaw workspace/plugin install + InstaBox deploy.

Two opt-in targets beyond the local board:

* ``install_workspace`` — installs the ToyDrive skill/plugin files, SOUL/IDENTITY,
  config, and the generated model fragment into an OpenClaw home
  (``~/.openclaw`` by default), backing up ``openclaw.json`` before merging.
* ``deploy_instabox`` — check-first deployment to an InstaBox machine using the
  official CLI (``instabox`` or ``npx -y instabox@latest``): guides machine
  creation, inspects what already exists, backs up remote .env/keys, pushes a
  clean repo + generated config, runs the parameterized VM bootstrap, installs
  the workspace/plugin, publishes only port 8080 as a private link, and checks
  health. Existing Tailscale/OpenClaw installs are detected and reused.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
REMOTE_DIR = "/data/home/toydrive-dispatch"
REMOTE_HOME = "/data/home"
REMOTE_OPENCLAW = f"{REMOTE_HOME}/.openclaw"

KEY_FILE_ENV_VARS = {
    "openrouter": "OPENROUTER_API_KEY",
    "meta_model": "MODEL_API_KEY",
    "gemini_key": "GEMINI_API_KEY",
    "custom_model": "CUSTOM_MODEL_API_KEY",
    "scaledown": "SCALEDOWN_API_KEY",
    "telegram": "TELEGRAM_BOT_TOKEN",
    "smtp_username": "SMTP_USERNAME",
    "smtp_password": "SMTP_PASSWORD",
}


class DeployError(RuntimeError):
    """User-actionable deployment failure."""


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key:
                out[key] = value
    except OSError:
        pass
    return out


def _set_local_env(path: Path, key: str, value: str) -> None:
    lines: list[str] = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8").splitlines()
    lines = [line for line in lines if not line.startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _read_keys(keys_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not keys_dir.is_dir():
        return out
    for entry in keys_dir.iterdir():
        if entry.is_file() and entry.name != ".gitkeep":
            try:
                out[entry.name] = entry.read_text(encoding="utf-8").strip()
            except OSError:
                continue
    return out


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def merge_openclaw_config(
    existing: dict[str, Any] | None,
    fragment: dict[str, Any],
    *,
    sandbox_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge model fragment (+ optional sandbox/plugin config) into openclaw.json."""
    merged = _deep_merge(existing or {}, fragment or {})
    if sandbox_config:
        merged = _deep_merge(merged, sandbox_config)
    return merged


def _clean_repo_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Tracked + untracked-non-ignored files (never .env, keys, .venv, .local)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z", "-co", "--exclude-standard"],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode == 0:
            return [
                item.decode("utf-8", errors="replace")
                for item in proc.stdout.split(b"\0")
                if item
            ]
    except Exception:
        pass
    files: list[str] = []
    skip_dirs = {".git", ".venv", ".local", "__pycache__", ".pytest_cache", "node_modules", ".next"}
    for root, dirs, names in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for name in names:
            rel = Path(root, name).relative_to(repo_root).as_posix()
            if rel in (".env",) or rel.startswith("keys/") and rel != "keys/.gitkeep":
                continue
            files.append(rel)
    return files


def _build_staging(config_dir: Path, *, target: str = "instabox") -> Path:
    """Create a temp folder with clean repo + personalized config + secrets."""
    staging = Path(tempfile.mkdtemp(prefix="toydrive-deploy-"))
    for rel in _clean_repo_files():
        src = REPO_ROOT / rel
        if not src.is_file():
            continue
        dest = staging / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    overlay = [
        "SOUL.md",
        "IDENTITY.md",
        ".env",
        "openclaw.models.json",
        "openshell/policy.yaml",
        "config/preferences.yaml",
        "config/regions.yaml",
        "config/sources.yaml",
        "config/email_style.md",
        "config/demo_needs.yaml",
    ]
    for rel in overlay:
        src = config_dir / rel
        if src.is_file():
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    keys_src = config_dir / "keys"
    if keys_src.is_dir():
        (staging / "keys").mkdir(parents=True, exist_ok=True)
        for entry in keys_src.iterdir():
            if entry.is_file():
                dest = staging / "keys" / entry.name
                shutil.copy2(entry, dest)
                try:
                    dest.chmod(0o600)
                except OSError:
                    pass
    env_path = staging / ".env"
    if env_path.is_file():
        try:
            env_path.chmod(0o600)
        except OSError:
            pass
    return staging


# --------------------------------------------------------------------------- #
# Workspace / plugin install (OpenClaw on this computer or on the VM)
# --------------------------------------------------------------------------- #
def _sandbox_config(config_dir: Path) -> dict[str, Any]:
    env = _parse_env_file(config_dir / ".env")
    keys = _read_keys(config_dir / "keys")
    sandbox_env: dict[str, str] = {
        "TOYDRIVE_DB_PATH": "/sandbox/data/toydrive.db",
        "TOYDRIVE_ICS_DIR": "/sandbox/data/ics",
        "TOYDRIVE_TRUST_PROXY_DNS": "1",
    }
    for key in (
        "BOARD_PIN",
        "PUBLIC_BOARD_URL",
        "ENABLE_SCALEDOWN",
        "SCALEDOWN_API_URL",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_FROM_EMAIL",
        "SMTP_FROM_NAME",
        "TEST_RECIPIENT_EMAIL",
        "GOOGLE_CALENDAR_ID",
        "TOYDRIVE_TIMEZONE",
        "TOYDRIVE_METRO",
        "TOYDRIVE_STATE",
    ):
        if env.get(key):
            sandbox_env[key] = env[key]
    mapped = {
        "SCALEDOWN_API_KEY": keys.get("scaledown", ""),
        "SMTP_USERNAME": keys.get("smtp_username", env.get("SMTP_USERNAME", "")),
        "SMTP_PASSWORD": keys.get("smtp_password", env.get("SMTP_PASSWORD", "")),
    }
    for key, value in mapped.items():
        if value:
            sandbox_env[key] = value
    if keys.get("google_calendar.json"):
        sandbox_env["GOOGLE_CALENDAR_CREDENTIALS_JSON"] = keys["google_calendar.json"]
    policy_path = str((config_dir / "openshell" / "policy.yaml").resolve())
    return {
        "agents": {
            "defaults": {
                "sandbox": {
                    "mode": "all",
                    "backend": "openshell",
                    "scope": "session",
                    "workspaceAccess": "rw",
                    "docker": {"env": sandbox_env},
                }
            }
        },
        "plugins": {
            "entries": {
                "openshell": {
                    "enabled": True,
                    "config": {
                        "from": "toydrive-sandbox:latest",
                        "mode": "mirror",
                        "policy": policy_path,
                    },
                }
            }
        },
    }


def _load_fragment(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DeployError(f"Invalid {path.name}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def install_workspace(
    config_dir: Path,
    *,
    openclaw_home: Path | None = None,
    dry_run: bool = False,
    target: str = "local",
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Install skill/plugin + config into an OpenClaw workspace (backup first)."""
    config_dir = Path(config_dir).expanduser().resolve()
    home = Path(
        openclaw_home
        or os.environ.get("OPENCLAW_HOME")
        or (Path.home() / ".openclaw")
    ).expanduser()
    workspace = home / "workspace"
    actions: list[str] = []
    copied: list[str] = []

    skill_src = config_dir / "skills" / "toydrive"
    if not skill_src.is_dir():
        skill_src = repo_root / "skills" / "toydrive"
    file_map: list[tuple[Path, Path]] = []
    if skill_src.is_dir():
        for entry in sorted(skill_src.iterdir()):
            if entry.is_file() and (entry.name == "SKILL.md" or entry.suffix == ".py"):
                file_map.append((entry, workspace / "skills" / "toydrive" / entry.name))
    for rel in ("SOUL.md", "IDENTITY.md"):
        src = config_dir / rel
        if src.is_file():
            file_map.append((src, workspace / rel))
    for rel in ("preferences.yaml", "regions.yaml", "sources.yaml"):
        src = config_dir / "config" / rel
        if not src.is_file():
            raise DeployError(f"Missing generated config: {src}. Run ./setup.sh first.")
        file_map.append((src, workspace / "config" / rel))
    for rel in ("email_style.md", "demo_needs.yaml"):
        src = config_dir / "config" / rel
        if not src.is_file():
            src = repo_root / "config" / rel
        if src.is_file():
            file_map.append((src, workspace / "config" / rel))
    fragment_src = config_dir / "openclaw.models.json"
    if fragment_src.is_file():
        file_map.append((fragment_src, workspace / "config" / "openclaw.models.json"))
    schema_src = repo_root / "db" / "schema.sql"
    if schema_src.is_file():
        file_map.append((schema_src, workspace / "db" / "schema.sql"))
    fixtures_src = repo_root / "tests" / "fixtures"
    if fixtures_src.is_dir():
        for entry in sorted(fixtures_src.iterdir()):
            if entry.is_file():
                file_map.append((entry, workspace / "tests" / "fixtures" / entry.name))

    for src, dest in file_map:
        rel = dest.relative_to(workspace).as_posix()
        copied.append(rel)
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    if not dry_run:
        (workspace / "data").mkdir(parents=True, exist_ok=True)
    actions.append(
        f"{'Would copy' if dry_run else 'Copied'} {len(file_map)} file(s) into {workspace}"
        " (skill/plugin, SOUL/IDENTITY, config, schema)"
    )

    # Merge OpenClaw config (models + InstaBox sandbox/plugin settings).
    fragment = _load_fragment(fragment_src) if fragment_src.is_file() else {}
    sandbox_cfg = _sandbox_config(config_dir) if target == "instabox" else None
    openclaw_json = home / "openclaw.json"
    if fragment or sandbox_cfg:
        existing: dict[str, Any] = {}
        if openclaw_json.is_file():
            try:
                loaded = json.loads(openclaw_json.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = loaded
            except (OSError, json.JSONDecodeError) as exc:
                raise DeployError(f"Existing {openclaw_json} is not valid JSON: {exc}") from exc
        merged = merge_openclaw_config(existing, fragment, sandbox_config=sandbox_cfg)
        actions.append(
            f"{'Would merge' if dry_run else 'Merged'} model"
            + (" + OpenShell sandbox" if sandbox_cfg else "")
            + f" config into {openclaw_json}"
        )
        if not dry_run:
            home.mkdir(parents=True, exist_ok=True)
            if openclaw_json.is_file():
                backup = home / f"openclaw.json.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                shutil.copy2(openclaw_json, backup)
                actions.append(f"Backed up previous openclaw.json to {backup}")
            tmp = openclaw_json.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            os.replace(tmp, openclaw_json)
            try:
                openclaw_json.chmod(0o600)
            except OSError:
                pass
    return {
        "ok": True,
        "dry_run": dry_run,
        "workspace": str(workspace),
        "openclaw_json": str(openclaw_json),
        "actions": actions,
        "files": copied,
    }


# --------------------------------------------------------------------------- #
# InstaBox helpers
# --------------------------------------------------------------------------- #
def resolve_instabox_cli(env: dict[str, str] | None = None) -> list[str] | None:
    env = env if env is not None else os.environ
    explicit = (env.get("TOYDRIVE_INSTABOX_BIN") or "").strip()
    if explicit:
        return shlex.split(explicit)
    path = env.get("PATH")
    found = shutil.which("instabox", path=path)
    if found:
        return [found]
    npx = shutil.which("npx", path=path)
    if npx:
        return [npx, "-y", "instabox@latest"]
    return None


def _run_cli(
    cli: list[str],
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: int = 180,
    cwd: str | None = None,
) -> subprocess.CompletedProcess:
    full_env = {**os.environ, "INSTABOX_NO_UPDATE_CHECK": "1"}
    if env:
        full_env.update(env)
    try:
        return subprocess.run(
            [*cli, *args],
            input=input_text,
            capture_output=True,
            text=True,
            env=full_env,
            timeout=timeout,
            cwd=cwd,
        )
    except FileNotFoundError as exc:
        raise DeployError(f"InstaBox CLI not found: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise DeployError(f"InstaBox command timed out after {timeout}s: {' '.join(args[:2])}") from exc


def _parse_json_output(text: str) -> Any:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Some CLI versions may print a notice before JSON; try the last JSON-looking block.
    for start in [m.start() for m in re.finditer(r"[\[{]", text)]:
        try:
            return json.loads(text[start:])
        except json.JSONDecodeError:
            continue
    return None


def _machine_list_from(data: Any) -> list[dict[str, Any]]:
    items: Any = data
    if isinstance(data, dict):
        for key in ("machines", "items", "data", "sandboxes"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        else:
            items = []
    out: list[dict[str, Any]] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and (item.get("name") or item.get("id")):
                out.append(
                    {
                        "name": str(item.get("name") or item.get("id")),
                        "id": str(item.get("id") or ""),
                        "state": str(item.get("state") or ""),
                    }
                )
    return out


def instabox_discover(
    *,
    env: dict[str, str] | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Check CLI/auth/machines without changing anything (read-only)."""
    cli = resolve_instabox_cli(env)
    if not cli:
        return {"cli": None, "authed": False, "machines": [], "error": "instabox CLI not found"}
    run_env = dict(env or {})
    if not run_env.get("INSTABOX_API_KEY") and config_dir:
        key_path = Path(config_dir) / "keys" / "instabox"
        if key_path.is_file():
            try:
                run_env["INSTABOX_API_KEY"] = key_path.read_text(encoding="utf-8").strip()
            except OSError:
                pass
    proc = _run_cli(cli, ["ls", "--json"], env=run_env, timeout=90)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return {
            "cli": cli,
            "authed": False,
            "machines": [],
            "error": detail[-1][:240] if detail else f"exit {proc.returncode}",
        }
    machines = _machine_list_from(_parse_json_output(proc.stdout))
    return {"cli": cli, "authed": True, "machines": machines, "error": ""}


def _machine_get(cli: list[str], env: dict[str, str], machine: str) -> dict[str, Any] | None:
    proc = _run_cli(cli, ["get", machine, "--json"], env=env, timeout=60)
    if proc.returncode != 0:
        return None
    data = _parse_json_output(proc.stdout)
    return data if isinstance(data, dict) else None


def _exec(
    cli: list[str],
    env: dict[str, str],
    machine: str,
    command: list[str],
    *,
    timeout: int = 120,
    cwd: str | None = None,
    stdin: bool = False,
    input_text: str | None = None,
) -> subprocess.CompletedProcess:
    args = ["exec", machine]
    if cwd:
        args += ["--cwd", cwd]
    args += ["--timeout", str(timeout)]
    if stdin:
        args.append("--stdin")
    args += ["--", *command]
    return _run_cli(cli, args, env=env, input_text=input_text, timeout=timeout + 30)


def _ensure_running(cli: list[str], env: dict[str, str], machine: str) -> None:
    ping = _exec(cli, env, machine, ["true"], timeout=30)
    if ping.returncode == 0:
        return
    for action in ("wake", "resume", "start"):
        _run_cli(cli, [action, machine], env=env, timeout=120)
        ping = _exec(cli, env, machine, ["true"], timeout=30)
        if ping.returncode == 0:
            return
    raise DeployError(
        f"InstaBox machine '{machine}' is not reachable. Resume it with `instabox resume {machine}` and retry."
    )


def _inspect_remote(cli: list[str], env: dict[str, str], machine: str) -> dict[str, str]:
    script = (
        'echo "OS=$(. /etc/os-release 2>/dev/null && echo ${PRETTY_NAME:-unknown} || uname -s)"; '
        'echo "USER=$(whoami)"; echo "HOME=$HOME"; '
        'echo "REPO=$([ -d /data/home/toydrive-dispatch ] && echo yes || echo no)"; '
        'echo "ENV=$([ -f /data/home/toydrive-dispatch/.env ] && echo yes || echo no)"; '
        'echo "DOCKER=$(command -v docker >/dev/null 2>&1 && echo yes || echo no)"; '
        'echo "OPENCLAW=$(command -v openclaw >/dev/null 2>&1 && echo yes || echo no)"; '
        'echo "OPENSHELL=$(command -v openshell >/dev/null 2>&1 && echo yes || echo no)"; '
        'echo "TAILSCALE=$(command -v tailscale >/dev/null 2>&1 && echo yes || echo no)"; '
        'echo "TAILSCALE_UP=$(command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1 && echo yes || echo no)"; '
        'echo "SUDO=$(sudo -n true 2>/dev/null && echo yes || echo no)"'
    )
    proc = _exec(cli, env, machine, ["bash", "-lc", script], timeout=60)
    out: dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def _port_list(cli: list[str], env: dict[str, str], machine: str) -> list[dict[str, Any]]:
    proc = _run_cli(cli, ["port", "ls", machine, "--json"], env=env, timeout=60)
    if proc.returncode != 0:
        return []
    data = _parse_json_output(proc.stdout)
    items: Any = data
    if isinstance(data, dict):
        for key in ("ports", "items", "data"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        else:
            items = [data] if data.get("port") else []
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _extract_url(obj: Any, text: str = "") -> str:
    found = ""

    def _walk(value: Any) -> None:
        nonlocal found
        if found:
            return
        if isinstance(value, dict):
            for key in ("tokenUrl", "privateUrl", "url", "httpsUrl"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate.startswith("http"):
                    found = candidate
                    return
            for item in value.values():
                _walk(item)
        elif isinstance(value, list):
            for item in value:
                _walk(item)

    _walk(obj)
    if not found and text:
        match = re.search(r"https://[^\s\"']+", text)
        if match:
            found = match.group(0)
    return found


def _ensure_private_port(
    cli: list[str], env: dict[str, str], machine: str, existing_url: str = ""
) -> tuple[str, str]:
    ports = _port_list(cli, env, machine)
    entry_8080 = None
    for entry in ports:
        try:
            if int(entry.get("port") or entry.get("localPort") or 0) == 8080:
                entry_8080 = entry
                break
        except (TypeError, ValueError):
            continue
    if entry_8080 is not None:
        url = _extract_url(entry_8080)
        if url:
            return url, "reused"
        if existing_url:
            return existing_url, "reused"
        # Port exists but no token is available locally: rotate to get a fresh private link.
        proc = _run_cli(
            cli,
            ["port", "publish", machine, "8080", "--private", "--rotate-token", "--json"],
            env=env,
            timeout=90,
        )
        url = _extract_url(_parse_json_output(proc.stdout), proc.stdout)
        if not url and proc.returncode != 0:
            proc = _run_cli(
                cli, ["port", "publish", machine, "8080", "--private", "--rotate-token"], env=env, timeout=90
            )
            url = _extract_url(None, proc.stdout)
        if url:
            return url, "rotated"
        raise DeployError("Port 8080 exists but no private link could be obtained. See `instabox port ls`.")
    proc = _run_cli(cli, ["port", "publish", machine, "8080", "--private", "--json"], env=env, timeout=90)
    url = _extract_url(_parse_json_output(proc.stdout), proc.stdout)
    if not url and proc.returncode != 0:
        proc = _run_cli(cli, ["port", "publish", machine, "8080", "--private"], env=env, timeout=90)
        url = _extract_url(None, proc.stdout)
    if not url:
        detail = (proc.stderr or proc.stdout or "").strip()[:240]
        raise DeployError(f"Could not publish port 8080 privately: {detail}")
    return url, "published"


def _remote_env_get(cli: list[str], env: dict[str, str], machine: str, remote_dir: str, key: str) -> str:
    script = f"cd {shlex.quote(remote_dir)} 2>/dev/null && grep -E '^{re.escape(key)}=' .env | tail -1 | cut -d= -f2-"
    proc = _exec(cli, env, machine, ["bash", "-lc", script], timeout=30)
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def _remote_env_set(cli: list[str], env: dict[str, str], machine: str, remote_dir: str, key: str, value: str) -> None:
    script = (
        "import json,sys,pathlib,os\n"
        "d=json.load(sys.stdin)\n"
        "p=pathlib.Path(d['path'])\n"
        "lines=p.read_text().splitlines() if p.exists() else []\n"
        "lines=[l for l in lines if not l.startswith(d['key']+'=')]\n"
        "lines.append(d['key']+'='+d['value'])\n"
        "p.write_text('\\n'.join(lines)+'\\n')\n"
        "os.chmod(p,0o600)\n"
    )
    payload = json.dumps({"path": f"{remote_dir}/.env", "key": key, "value": value})
    proc = _exec(cli, env, machine, ["python3", "-c", script], stdin=True, input_text=payload, timeout=30)
    if proc.returncode != 0:
        raise DeployError(f"Could not update remote .env ({key}): {(proc.stderr or proc.stdout).strip()[:200]}")


def _manual_steps(
    machine: str,
    inspect: dict[str, str],
    *,
    telegram_configured: bool,
) -> list[str]:
    steps: list[str] = []
    if inspect.get("TAILSCALE_UP") != "yes":
        steps.append(
            "Tailscale (private phone app access): install Tailscale on the VM and your phone, "
            f"run `instabox exec {machine} -- sudo tailscale up --hostname={machine}`, approve the printed link, "
            "enable HTTPS certificates in the tailnet admin, and set gateway.tailscale.mode=serve (never Funnel)."
        )
    steps.append(
        "Pair the OpenClaw Android app over Tailscale: `instabox exec "
        f"{machine} -- openclaw qr` (or Control UI → Devices → Pair device)."
    )
    if not telegram_configured:
        steps.append(
            "Telegram is optional and not configured yet: re-run ./setup.sh and add a bot token from @BotFather "
            "in the Integrations step."
        )
    else:
        steps.append(
            "Verify the Telegram channel is connected in OpenClaw (Control UI → Channels) for your bot token "
            "so alerts and Claim buttons can be delivered."
        )
    steps.append(f"Keep the free-plan VM awake while demoing: bash scripts/keepalive.sh --machine {machine}")
    return steps


def deploy_instabox(
    config_dir: Path,
    *,
    machine: str = "toydrive",
    create: bool = False,
    api_key: str | None = None,
    dry_run: bool = False,
    check_only: bool = False,
    env: dict[str, str] | None = None,
    remote_dir: str = REMOTE_DIR,
    remote_home: str = REMOTE_HOME,
) -> dict[str, Any]:
    """Deploy config to an InstaBox machine (check-first; dry-run performs no writes)."""
    config_dir = Path(config_dir).expanduser().resolve()
    cli = resolve_instabox_cli(env)
    if not cli:
        raise DeployError(
            "InstaBox CLI not found. Install/sign in with `npx instabox@latest` "
            "(or visit https://instabox.sh/docs/quickstart.md), then re-run."
        )
    run_env = dict(env or {})
    if api_key:
        run_env["INSTABOX_API_KEY"] = api_key
    elif not run_env.get("INSTABOX_API_KEY"):
        key_path = config_dir / "keys" / "instabox"
        if key_path.is_file():
            try:
                run_env["INSTABOX_API_KEY"] = key_path.read_text(encoding="utf-8").strip()
            except OSError:
                pass

    actions: list[str] = []
    warnings: list[str] = []
    read_only = dry_run or check_only

    discover = instabox_discover(env=run_env, config_dir=config_dir)
    if not discover.get("authed"):
        if read_only:
            actions.append(
                "Sign in to InstaBox first: `npx instabox@latest` / `instabox login`, "
                "or provide an API key from https://instabox.sh/ (dashboard → API keys)."
            )
            actions.append(f"Then deploy to machine '{machine}' (create it if needed, push config, publish port 8080 privately).")
            return {
                "ok": True,
                "dry_run": True,
                "authed": False,
                "machine": machine,
                "machine_exists": False,
                "actions": actions,
                "inspect": {},
                "board_url": "",
                "manual_steps": [],
                "warnings": warnings,
            }
        raise DeployError(
            "Not signed in to InstaBox. Run `npx instabox@latest login`, or paste an API key "
            "from https://instabox.sh/ (dashboard → API keys) in the wizard's InstaBox step."
        )

    info = _machine_get(cli, run_env, machine)
    exists = info is not None

    if read_only:
        actions.append(f"Reuse existing InstaBox machine '{machine}'" if exists else f"Create InstaBox machine '{machine}' (4 vCPU / 8 GiB default)")
        if exists:
            inspect = _inspect_remote(cli, run_env, machine)
            ports = _port_list(cli, run_env, machine)
            actions.append(
                "Inspect VM: "
                + ", ".join(
                    f"{label}={'yes' if inspect.get(key) == 'yes' else 'no'}"
                    for key, label in (
                        ("REPO", "existing ToyDrive"),
                        ("DOCKER", "Docker"),
                        ("OPENCLAW", "OpenClaw"),
                        ("OPENSHELL", "OpenShell"),
                        ("TAILSCALE", "Tailscale"),
                        ("TAILSCALE_UP", "Tailscale connected"),
                    )
                )
            )
            has_8080 = any(str(p.get("port") or p.get("localPort")) == "8080" for p in ports)
            actions.append("Reuse private port 8080 link" if has_8080 else "Publish port 8080 as a private token link")
            actions.append("Push clean repo + personalized config + keys (0600) to /data/home/toydrive-dispatch")
            actions.append("Back up remote .env/keys if present, run bootstrap, install workspace/plugin, restart services, check /health")
            return {
                "ok": True,
                "dry_run": True,
                "authed": True,
                "machine": machine,
                "machine_exists": True,
                "actions": actions,
                "inspect": inspect,
                "board_url": "",
                "manual_steps": _manual_steps(machine, inspect, telegram_configured=True),
                "warnings": warnings,
            }
        return {
            "ok": True,
            "dry_run": True,
            "authed": True,
            "machine": machine,
            "machine_exists": False,
            "actions": actions,
            "inspect": {},
            "board_url": "",
            "manual_steps": [],
            "warnings": warnings,
        }

    # --- real deploy --------------------------------------------------------
    created = False
    if not exists:
        if not create:
            raise DeployError(
                f"InstaBox machine '{machine}' not found. Create it with `npx instabox@latest create --name {machine}` "
                "or answer yes to creating it in the wizard."
            )
        actions.append(f"Creating InstaBox machine '{machine}' (4 vCPU / 8 GiB default)")
        proc = _run_cli(cli, ["create", "--name", machine], env=run_env, timeout=300)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise DeployError(
                "Could not create InstaBox machine: "
                + (detail[-1][:300] if detail else f"exit {proc.returncode}")
            )
        created = True

    actions.append("Ensuring machine is awake")
    _ensure_running(cli, run_env, machine)
    inspect = _inspect_remote(cli, run_env, machine)
    actions.append(f"VM reachable ({inspect.get('OS', 'unknown')}, user {inspect.get('USER', 'unknown')})")

    if inspect.get("REPO") == "yes":
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_cmd = (
            f"cd {shlex.quote(remote_dir)} && mkdir -p .local/setup-backups 2>/dev/null; "
            f"mkdir -p .local/setup-backups/{ts} && cp -a .env keys .local/setup-backups/{ts}/ 2>/dev/null || true"
        )
        _exec(cli, run_env, machine, ["bash", "-lc", backup_cmd], timeout=60)
        actions.append("Backed up existing remote .env and keys under .local/setup-backups/")

    staging: Path | None = None
    try:
        staging = _build_staging(config_dir, target="instabox")
        file_count = sum(1 for p in staging.rglob("*") if p.is_file())
        actions.append(f"Uploading {file_count} file(s) to {remote_dir}")
        proc = _run_cli(
            cli,
            ["push", machine, str(staging) + "/.", remote_dir, "--all", "-p"],
            env=run_env,
            timeout=300,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise DeployError(
                "Upload failed: " + (detail[-1][:300] if detail else f"exit {proc.returncode}")
            )
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)

    chmod_cmd = f"chmod 600 {shlex.quote(remote_dir)}/.env {shlex.quote(remote_dir)}/keys/* 2>/dev/null || true"
    _exec(cli, run_env, machine, ["bash", "-lc", chmod_cmd], timeout=30)

    actions.append("Running VM bootstrap (packages, Python env, OpenClaw, OpenShell image, systemd)")
    boot = _exec(cli, run_env, machine, ["sudo", "-n", "bash", "scripts/bootstrap_instabox.sh"], cwd=remote_dir, timeout=600)
    if boot.returncode != 0:
        detail = (boot.stderr or boot.stdout or "").strip()[-400:]
        raise DeployError(f"VM bootstrap failed: {detail}")
    actions.append("VM bootstrap complete")

    actions.append("Installing skill/plugin + model config into the OpenClaw workspace")
    ws = _exec(
        cli,
        run_env,
        machine,
        [
            ".venv/bin/python",
            "-m",
            "setup.deploy",
            "--config-dir",
            remote_dir,
            "--openclaw-home",
            f"{remote_home}/.openclaw",
            "--target",
            "instabox",
            "--install-workspace",
        ],
        cwd=remote_dir,
        timeout=180,
    )
    if ws.returncode != 0:
        detail = (ws.stderr or ws.stdout or "").strip()[-400:]
        raise DeployError(f"Workspace install failed: {detail}")

    # Web service reads the mirrored workspace data directory (same file the sandbox uses).
    workspace_data = f"{remote_home}/.openclaw/workspace/data"
    _exec(cli, run_env, machine, ["bash", "-lc", f"mkdir -p {shlex.quote(workspace_data)}/ics"], timeout=30)
    _remote_env_set(cli, run_env, machine, remote_dir, "TOYDRIVE_DB_PATH", f"{workspace_data}/toydrive.db")
    _remote_env_set(cli, run_env, machine, remote_dir, "TOYDRIVE_ICS_DIR", f"{workspace_data}/ics")
    _remote_env_set(
        cli, run_env, machine, remote_dir, "GOOGLE_CALENDAR_CREDENTIALS",
        f"{remote_dir}/keys/google_calendar.json",
    )
    init_cmd = (
        f"cd {shlex.quote(remote_dir)} && "
        ".venv/bin/python skills/toydrive/toydrive_cli.py init-db --seed-config config/sources.yaml && "
        ".venv/bin/python skills/toydrive/toydrive_cli.py seed-demo --config config/demo_needs.yaml"
    )
    init_proc = _exec(cli, run_env, machine, ["bash", "-lc", init_cmd], timeout=120)
    if init_proc.returncode == 0:
        actions.append("Database initialized at the mirrored workspace data path (sample needs seeded)")
    else:
        warnings.append(
            "Database init at workspace data path returned non-zero: "
            + (init_proc.stderr or init_proc.stdout or "").strip()[:200]
        )

    local_env = _parse_env_file(config_dir / ".env")
    if local_env.get("TELEGRAM_ALLOWED_USER_ID"):
        reg_cmd = (
            f"cd {shlex.quote(remote_dir)} && TOYDRIVE_CONFIG_DIR={shlex.quote(remote_dir)} "
            "bash scripts/register_automations.sh"
        )
        reg = _exec(cli, run_env, machine, ["bash", "-lc", reg_cmd], timeout=120)
        if reg.returncode == 0:
            actions.append("Registered the 3-hour fetch automation with the user's timezone/metro")
        else:
            warnings.append(
                "Automation registration returned non-zero (verify Telegram channel/OpenClaw config): "
                + (reg.stderr or reg.stdout or "").strip()[:200]
            )
    else:
        actions.append("Skipped automation registration (no Telegram user ID configured)")

    existing_url = _remote_env_get(cli, run_env, machine, remote_dir, "PUBLIC_BOARD_URL")
    board_url, port_mode = _ensure_private_port(cli, run_env, machine, existing_url=existing_url)
    if port_mode != "reused" or board_url != existing_url:
        _remote_env_set(cli, run_env, machine, remote_dir, "PUBLIC_BOARD_URL", board_url)
        if (config_dir / ".env").is_file():
            _set_local_env(config_dir / ".env", "PUBLIC_BOARD_URL", board_url)
    actions.append(f"Private board link ready ({port_mode})")

    actions.append("Restarting services")
    restart = _exec(
        cli,
        run_env,
        machine,
        ["sudo", "-n", "systemctl", "restart", "toydrive-web.service", "openclaw-gateway.service"],
        timeout=120,
    )
    if restart.returncode != 0:
        warnings.append(
            "Could not restart both services (gateway may need OpenClaw config first): "
            + (restart.stderr or restart.stdout or "").strip()[:200]
        )
        _exec(cli, run_env, machine, ["sudo", "-n", "systemctl", "restart", "toydrive-web.service"], timeout=120)

    health_ok = False
    for _ in range(15):
        check = _exec(cli, run_env, machine, ["curl", "-fsS", "http://127.0.0.1:8080/health"], timeout=15)
        if check.returncode == 0 and '"status":"ok"' in (check.stdout or ""):
            health_ok = True
            break
        time.sleep(1)
    actions.append("Health check passed (/health)" if health_ok else "Health check did not respond yet")
    if not health_ok:
        warnings.append("Board /health did not respond yet; check `instabox exec <machine> -- sudo journalctl -u toydrive-web`.")

    env_values = _parse_env_file(config_dir / ".env")
    keys = _read_keys(config_dir / "keys")
    telegram_configured = bool(keys.get("telegram") or env_values.get("TELEGRAM_ALLOWED_USER_ID"))
    return {
        "ok": True,
        "dry_run": False,
        "authed": True,
        "machine": machine,
        "machine_created": created,
        "machine_exists": True,
        "board_url": board_url,
        "actions": actions,
        "inspect": inspect,
        "reused_tailscale": inspect.get("TAILSCALE_UP") == "yes",
        "health": health_ok,
        "manual_steps": _manual_steps(machine, inspect, telegram_configured=telegram_configured),
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- #
# CLI (used by the wizard and by the remote VM deploy step)
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="setup.deploy", description="ToyDrive Dispatch deploy helpers")
    parser.add_argument("--config-dir", default=".")
    parser.add_argument("--openclaw-home", default=None)
    parser.add_argument("--target", choices=("local", "instabox"), default="local")
    parser.add_argument("--install-workspace", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--instabox", action="store_true", help="Deploy to InstaBox")
    parser.add_argument("--machine", default="toydrive")
    parser.add_argument("--create", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.instabox:
            res = deploy_instabox(
                Path(args.config_dir),
                machine=args.machine,
                create=args.create,
                dry_run=args.dry_run,
                check_only=args.dry_run,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.install_workspace:
            res = install_workspace(
                Path(args.config_dir),
                openclaw_home=Path(args.openclaw_home) if args.openclaw_home else None,
                dry_run=args.dry_run,
                target=args.target,
            )
            for action in res["actions"]:
                print(action)
            return 0
        parser.print_help()
        return 0
    except DeployError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
