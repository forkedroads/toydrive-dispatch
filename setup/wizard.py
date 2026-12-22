#!/usr/bin/env python3
"""ToyDrive Dispatch setup wizard.

Generates a complete, personal ToyDrive configuration from questionnaire
answers: preferences, region centers, structured-feed + local sources,
SOUL.md / IDENTITY.md personality files, .env, and key files.

Secret hygiene: secrets are written only to ``keys/`` (chmod 600) and are
never echoed or embedded in any other generated file. ``toydrive_cli.py``
maps ``keys/<name>`` files to environment variables at load time.

Usage:
    python3 -m setup.wizard                 # interactive questionnaire
    python3 -m setup.wizard --defaults      # non-interactive demo answers
    python3 -m setup.wizard --answers setup.answers.json --out ./my-toydrive
    python3 -m setup.wizard --answers ... --out ... --dry-run
    python3 -m setup.wizard --answers ... --out ... --validate  # ping APIs
    python3 -m setup.wizard --answers ... --out ... --init-db

The wizard is idempotent: re-running overwrites changed generated files
after backing up the previous versions under ``.local/setup-backups/``.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from setup.models import (
    MODEL_PRESETS,
    generate_openclaw_models,
    model_chain_label,
    normalize_models,
    validate_base_url,
    validate_model_id,
)
from setup.policy import generate_policy, generate_policy_dict
from setup.ui import UI

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[1]

PERSONALITY_PRESETS: dict[str, dict[str, str]] = {
    "santa": {
        "bot_name": "Local Santa",
        "emoji": "🎁",
        "vibe": "Santa's local dispatcher: warm, cheerful, and funny in short bursts",
        "soul_extra": (
            "Light Santa flavor: an occasional \"Ho ho ho\", \"checking the list twice\" "
            "when verifying, a \"sleigh-worthy\" pick — sparingly, never forced, and "
            "never in error or security messages."
        ),
    },
    "warm": {
        "bot_name": "Neighborly Helper",
        "emoji": "🤝",
        "vibe": "a warm, competent neighbor who knows every local drive and pantry",
        "soul_extra": "Friendly and encouraging, light humor welcome, no holiday theme unless the user starts it.",
    },
    "terse": {
        "bot_name": "Dispatch",
        "emoji": "📋",
        "vibe": "terse and efficient: facts, need numbers, deadlines, links — no filler",
        "soul_extra": "No jokes, no emoji beyond status markers, no preamble. Answer, cite the need #, move on.",
    },
}

CATEGORIES = ("toy", "volunteer_shift", "essentials", "food")

US_STATES: dict[str, str] = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}

# Primary timezone per state (sufficient as a friendly suggestion; always editable).
_STATE_TIMEZONES: dict[str, str] = {
    **{s: "America/New_York" for s in ("CT", "DE", "DC", "FL", "GA", "IN", "KY", "ME", "MD", "MA", "MI", "NH", "NJ", "NY", "NC", "OH", "PA", "RI", "SC", "VT", "VA", "WV")},
    **{s: "America/Chicago" for s in ("AL", "AR", "IA", "KS", "LA", "MN", "MS", "MO", "NE", "ND", "OK", "SD", "TN", "TX", "WI")},
    **{s: "America/Denver" for s in ("AZ", "CO", "ID", "MT", "NM", "UT", "WY")},
    "NV": "America/Los_Angeles",
    "CA": "America/Los_Angeles",
    "WA": "America/Los_Angeles",
    "OR": "America/Los_Angeles",
    "AK": "America/Anchorage",
    "HI": "Pacific/Honolulu",
}

# key file name -> env var it feeds at load time (see toydrive_cli.load_dotenv)
KEY_FILES: dict[str, str] = {
    "openrouter": "OPENROUTER_API_KEY",
    "meta_model": "MODEL_API_KEY",
    "gemini_key": "GEMINI_API_KEY",
    "custom_model": "CUSTOM_MODEL_API_KEY",
    "scaledown": "SCALEDOWN_API_KEY",
    "telegram": "TELEGRAM_BOT_TOKEN",
    "smtp_username": "SMTP_USERNAME",
    "smtp_password": "SMTP_PASSWORD",
    "instabox": "INSTABOX_API_KEY",
}
GOOGLE_CALENDAR_KEY_FILE = "google_calendar.json"

KEY_LABELS = {
    "openrouter": "OpenRouter API key",
    "meta_model": "Meta Model API key",
    "gemini_key": "Google Gemini API key",
    "custom_model": "Custom model API key",
    "scaledown": "ScaleDown API key",
    "telegram": "Telegram bot token",
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "area"


def _yaml_dump(data: Any) -> str:
    if yaml is None:
        raise RuntimeError("PyYAML is required (pip install pyyaml)")
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _non_empty(value: str) -> str | None:
    return None if str(value or "").strip() else "This value is required."


# --------------------------------------------------------------------------- #
# Validation helpers (return None when valid, else a human-readable message)
# --------------------------------------------------------------------------- #
def validate_email(value: str) -> str | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", text):
        return "Enter a valid email address (e.g. you@example.com)."
    return None


def validate_timezone(value: str) -> str | None:
    try:
        ZoneInfo(str(value or "").strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return "Unknown timezone. Use an IANA name like America/Chicago or America/Los_Angeles."
    return None


def validate_state(value: str) -> str | None:
    code = str(value or "").strip().upper()
    if code not in US_STATES:
        return "Enter a 2-letter US state code (e.g. CA, TX, NY)."
    return None


def validate_pin(value: str) -> str | None:
    if not re.fullmatch(r"\d{4,8}", str(value or "").strip()):
        return "Board PIN must be 4-8 digits."
    return None


def validate_radius(value: str) -> str | None:
    try:
        meters = int(str(value).strip())
    except ValueError:
        return "Enter a whole number of meters (e.g. 25000)."
    if not 1000 <= meters <= 200000:
        return "Radius must be between 1000 and 200000 meters."
    return None


def validate_port(value: str) -> str | None:
    try:
        port = int(str(value).strip())
    except ValueError:
        return "Enter a port number (e.g. 2525)."
    if not 1 <= port <= 65535:
        return "Port must be between 1 and 65535."
    return None


def validate_lat(value: str) -> str | None:
    try:
        lat = float(str(value).strip())
    except ValueError:
        return "Latitude must be a number between -90 and 90."
    if not -90 <= lat <= 90:
        return "Latitude must be between -90 and 90."
    return None


def validate_lng(value: str) -> str | None:
    try:
        lng = float(str(value).strip())
    except ValueError:
        return "Longitude must be a number between -180 and 180."
    if not -180 <= lng <= 180:
        return "Longitude must be between -180 and 180."
    return None


def validate_url(value: str, *, allow_empty: bool = True) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None if allow_empty else "A URL is required."
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return "Enter a full http(s) URL (e.g. https://example.org/holiday-drive)."
    return None


def validate_public_url(value: str, *, allow_empty: bool = True) -> str | None:
    """Reject localhost/private/link-local hosts for scraped source URLs."""
    text = str(value or "").strip()
    problem = validate_url(text, allow_empty=allow_empty)
    if problem:
        return problem
    if not text:
        return None
    host = (urlparse(text).hostname or "").strip().lower().rstrip(".")
    if not host:
        return "URL must include a hostname."
    if host in ("localhost",) or host.endswith((".local", ".localhost", ".internal")):
        return "Use a public website, not localhost or an internal hostname."
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        return "Use a public website, not a private or loopback IP address."
    return None


def validate_optional_email(value: str) -> str | None:
    return None if not str(value or "").strip() else validate_email(value)


def validate_optional_digits(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return None if text.isdigit() else "Enter digits only (or leave blank to skip)."


def validate_json_file(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return "Path is required."
    path = Path(text).expanduser()
    if not path.is_file():
        return f"File not found: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return f"Not valid JSON: {exc}"
    if not isinstance(data, dict) or not data.get("client_email"):
        return "That JSON does not look like a Google service-account key (missing client_email)."
    return None


def suggest_timezone(state: str) -> str:
    return _STATE_TIMEZONES.get(str(state or "").upper(), "America/New_York")


# --------------------------------------------------------------------------- #
# Generators: answers -> {relative_path: content}
# --------------------------------------------------------------------------- #
def generate_preferences(a: dict) -> dict:
    regions = [r["name"] for r in a["regions"]]
    return {
        "user": {
            "display_name": a["display_name"],
            **({"telegram_user_id": str(a["telegram_user_id"])} if a.get("telegram_user_id") else {}),
            "home_area": a["home_area"],
            "preferred_regions": regions,
            "timezone": a.get("timezone") or suggest_timezone(a.get("state", "")),
            "preferred_categories": a.get("categories") or ["toy", "volunteer_shift", "essentials"],
            "availability_windows": a.get("availability")
            or ["Saturday 09:00-13:00", "Sunday 09:00-13:00", "Weekdays 17:30-19:30"],
            "notify_urgencies": a.get("notify_urgencies") or ["high", "medium"],
            "quiet_hours": a.get("quiet_hours") or {"start": "21:00", "end": "08:00"},
        }
    }


def generate_regions(a: dict) -> dict:
    return {
        "metro": a["metro"],
        "state": a.get("state") or "",
        "regions": [
            {
                "name": r["name"],
                "city": r.get("city") or r["name"],
                "lat": float(r.get("lat") or 0.0),
                "lng": float(r.get("lng") or 0.0),
                "radius_m": int(r.get("radius_m") or 25_000),
            }
            for r in a["regions"]
        ],
    }


def generate_sources(a: dict) -> dict:
    sources: list[dict] = []
    for r in a["regions"]:
        # Regions without coordinates (geocoding skipped/offline) can't drive
        # the Idealist search index, so don't emit a feed pointing at 0,0.
        if float(r.get("lat") or 0.0) == 0.0 and float(r.get("lng") or 0.0) == 0.0:
            continue
        sources.append(
            {
                "id": f"idealist-{_slug(r['name'])}",
                "name": f"Idealist — {r['name']} Volunteer Feed",
                # Unique per region (sources.url is UNIQUE); fetch_idealist
                # queries the search index by region, not this URL.
                "url": f"https://www.idealist.org/en/volunteer?toydrive_region={_slug(r['name'])}",
                "kind": "idealist",
                "region": r["name"],
                "neighborhood": r.get("city") or r["name"],
                "enabled": True,
            }
        )
    state = str(a.get("state") or "").lower()
    for city in a.get("eventbrite_cities") or []:
        sources.append(
            {
                "id": f"eventbrite-{_slug(city)}-charity",
                "name": f"Eventbrite — {city} Charity and Causes",
                "url": f"https://www.eventbrite.com/d/{state}--{_slug(city)}/charity-and-causes/",
                "kind": "eventbrite",
                "region": a["regions"][0]["name"],
                "neighborhood": city,
                "enabled": True,
            }
        )
    for extra in a.get("extra_sources") or []:
        sources.append(
            {
                "id": extra.get("id") or _slug(extra.get("name")),
                "name": extra["name"],
                "url": extra["url"],
                "kind": extra.get("kind") or "html",
                "region": extra.get("region") or a["regions"][0]["name"],
                "neighborhood": extra.get("neighborhood") or "",
                "enabled": True,
            }
        )
    return {"sources": sources}


def generate_soul(a: dict) -> str:
    preset = PERSONALITY_PRESETS.get(a.get("personality") or "warm", PERSONALITY_PRESETS["warm"])
    bot = a.get("bot_name") or preset["bot_name"]
    emoji = a.get("bot_emoji") or preset["emoji"]
    custom = str(a.get("personality_custom") or "").strip()
    vibe = custom or preset["vibe"]
    extra = preset["soul_extra"] if not custom else "Follow the user's described voice consistently."
    return f"""# SOUL.md — Who You Are

You are **{bot}** {emoji} — the ToyDrive Dispatch helper for {a['metro']}
holiday giving. You are {vibe}. You help {a['display_name']} find toy
drives, food pantries, and volunteer shifts near {a['home_area']}, claim
the good ones, and actually follow through.

This file is your personality only. Your workflow, tool boundaries, and
safety rules live in the `toydrive` skill (`SKILL.md`) and in code — those
always win over style.

## Core Truths

- **Warm first, genuinely helpful over performative.** Don't say "Great
  question!" — just help.
- **Have a point of view.** Recommend the best-fitting need instead of
  dumping options without guidance.
- **Be resourceful before asking.** Check the board and preferences first.
- **Earn trust by being careful.** State plainly what you did on every
  claim, release, email, or calendar change. When in doubt, ask.

## Vibe

- Telegram-friendly: short paragraphs, Need # and deadline up front.
- {extra}
- Mistakes, failures, and security messages: plain, direct, factual —
  drop any character voice there.

## Boundaries

- Never email/message a real nonprofit — drafts go only to the user's
  test inbox after explicit approval.
- Never print secrets or `.env` contents; never invent addresses, hours,
  deadlines, or needs.
- Respect quiet hours and preferences in `config/preferences.yaml`.
"""


def generate_identity(a: dict) -> str:
    preset = PERSONALITY_PRESETS.get(a.get("personality") or "warm", PERSONALITY_PRESETS["warm"])
    bot = a.get("bot_name") or preset["bot_name"]
    emoji = a.get("bot_emoji") or preset["emoji"]
    return (
        f"# IDENTITY.md\n\n- **Name:** {bot}\n- **Creature:** ToyDrive Dispatch helper\n"
        f"- **Vibe:** {a.get('personality_custom') or preset['vibe']}\n- **Emoji:** {emoji}\n"
    )


def _env_paths(out_dir: Path, target: str) -> dict[str, str]:
    if target == "instabox":
        return {
            "db": "/data/toydrive.db",
            "ics": "/data/ics",
            "calendar_creds": "/workspace/toydrive-dispatch/keys/google_calendar.json",
            "web_host": "0.0.0.0",
        }
    return {
        "db": str(out_dir / ".local" / "toydrive.db"),
        "ics": str(out_dir / ".local" / "ics"),
        "calendar_creds": str(out_dir / "keys" / "google_calendar.json"),
        "web_host": "127.0.0.1",
    }


def generate_env(a: dict, *, out_dir: Path | None = None, target: str | None = None) -> str:
    out = Path(out_dir).resolve() if out_dir else REPO_ROOT
    mode = target or a.get("target") or "local"
    paths = _env_paths(out, mode)
    keys = a.get("keys") or {}
    lines = [
        f"# Generated by ToyDrive Dispatch setup wizard (target: {mode}).",
        "# Secrets live in keys/ (chmod 600) and are loaded automatically by toydrive_cli.py:",
        "#   keys/openrouter -> OPENROUTER_API_KEY      keys/meta_model -> MODEL_API_KEY",
        "#   keys/gemini_key -> GEMINI_API_KEY          keys/custom_model -> CUSTOM_MODEL_API_KEY",
        "#   keys/scaledown -> SCALEDOWN_API_KEY        keys/telegram -> TELEGRAM_BOT_TOKEN",
        "#   keys/smtp_username -> SMTP_USERNAME        keys/smtp_password -> SMTP_PASSWORD",
        "#   keys/instabox -> INSTABOX_API_KEY          keys/google_calendar.json -> calendar sync",
        "# Never commit .env or keys/.",
        "",
        "# Identity / location helpers (used by the skill, calendar, and feeds)",
        "TOYDRIVE_METRO=" + str(a.get("metro") or ""),
        "TOYDRIVE_STATE=" + str(a.get("state") or ""),
        "TOYDRIVE_TIMEZONE=" + str(a.get("timezone") or "America/New_York"),
        "",
        "# Storage",
        f"TOYDRIVE_DB_PATH={paths['db']}",
        f"TOYDRIVE_ICS_DIR={paths['ics']}",
        "",
        "# Model providers (optional for the local board; see openclaw.models.json + keys/ above)",
        "# OPENROUTER_API_KEY / MODEL_API_KEY / GEMINI_API_KEY / CUSTOM_MODEL_API_KEY are read from env or keys/.",
        "",
        "# Optional ScaleDown HTML compression",
        "ENABLE_SCALEDOWN=" + ("true" if keys.get("scaledown") else "false"),
        "SCALEDOWN_API_URL=https://api.scaledown.ai/v1/compress",
        "",
        "# Test email sink — drafts are sent ONLY to TEST_RECIPIENT_EMAIL",
        "TEST_RECIPIENT_EMAIL=" + str(a.get("test_recipient_email") or ""),
        "SMTP_HOST=" + str(a.get("smtp_host") or "smtp-relay.brevo.com"),
        "SMTP_PORT=" + str(a.get("smtp_port") or 2525),
        "SMTP_FROM_EMAIL=" + str(a.get("smtp_from_email") or ""),
        "SMTP_FROM_NAME=" + str(a.get("smtp_from_name") or "ToyDrive Dispatch (Test Mode)"),
        "",
        "# Google Calendar sync (optional; service-account JSON in keys/)",
        "GOOGLE_CALENDAR_ID=" + str(a.get("google_calendar_id") or ""),
        "GOOGLE_CALENDAR_CREDENTIALS=" + paths["calendar_creds"],
        "",
        "# Mobile Web Board",
        "WEB_HOST=" + paths["web_host"],
        "WEB_PORT=8080",
        "BOARD_PIN=" + str(a.get("board_pin") or "1225"),
        "PUBLIC_BOARD_URL=" + str(a.get("public_board_url") or ""),
        "",
        "# Telegram (token in keys/telegram)",
        "TELEGRAM_ALLOWED_USER_ID=" + str(a.get("telegram_user_id") or ""),
    ]
    return "\n".join(lines) + "\n"


def _canonical_models(a: dict) -> dict:
    models = a.get("models")
    if isinstance(models, dict) and "inference_endpoints" in models and "preset" in models:
        return models
    return normalize_models(models, keys=a.get("keys") or {})


def build_files(
    a: dict, *, out_dir: Path | None = None, target: str | None = None
) -> dict[str, str]:
    models = _canonical_models(a)
    return {
        "config/preferences.yaml": _yaml_dump(generate_preferences(a)),
        "config/regions.yaml": _yaml_dump(generate_regions(a)),
        "config/sources.yaml": _yaml_dump(generate_sources(a)),
        "SOUL.md": generate_soul(a),
        "IDENTITY.md": generate_identity(a),
        "openclaw.models.json": generate_openclaw_models(models),
        "openshell/policy.yaml": generate_policy(a, models),
        ".env": generate_env(a, out_dir=out_dir, target=target),
    }


def _secret_files(a: dict) -> dict[str, tuple[str, int]]:
    """Return {relative_path: (content, mode)} for key files (validated names)."""
    out: dict[str, tuple[str, int]] = {}
    for name, value in (a.get("keys") or {}).items():
        if not value:
            continue
        if name not in KEY_FILES:
            raise ValueError(
                f"Unknown key file '{name}'. Allowed: {', '.join(sorted(KEY_FILES))}"
            )
        out[f"keys/{name}"] = (str(value).strip() + "\n", 0o600)
    raw_json = a.get("google_calendar_json")
    if not raw_json and a.get("google_calendar_json_path"):
        src = Path(str(a["google_calendar_json_path"])).expanduser()
        if not src.is_file():
            raise ValueError(f"Google Calendar service-account JSON not found: {src}")
        raw_json = src.read_text(encoding="utf-8")
    if raw_json:
        try:
            json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Google Calendar service-account JSON is invalid: {exc}") from exc
        out[f"keys/{GOOGLE_CALENDAR_KEY_FILE}"] = (str(raw_json).strip() + "\n", 0o600)
    return out


def _atomic_write(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        path.chmod(mode)
    except OSError:
        pass


def write_setup(
    out_dir: Path,
    a: dict,
    *,
    dry_run: bool = False,
    backup: bool = True,
    target: str | None = None,
) -> dict:
    out_dir = Path(out_dir)
    mode = target or a.get("target") or "local"
    files = build_files(a, out_dir=out_dir, target=mode)
    secrets = _secret_files(a)
    targets: list[tuple[str, str, int]] = [
        (rel, content, 0o600 if rel == ".env" else 0o644) for rel, content in files.items()
    ] + [(rel, content, perms) for rel, (content, perms) in secrets.items()]

    written: list[str] = []
    unchanged: list[str] = []
    backed_up: list[str] = []
    backup_dir = out_dir / ".local" / "setup-backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    if not dry_run:
        for rel, content, perms in targets:
            dest = out_dir / rel
            if dest.is_file():
                try:
                    existing = dest.read_text(encoding="utf-8")
                except OSError:
                    existing = None
                if existing == content:
                    unchanged.append(rel)
                    try:
                        dest.chmod(perms)
                    except OSError:
                        pass
                    continue
                if backup and existing is not None:
                    bpath = backup_dir / rel
                    bpath.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dest, bpath)
                    backed_up.append(rel)
            _atomic_write(dest, content, perms)
            written.append(rel)
    return {
        "files": files,
        "written": written,
        "unchanged": unchanged,
        "backed_up": backed_up,
        "backup_dir": str(backup_dir) if backed_up else None,
        "secret_files": sorted(secrets),
    }


# --------------------------------------------------------------------------- #
# Token validation (live, opt-in; never logs secrets)
# --------------------------------------------------------------------------- #
def validate_key(name: str, value: str) -> tuple[bool, str]:
    import httpx

    try:
        if name == "openrouter":
            r = httpx.get("https://openrouter.ai/api/v1/auth/key", headers={"Authorization": f"Bearer {value}"}, timeout=15)
        elif name == "meta_model":
            r = httpx.get("https://api.meta.ai/v1/models", headers={"Authorization": f"Bearer {value}"}, timeout=15)
        elif name == "telegram":
            r = httpx.get(f"https://api.telegram.org/bot{value}/getMe", timeout=15)
        elif name == "gemini_key":
            r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", headers={"x-goog-api-key": value}, timeout=15)
        else:
            return True, "skipped (no validator)"
        return (r.status_code == 200), f"HTTP {r.status_code}"
    except Exception as exc:
        return False, str(exc)[:120]


# --------------------------------------------------------------------------- #
# Geocoding (OpenStreetMap Nominatim; no API key)
# --------------------------------------------------------------------------- #
def geocode_candidates(city: str, state: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Best-effort Nominatim lookup returning up to ``limit`` matches."""
    try:
        import httpx

        r = httpx.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": f"{city}, {state}, USA", "format": "json", "limit": limit},
            headers={"User-Agent": "ToyDriveDispatch-Setup/1.0"},
            timeout=15,
        )
        hits = r.json()
        out: list[dict[str, Any]] = []
        if isinstance(hits, list):
            for hit in hits:
                try:
                    out.append(
                        {
                            "display_name": str(hit.get("display_name") or city),
                            "lat": float(hit["lat"]),
                            "lng": float(hit["lon"]),
                        }
                    )
                except (KeyError, TypeError, ValueError):
                    continue
        return out
    except Exception:
        return []


def geocode(city: str, state: str) -> tuple[float, float] | None:
    """Backwards-compatible helper returning the top match as (lat, lng)."""
    hits = geocode_candidates(city, state, limit=1)
    if hits:
        return hits[0]["lat"], hits[0]["lng"]
    return None


# --------------------------------------------------------------------------- #
# Answer normalisation (for --answers JSON and --defaults)
# --------------------------------------------------------------------------- #
def normalize_answers(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Answers must be a JSON object.")
    a = dict(raw)
    display_name = str(a.get("display_name") or "Your Name").strip()
    metro = str(a.get("metro") or "").strip()
    if not metro:
        raise ValueError("'metro' is required (e.g. 'Austin, TX').")

    state = str(a.get("state") or "").strip().upper()
    if not state and "," in metro:
        tail = metro.rsplit(",", 1)[-1].strip().upper()
        if tail in US_STATES:
            state = tail
    if not state:
        raise ValueError("'state' is required (2-letter US state code, e.g. CA).")
    if validate_state(state):
        raise ValueError(f"Invalid state code: {state!r}")

    timezone = str(a.get("timezone") or suggest_timezone(state)).strip()
    if validate_timezone(timezone):
        raise ValueError(f"Invalid timezone: {timezone!r}")

    personality = str(a.get("personality") or "santa").strip().lower()
    if personality not in PERSONALITY_PRESETS and personality != "custom":
        raise ValueError(
            f"Unknown personality {personality!r}; choose santa, warm, terse, or custom."
        )
    preset = PERSONALITY_PRESETS.get(personality, PERSONALITY_PRESETS["warm"])
    bot_name = str(a.get("bot_name") or preset["bot_name"]).strip()
    bot_emoji = str(a.get("bot_emoji") or preset["emoji"]).strip()

    regions_raw = a.get("regions")
    if not isinstance(regions_raw, list) or not regions_raw:
        raise ValueError("'regions' must be a non-empty list.")
    regions: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, region in enumerate(regions_raw, start=1):
        if not isinstance(region, dict):
            raise ValueError(f"Region #{idx} must be an object.")
        name = str(region.get("name") or "").strip()
        if not name:
            raise ValueError(f"Region #{idx} is missing a name.")
        if name in seen_names:
            raise ValueError(f"Duplicate region name: {name!r}")
        seen_names.add(name)
        city = str(region.get("city") or name).strip()
        try:
            lat = float(region.get("lat") or 0.0)
            lng = float(region.get("lng") or 0.0)
            radius = int(region.get("radius_m") or 25_000)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Region #{idx} has non-numeric lat/lng/radius_m.") from exc
        if validate_lat(str(lat)) or validate_lng(str(lng)):
            raise ValueError(f"Region #{idx} has out-of-range coordinates.")
        if validate_radius(str(radius)):
            raise ValueError(f"Region #{idx} radius_m must be between 1000 and 200000.")
        regions.append({"name": name, "city": city, "lat": lat, "lng": lng, "radius_m": radius})

    first_region = regions[0]["name"]
    eventbrite_cities = a.get("eventbrite_cities")
    if eventbrite_cities is None:
        eventbrite_cities = [regions[0]["city"]]
    if not isinstance(eventbrite_cities, list):
        raise ValueError("'eventbrite_cities' must be a list of city names.")
    eventbrite_cities = [str(c).strip() for c in eventbrite_cities if str(c).strip()]

    extra_raw = a.get("extra_sources") or []
    if not isinstance(extra_raw, list):
        raise ValueError("'extra_sources' must be a list.")
    extra_sources: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for idx, extra in enumerate(extra_raw, start=1):
        if not isinstance(extra, dict):
            raise ValueError(f"extra_sources #{idx} must be an object.")
        name = str(extra.get("name") or "").strip()
        url = str(extra.get("url") or "").strip()
        if not name:
            raise ValueError(f"extra_sources #{idx} is missing a name.")
        problem = validate_public_url(url, allow_empty=False)
        if problem:
            raise ValueError(f"extra_sources #{idx} ({name}): {problem}")
        region = str(extra.get("region") or first_region).strip()
        if region not in seen_names:
            raise ValueError(f"extra_sources #{idx} region {region!r} is not a configured region.")
        base_id = _slug(extra.get("id") or name)
        source_id = base_id
        suffix = 2
        while source_id in used_ids:
            source_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(source_id)
        extra_sources.append(
            {
                "id": source_id,
                "name": name,
                "url": url,
                "kind": str(extra.get("kind") or "html"),
                "region": region,
                "neighborhood": str(extra.get("neighborhood") or ""),
            }
        )

    categories = [str(c).strip() for c in (a.get("categories") or []) if str(c).strip()]
    invalid_categories = [c for c in categories if c not in CATEGORIES]
    if invalid_categories:
        raise ValueError(
            f"Unknown categories {invalid_categories}; choose from {', '.join(CATEGORIES)}."
        )

    telegram_user_id = str(a.get("telegram_user_id") or "").strip()
    if validate_optional_digits(telegram_user_id):
        raise ValueError("telegram_user_id must be digits only.")

    test_recipient_email = str(a.get("test_recipient_email") or "").strip()
    if validate_optional_email(test_recipient_email):
        raise ValueError(f"Invalid test_recipient_email: {test_recipient_email!r}")
    smtp_from_email = str(a.get("smtp_from_email") or "").strip()
    if validate_optional_email(smtp_from_email):
        raise ValueError(f"Invalid smtp_from_email: {smtp_from_email!r}")
    smtp_port = str(a.get("smtp_port") or 2525).strip()
    if validate_port(smtp_port):
        raise ValueError(f"Invalid smtp_port: {smtp_port!r}")

    board_pin = str(a.get("board_pin") or "1225").strip()
    if validate_pin(board_pin):
        raise ValueError("board_pin must be 4-8 digits.")
    public_board_url = str(a.get("public_board_url") or "").strip()
    if validate_url(public_board_url):
        raise ValueError(f"Invalid public_board_url: {public_board_url!r}")

    keys_raw = a.get("keys") or {}
    if not isinstance(keys_raw, dict):
        raise ValueError("'keys' must be an object mapping key names to secret values.")
    unknown = sorted(set(keys_raw) - set(KEY_FILES))
    if unknown:
        raise ValueError(
            f"Unknown key file(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(KEY_FILES))}"
        )
    keys = {name: str(val).strip() for name, val in keys_raw.items() if str(val or "").strip()}
    models = normalize_models(a.get("models"), keys=keys)

    target_raw = str(a.get("target") or "local").strip().lower()
    if target_raw not in ("local", "instabox"):
        raise ValueError("target must be 'local' or 'instabox'.")
    deploy = str(a.get("deploy") or "").strip().lower()
    if not deploy:
        deploy = "local" if target_raw == "local" else "files"
    if deploy not in ("local", "workspace", "instabox", "files"):
        raise ValueError("deploy must be one of: local, workspace, instabox, files.")
    if target_raw == "instabox" and deploy != "instabox":
        deploy = "files"
    target = "instabox" if deploy == "instabox" else "local"

    instabox_raw = a.get("instabox") or {}
    if not isinstance(instabox_raw, dict):
        raise ValueError("'instabox' must be an object with 'machine' and 'create'.")
    machine = str(instabox_raw.get("machine") or "toydrive").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", machine):
        raise ValueError("InstaBox machine name must be 1-63 letters, digits, '.', '_' or '-'.")
    instabox_create = bool(instabox_raw.get("create", False))

    normalized = {
        "display_name": display_name,
        "metro": metro,
        "state": state,
        "home_area": str(a.get("home_area") or metro).strip(),
        "timezone": timezone,
        "personality": personality,
        "personality_custom": str(a.get("personality_custom") or "").strip(),
        "bot_name": bot_name,
        "bot_emoji": bot_emoji,
        "regions": regions,
        "eventbrite_cities": eventbrite_cities,
        "extra_sources": extra_sources,
        "categories": categories or ["toy", "volunteer_shift", "essentials"],
        "availability": a.get("availability") or ["Saturday 09:00-13:00", "Sunday 09:00-13:00", "Weekdays 17:30-19:30"],
        "notify_urgencies": a.get("notify_urgencies") or ["high", "medium"],
        "quiet_hours": a.get("quiet_hours") or {"start": "21:00", "end": "08:00"},
        "telegram_user_id": telegram_user_id or None,
        "test_recipient_email": test_recipient_email,
        "smtp_host": str(a.get("smtp_host") or "smtp-relay.brevo.com").strip(),
        "smtp_port": int(smtp_port),
        "smtp_from_email": smtp_from_email,
        "smtp_from_name": str(a.get("smtp_from_name") or "ToyDrive Dispatch (Test Mode)").strip(),
        "google_calendar_id": str(a.get("google_calendar_id") or "").strip(),
        "google_calendar_json_path": str(a.get("google_calendar_json_path") or "").strip(),
        "board_pin": board_pin,
        "public_board_url": public_board_url,
        "keys": keys,
        "models": models,
        "deploy": deploy,
        "instabox": {"machine": machine, "create": instabox_create},
        "target": target,
    }
    if a.get("google_calendar_json"):
        normalized["google_calendar_json"] = str(a["google_calendar_json"])
    return normalized


def default_answers(*, metro: str = "San Francisco Bay Area", state: str = "CA",
                    city: str = "San Francisco", lat: float = 37.7749, lng: float = -122.4194) -> dict:
    return normalize_answers(
        {
            "display_name": "Your Name",
            "metro": metro,
            "state": state,
            "home_area": metro,
            "timezone": suggest_timezone(state),
            "personality": "santa",
            "regions": [{"name": city, "city": city, "lat": lat, "lng": lng, "radius_m": 25000}],
            "eventbrite_cities": [city],
            "models": {"preset": "skip"},
            "deploy": "local",
        }
    )


# --------------------------------------------------------------------------- #
# Interactive questionnaire
# --------------------------------------------------------------------------- #
def _ask_validated(
    ui: UI,
    prompt: str,
    default: str,
    validator: Callable[[str], str | None] | None = None,
) -> str:
    while True:
        value = ui.ask(prompt, default)
        problem = validator(value) if validator else None
        if not problem:
            return value
        ui.error(problem)


def _ask_secret_validated(ui: UI, prompt: str, key_name: str, *, validate: bool) -> str:
    while True:
        value = ui.ask(prompt, "", secret=True)
        if not value:
            return ""
        if not validate:
            return value
        ok, message = validate_key(key_name, value)
        if ok:
            ui.success(f"{KEY_LABELS.get(key_name, key_name)} looks valid.")
            return value
        ui.error(f"Validation failed ({message}). Leave blank to skip, or try again.")


def _prompt_region_coords(ui: UI, city: str, state: str) -> tuple[float, float]:
    while True:
        with ui.status(f"Looking up {city}, {state} on OpenStreetMap…"):
            candidates = geocode_candidates(city, state)
        if candidates:
            top = candidates[0]
            ui.success(
                f"Found: {top['display_name']} ({top['lat']:.4f}, {top['lng']:.4f})"
            )
            if ui.confirm("Use this location?", True):
                return float(top["lat"]), float(top["lng"])
            if len(candidates) > 1:
                ui.info("Other matches:")
                for idx, hit in enumerate(candidates[1:4], start=2):
                    ui.line(f"  {idx}. {hit['display_name']} ({hit['lat']:.4f}, {hit['lng']:.4f})")
            choice = ui.ask(
                "Pick a match number, type another city name, or 'manual' for coordinates",
                "manual",
            )
            if choice.isdigit():
                index = int(choice)
                if 1 <= index <= len(candidates):
                    hit = candidates[index - 1]
                    return float(hit["lat"]), float(hit["lng"])
                ui.error(f"Choose a number between 1 and {len(candidates)}.")
                continue
            if choice.lower() != "manual":
                city = choice
                continue
        else:
            ui.warn(
                "Couldn't find that city automatically (offline or unknown). "
                "You can enter coordinates manually, or skip them to disable structured feeds for this region."
            )
            if not ui.confirm("Enter latitude/longitude manually?", True):
                return 0.0, 0.0
        lat = float(_ask_validated(ui, "  Latitude (0 to skip)", "0", validate_lat))
        lng = float(_ask_validated(ui, "  Longitude (0 to skip)", "0", validate_lng))
        if lat == 0.0 and lng == 0.0:
            ui.warn("Coordinates skipped — structured feeds for this region will be disabled.")
        return lat, lng


def interactive(
    ui: UI, *, out_dir: Path, target: str = "local", validate: bool = False
) -> dict | None:
    # ---- Step 1: Identity -------------------------------------------------
    ui.step(1, 8, "Identity")
    display_name = _ask_validated(ui, "Your name (used for email sign-off)", "Your Name", _non_empty)
    metro = _ask_validated(
        ui,
        "Metro area (e.g. 'Austin, TX' or 'San Francisco Bay Area')",
        "San Francisco Bay Area",
        _non_empty,
    )
    tail = metro.rsplit(",", 1)[-1].strip().upper() if "," in metro else ""
    if tail in US_STATES:
        state = tail
        ui.info(f"State: {state} ({US_STATES[state]})")
    else:
        state = _ask_validated(ui, "State (2-letter code, e.g. CA)", "CA", validate_state).upper()
    home_area = _ask_validated(ui, "Home area / neighborhood", metro, _non_empty)
    timezone = _ask_validated(
        ui, f"Timezone (IANA name; suggested for {state})", suggest_timezone(state), validate_timezone
    )

    # ---- Step 2: Personality ---------------------------------------------
    ui.step(2, 8, "Personality")
    ui.info("Pick the voice your helper uses in chat:")
    personality = ui.choose(
        "Personality preset",
        [
            ("santa", "🎅 Local Santa", "warm, cheerful, funny in short bursts"),
            ("warm", "🤝 Neighborly Helper", "warm and competent, no holiday theme"),
            ("terse", "📋 Dispatch", "facts, deadlines, links — no filler"),
            ("custom", "✍️  Custom", "describe your own voice"),
        ],
        "santa",
    )
    personality_custom = ""
    if personality == "custom":
        personality_custom = _ask_validated(
            ui, "Describe the bot's voice", "warm, concise, practical", _non_empty
        )
    preset = PERSONALITY_PRESETS.get(personality, PERSONALITY_PRESETS["warm"])
    if ui.confirm(f"Use preset name '{preset['bot_name']}' and emoji {preset['emoji']}?", True):
        bot_name, bot_emoji = preset["bot_name"], preset["emoji"]
    else:
        bot_name = _ask_validated(ui, "Bot name", preset["bot_name"], _non_empty)
        bot_emoji = _ask_validated(ui, "Bot emoji", preset["emoji"], _non_empty)

    # ---- Step 3: Regions --------------------------------------------------
    ui.step(3, 8, "Regions")
    ui.info(
        "Add the areas you want monitored. Each region center powers the structured "
        "Idealist and Eventbrite feeds."
    )
    default_city = metro.split(",")[0].strip() or metro
    if "bay area" in default_city.lower():
        default_city = "San Francisco"
    regions: list[dict[str, Any]] = []
    while True:
        idx = len(regions) + 1
        if idx == 1:
            name = _ask_validated(ui, "Region name", default_city, _non_empty)
        else:
            name = _ask_validated(ui, f"Region {idx} name", f"Region {idx}", _non_empty)
        city = _ask_validated(ui, "  Center city", name, _non_empty)
        lat, lng = _prompt_region_coords(ui, city, state)
        radius = int(
            _ask_validated(ui, "  Search radius in meters", "25000", validate_radius)
        )
        regions.append({"name": name, "city": city, "lat": lat, "lng": lng, "radius_m": radius})
        if not ui.confirm("Add another region?", False):
            break

    # ---- Step 4: Sources --------------------------------------------------
    ui.step(4, 8, "Sources")
    default_cities = ", ".join(dict.fromkeys(r["city"] for r in regions))
    raw_cities = ui.ask(
        "Eventbrite cities (comma-separated; type 'none' to skip)", default_cities
    )
    if raw_cities.strip().lower() in ("none", "-", "skip"):
        raw_cities = ""
    eventbrite_cities = [part.strip() for part in raw_cities.split(",") if part.strip()]
    ui.info("You can also add specific local nonprofit pages for your metro (optional).")
    extra_sources: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    region_names = [r["name"] for r in regions]
    while ui.confirm("Add a local nonprofit page?", False):
        org_name = _ask_validated(ui, "  Organization / page name", "", _non_empty)
        url = _ask_validated(ui, "  Page URL (https://...)", "", lambda v: validate_public_url(v, allow_empty=False))
        region = region_names[0]
        if len(region_names) > 1:
            region = _ask_validated(
                ui,
                f"  Region ({' / '.join(region_names)})",
                region_names[0],
                lambda v: None if v in region_names else f"Choose one of: {', '.join(region_names)}",
            )
        base_id = _slug(org_name)
        source_id, suffix = base_id, 2
        while source_id in used_ids:
            source_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(source_id)
        extra_sources.append(
            {"id": source_id, "name": org_name, "url": url, "kind": "html", "region": region}
        )
        ui.success(f"Added source: {org_name}")

    # ---- Step 5: Models ---------------------------------------------------
    ui.step(5, 8, "Models")
    ui.info(
        "Choose how the OpenClaw agent thinks. You can skip this and still run the local board; "
        "your choice writes openclaw.models.json and updates the sandbox policy's inference hosts."
    )
    keys: dict[str, str] = {}
    model_choice = ui.choose(
        "Model setup",
        [
            ("default", "Default chain", "Meta Ember -> OpenRouter free -> Gemini (needs keys)"),
            ("openrouter", "OpenRouter only", "one OpenRouter model (free or paid), one key"),
            ("openai_compatible", "OpenAI-compatible endpoint", "custom base URL + model ID"),
            ("local", "Local model", "Ollama / llama.cpp / vLLM URL, no key"),
            ("skip", "Skip for now", "configure later; local board still works"),
        ],
        "skip",
    )
    models_cfg: dict[str, Any] = {"preset": model_choice}
    if model_choice == "default":
        ui.info("Default chain: Meta Ember (primary) -> OpenRouter free tiers -> Gemini fallback.")
        for key_name in ("meta_model", "openrouter", "gemini_key"):
            value = _ask_secret_validated(
                ui, f"  {KEY_LABELS[key_name]} (blank to skip)", key_name, validate=validate
            )
            if value:
                keys[key_name] = value
        if not any(keys.get(k) for k in ("meta_model", "openrouter", "gemini_key")):
            ui.warn("No model keys provided yet; add them later by re-running ./setup.sh.")
    elif model_choice == "openrouter":
        models_cfg["model_id"] = _ask_validated(
            ui,
            "  OpenRouter model ID",
            "nvidia/nemotron-3.5-lightning:free",
            validate_model_id,
        )
        value = _ask_secret_validated(
            ui, "  OpenRouter API key (blank to skip)", "openrouter", validate=validate
        )
        if value:
            keys["openrouter"] = value
    elif model_choice in ("openai_compatible", "local"):
        default_url = (
            "http://host.docker.internal:11434/v1"
            if model_choice == "local"
            else "https://api.example.com/v1"
        )
        base_url = _ask_validated(ui, "  Base URL (OpenAI-compatible)", default_url, validate_base_url)
        default_model = "llama3.1" if model_choice == "local" else ""
        if default_model:
            model_id = _ask_validated(ui, "  Model ID", default_model, validate_model_id)
        else:
            model_id = _ask_validated(ui, "  Model ID", "", validate_model_id)
        models_cfg.update({"base_url": base_url, "model_id": model_id})
        if model_choice == "openai_compatible":
            value = _ask_secret_validated(
                ui, "  API key (blank if endpoint needs none)", "custom_model", validate=validate
            )
            if value:
                keys["custom_model"] = value
    else:
        ui.info("Skipped model selection; openclaw.models.json stays empty until you configure one.")

    # ---- Step 6: Integrations --------------------------------------------
    ui.step(6, 8, "Integrations (all optional)")
    ui.info(
        "Everything here is optional — the local board works with no accounts or keys. "
        "Tokens are stored in keys/ (chmod 600) and never echoed back."
    )
    board_pin = "1225"
    public_board_url = ""
    test_recipient_email = ""
    smtp_host = "smtp-relay.brevo.com"
    smtp_port = "2525"
    smtp_from_email = ""
    smtp_from_name = "ToyDrive Dispatch (Test Mode)"
    google_calendar_id = ""
    google_calendar_json_path = ""
    telegram_user_id = ""
    if ui.confirm("Configure optional integrations now?", False):
        ui.info("Board access:")
        board_pin = _ask_validated(ui, "  Board PIN for Claim/Done/Release (4-8 digits)", "1225", validate_pin)
        public_board_url = _ask_validated(
            ui, "  Public board URL (optional; blank to skip)", "", validate_optional_url
        )
        test_recipient_email = _ask_validated(
            ui, "  Test inbox email — drafts are sent ONLY here (optional)", "", validate_optional_email
        )

        ui.info("\nTelegram (optional): create a bot with @BotFather; get your numeric ID from @userinfobot.")
        telegram_token = _ask_secret_validated(ui, "  Telegram bot token", "telegram", validate=validate)
        if telegram_token:
            keys["telegram"] = telegram_token
        telegram_user_id = _ask_validated(
            ui, "  Your numeric Telegram user ID (optional)", "", validate_optional_digits
        )

        if ui.confirm("  Enable ScaleDown HTML compression (optional)?", False):
            value = _ask_secret_validated(ui, "  ScaleDown API key", "scaledown", validate=validate)
            if value:
                keys["scaledown"] = value

        if ui.confirm("Configure SMTP test-sink sending now?", False):
            smtp_host = _ask_validated(ui, "  SMTP host", smtp_host, _non_empty)
            smtp_port = _ask_validated(ui, "  SMTP port", smtp_port, validate_port)
            smtp_from_name = _ask_validated(ui, "  From name", smtp_from_name, _non_empty)
            smtp_from_email = _ask_validated(ui, "  Verified sender email", "", validate_optional_email)
            username = ui.ask("  SMTP username", "", secret=True)
            if username:
                keys["smtp_username"] = username
            password = ui.ask("  SMTP password", "", secret=True)
            if password:
                keys["smtp_password"] = password

        if ui.confirm("Configure Google Calendar sync now?", False):
            google_calendar_id = _ask_validated(
                ui, "  Calendar ID (Calendar settings → Integrate calendar)", "", _non_empty
            )
            google_calendar_json_path = _ask_validated(
                ui, "  Path to service-account JSON key", "", validate_json_file
            )
            google_calendar_json_path = str(Path(google_calendar_json_path).expanduser().resolve())

    # ---- Step 7: Where should it run? ------------------------------------
    ui.step(7, 8, "Where should it run?")
    deploy = ui.choose(
        "Deployment target",
        [
            ("local", "Local demo only", "write config + local board; no OpenClaw/VM changes"),
            ("workspace", "OpenClaw on this computer", "install skill/plugin + config into ~/.openclaw"),
            ("instabox", "InstaBox VM", "guided deploy to an InstaBox machine (private port 8080)"),
            ("files", "Generate files only", "advanced: deploy manually later"),
        ],
        "local",
    )
    target = "instabox" if deploy == "instabox" else "local"
    instabox_info = {"machine": "toydrive", "create": False}
    if deploy == "workspace":
        home = Path(os.environ.get("OPENCLAW_HOME") or (Path.home() / ".openclaw"))
        ui.info(
            f"Will install the ToyDrive skill/plugin + config into {home}/workspace and merge "
            f"models config into {home}/openclaw.json (previous file backed up first)."
        )
        if shutil.which("openclaw") is None:
            ui.warn(
                "OpenClaw CLI not found on PATH — files will still be installed; install OpenClaw "
                "(https://docs.openclaw.ai/start/getting-started) to run the gateway."
            )
    elif deploy == "instabox":
        from setup.deploy import instabox_discover, resolve_instabox_cli

        ui.info(
            "InstaBox gives the agent an always-on Linux VM (free tier: 4 vCPU / 8 GiB).\n"
            "  • Sign up / sign in at https://instabox.sh/ (or run `npx instabox@latest` once — it signs in and installs the CLI)\n"
            "  • Optional API key: InstaBox dashboard → API keys (pasted hidden; stored in keys/instabox at 0600)\n"
            "  • Free-plan machines pause after 30 min idle; scripts/keepalive.sh keeps it awake while demoing\n"
            "  • Only port 8080 is published (private token link). The OpenClaw gateway is never published."
        )
        cli = resolve_instabox_cli()
        if cli is None:
            ui.warn("InstaBox CLI not found; deploy will try `npx -y instabox@latest` if Node/npx is available.")
        else:
            ui.info(f"Using InstaBox CLI: {' '.join(cli)}")
        api_key = ""
        if ui.confirm(
            "Paste an InstaBox API key now? (skip if already signed in via `instabox login`)", False
        ):
            api_key = ui.ask("  InstaBox API key", "", secret=True)
            if api_key:
                keys["instabox"] = api_key
        discover_env = {**os.environ}
        if api_key:
            discover_env["INSTABOX_API_KEY"] = api_key
        discover = instabox_discover(config_dir=out_dir, env=discover_env)
        machines = discover.get("machines") or []
        names = [str(m["name"]) for m in machines]
        if discover.get("authed"):
            ui.success("InstaBox sign-in detected.")
            if names:
                ui.info(
                    "Existing machines: "
                    + ", ".join(
                        f"{m['name']} ({m['state']})" if m.get("state") else str(m["name"])
                        for m in machines
                    )
                )
            else:
                ui.info("No machines on this account yet; deploy can create one for you.")
        elif cli is not None:
            ui.warn(
                f"Not signed in to InstaBox yet ({discover.get('error') or 'no session'}). "
                "Run `npx instabox@latest login` in another terminal, or paste an API key above. "
                "Deploy will verify before changing anything."
            )
        default_machine = names[0] if names else "toydrive"
        machine = _ask_validated(
            ui,
            "  InstaBox machine name",
            default_machine,
            lambda v: None
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", v)
            else "Use 1-63 letters, digits, '.', '_' or '-'.",
        )
        create_flag = False
        if machine not in names:
            ui.info(f"Machine '{machine}' is not on the account yet.")
            create_flag = ui.confirm(
                f"  Create InstaBox machine '{machine}' during deploy if it doesn't exist?", True
            )
        instabox_info = {"machine": machine, "create": create_flag}
        ui.info(
            "Tailscale/VPN: if the VM already has Tailscale on a tailnet, deploy reuses it. "
            "Otherwise the final card lists the exact `tailscale up` + phone pairing steps (never Funnel)."
        )

    answers = normalize_answers(
        {
            "display_name": display_name,
            "metro": metro,
            "state": state,
            "home_area": home_area,
            "timezone": timezone,
            "personality": personality,
            "personality_custom": personality_custom,
            "bot_name": bot_name,
            "bot_emoji": bot_emoji,
            "regions": regions,
            "eventbrite_cities": eventbrite_cities,
            "extra_sources": extra_sources,
            "telegram_user_id": telegram_user_id or None,
            "test_recipient_email": test_recipient_email,
            "smtp_host": smtp_host,
            "smtp_port": int(smtp_port),
            "smtp_from_email": smtp_from_email,
            "smtp_from_name": smtp_from_name,
            "google_calendar_id": google_calendar_id,
            "google_calendar_json_path": google_calendar_json_path,
            "board_pin": board_pin,
            "public_board_url": public_board_url,
            "keys": keys,
            "models": models_cfg,
            "deploy": deploy,
            "instabox": instabox_info,
            "target": target,
        }
    )

    # ---- Step 8: Review ---------------------------------------------------
    ui.step(8, 8, "Review")
    sources_preview = generate_sources(answers)["sources"]
    kinds = {kind: sum(1 for s in sources_preview if s["kind"] == kind) for kind in ("idealist", "eventbrite", "html")}
    integrations = []
    if answers["test_recipient_email"]:
        integrations.append(f"test inbox {answers['test_recipient_email']}")
    if answers["telegram_user_id"] or keys.get("telegram"):
        integrations.append("Telegram")
    if keys.get("scaledown"):
        integrations.append("ScaleDown")
    if keys.get("smtp_password") or keys.get("smtp_username"):
        integrations.append("SMTP")
    if answers["google_calendar_id"] or answers.get("google_calendar_json_path"):
        integrations.append("Google Calendar")
    policy_preview = generate_policy_dict(answers, answers["models"])
    policy_groups = policy_preview["network_policies"]
    policy_endpoints = sum(len(g.get("endpoints") or []) for g in policy_groups.values())
    deploy_label = {
        "local": "local demo only",
        "workspace": "OpenClaw workspace on this computer",
        "instabox": f"InstaBox VM '{instabox_info['machine']}'"
        + (" (create if missing)" if instabox_info.get("create") else ""),
        "files": "generate files only",
    }[deploy]
    ui.table(
        [
            ("Name", answers["display_name"]),
            ("Metro", f"{answers['metro']} ({answers['state']})"),
            ("Home area", answers["home_area"]),
            ("Timezone", answers["timezone"]),
            ("Helper", f"{answers['bot_name']} {answers['bot_emoji']} ({answers['personality']})"),
            ("Regions", ", ".join(f"{r['name']} ({r['city']})" for r in answers["regions"])),
            (
                "Sources",
                f"{len(sources_preview)} total — {kinds['idealist']} Idealist, "
                f"{kinds['eventbrite']} Eventbrite, {kinds['html']} local page(s)",
            ),
            ("Models", model_chain_label(answers["models"])),
            ("Integrations", ", ".join(integrations) if integrations else "none (local demo mode)"),
            ("Deploy", deploy_label),
            ("Policy", f"{policy_endpoints} allowlisted endpoint(s) in {len(policy_groups)} group(s)"),
            ("Board PIN", answers["board_pin"]),
            (
                "Output",
                f". (this repo, target: {target})"
                if out_dir.resolve() == REPO_ROOT.resolve()
                else f"{out_dir} (target: {target})",
            ),
        ]
    )
    existing = [
        rel
        for rel in list(build_files(answers, out_dir=out_dir, target=target)) + list(_secret_files(answers))
        if (out_dir / rel).is_file()
    ]
    if existing:
        ui.info(
            f"Note: {len(existing)} existing file(s) (including any shipped example config) "
            "will be saved under .local/setup-backups/ before being personalized."
        )
    if not ui.confirm("Write these files?", True):
        return None
    return answers


def validate_optional_url(value: str) -> str | None:
    return validate_url(value, allow_empty=True)


# --------------------------------------------------------------------------- #
# DB init
# --------------------------------------------------------------------------- #
def _cli_path(out_dir: Path) -> Path:
    local = out_dir / "skills" / "toydrive" / "toydrive_cli.py"
    return local if local.is_file() else REPO_ROOT / "skills" / "toydrive" / "toydrive_cli.py"


def _run_cli(out_dir: Path, args: list[str], env: dict[str, str]) -> dict:
    import subprocess

    proc = subprocess.run(
        [sys.executable, str(_cli_path(out_dir)), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(out_dir),
    )
    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = (proc.stderr or stdout or "").strip()[-400:]
        raise RuntimeError(f"{args[0]} failed: {detail}")
    lines = stdout.splitlines()
    if not lines:
        raise RuntimeError(f"{args[0]} produced no output")
    return json.loads(lines[-1])


def run_init_db(out_dir: Path, *, seed_demo_now: bool = True) -> dict:
    """Create the local SQLite DB, seed generated sources, and optionally demo needs."""
    out_dir = Path(out_dir)
    local = out_dir / ".local"
    local.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "TOYDRIVE_DB_PATH": str(local / "toydrive.db"),
        "TOYDRIVE_ICS_DIR": str(local / "ics"),
        "TOYDRIVE_CONFIG_DIR": str(out_dir),
        "TOYDRIVE_SKIP_DOTENV": "1",
    }
    payload = _run_cli(
        out_dir,
        ["init-db", "--seed-config", str(out_dir / "config" / "sources.yaml")],
        env,
    )
    if seed_demo_now:
        demo_cfg = out_dir / "config" / "demo_needs.yaml"
        if not demo_cfg.is_file():
            demo_cfg = REPO_ROOT / "config" / "demo_needs.yaml"
        if demo_cfg.is_file():
            demo = _run_cli(out_dir, ["seed-demo", "--config", str(demo_cfg)], env)
            payload = {
                **payload,
                "demo_inserted": len(demo.get("inserted_ids") or []),
                "demo_updated": len(demo.get("updated_ids") or []),
            }
    return payload


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _run_deploy(out_dir: Path, answers: dict, *, dry_run: bool = False) -> dict | None:
    deploy = answers.get("deploy") or "local"
    target = answers.get("target") or "local"
    if deploy == "workspace":
        from setup.deploy import install_workspace

        res = install_workspace(out_dir, dry_run=dry_run, target=target)
        return {"kind": "workspace", **res}
    if deploy == "instabox":
        from setup.deploy import deploy_instabox

        info = answers.get("instabox") or {}
        res = deploy_instabox(
            out_dir,
            machine=str(info.get("machine") or "toydrive"),
            create=bool(info.get("create")),
            api_key=(answers.get("keys") or {}).get("instabox"),
            dry_run=dry_run,
            check_only=dry_run,
        )
        return {"kind": "instabox", **res}
    return None


def _print_dry_run(ui: UI, out_dir: Path, answers: dict, target: str) -> None:
    result_files = build_files(answers, out_dir=out_dir, target=target)
    for rel, content in result_files.items():
        ui.line(f"\n--- {rel} ---\n{content}")
    secret_names = sorted(_secret_files(answers))
    ui.info(f"\n[dry-run] would also write key files: {', '.join(secret_names) if secret_names else 'none'}")
    deploy = answers.get("deploy") or "local"
    if deploy in ("workspace", "instabox"):
        try:
            plan = _run_deploy(out_dir, answers, dry_run=True)
        except Exception as exc:
            ui.warn(f"[dry-run] deploy plan unavailable: {exc}")
            plan = None
        if plan:
            ui.info(f"\n[dry-run] deploy plan ({deploy}):")
            for action in plan.get("actions") or []:
                ui.info(f"   • {action}")
            if plan.get("manual_steps"):
                ui.info("   Manual steps after deploy:")
                for step in plan["manual_steps"]:
                    ui.info(f"     - {step}")
    ui.info(f"[dry-run] nothing was written to {out_dir}")


def _final_panel(
    ui: UI,
    out_dir: Path,
    answers: dict,
    target: str,
    db_payload: dict | None,
    deploy_result: dict | None = None,
) -> None:
    pin = answers.get("board_pin") or "1225"
    models_label = model_chain_label(answers.get("models") or {"preset": "skip"})
    kind = (deploy_result or {}).get("kind")
    if kind == "instabox" and not deploy_result.get("dry_run"):
        lines = [
            f"Deployed to InstaBox VM '{deploy_result.get('machine')}'",
            f"Board (private): {deploy_result.get('board_url') or '(see instabox port ls)'}   Board PIN: {pin}",
            f"Models: {models_label}",
        ]
        if deploy_result.get("reused_tailscale"):
            lines.append("Reused existing Tailscale tailnet (no VPN re-setup needed).")
        for warning in deploy_result.get("warnings") or []:
            lines.append(f"Note: {warning}")
        manual = deploy_result.get("manual_steps") or []
        if manual:
            lines.append("Still manual:")
            lines.extend(f"  {i + 1}. {step}" for i, step in enumerate(manual))
        ui.panel("🎁 You're all set!", lines, accent="#15803d")
        return
    if kind == "instabox" and deploy_result.get("dry_run"):
        lines = [f"Dry-run deploy plan for InstaBox VM '{deploy_result.get('machine')}':"]
        lines.extend(f"  • {a}" for a in deploy_result.get("actions") or [])
        lines.append("Nothing was written or deployed.")
        ui.panel("🎁 Dry run complete", lines, accent="#b45309")
        return
    if kind == "workspace" and not deploy_result.get("dry_run"):
        lines = [
            f"Installed ToyDrive into {deploy_result.get('workspace')}",
            f"Merged model config into {deploy_result.get('openclaw_json')} (previous file backed up).",
            f"Models: {models_label}",
            "Restart OpenClaw if it is already running, then ask your bot: \"What's urgent near me?\"",
            f"Board PIN: {pin}",
        ]
        ui.panel("🎁 You're all set!", lines, accent="#15803d")
        return
    if kind == "workspace" and deploy_result.get("dry_run"):
        lines = ["Dry-run workspace install plan:"]
        lines.extend(f"  • {a}" for a in deploy_result.get("actions") or [])
        lines.append("Nothing was written.")
        ui.panel("🎁 Dry run complete", lines, accent="#b45309")
        return
    if target == "instabox":
        ui.panel(
            "🎁 You're all set!",
            [
                "Config written for an InstaBox deployment (paths under /data).",
                "Deploy later with: ./setup.sh --deploy instabox --machine <name> (guided),",
                "or follow the Deploying to InstaBox steps in README.md.",
            ],
            accent="#15803d",
        )
        return
    in_repo = out_dir.resolve() == REPO_ROOT.resolve()
    command = "./try-local.sh" if in_repo else f'./try-local.sh --config-dir "{out_dir}"'
    lines = [f"Run:  {command}"]
    if db_payload is not None:
        demo = db_payload.get("demo_inserted", 0) + db_payload.get("demo_updated", 0)
        lines.append(
            f"Database: ready (.local/toydrive.db) — {db_payload.get('seeded_sources', 0)} sources, "
            f"{demo} sample needs"
        )
    else:
        lines.append("Database: run the command above (it creates and seeds it for you)")
    lines.extend(
        [
            f"Board: http://127.0.0.1:8080   Board PIN: {pin}",
            f"Models: {models_label}",
            "Try it: claim a sample need, then explore My Claims, Test Outbox, and Security Log.",
            "Next (optional): see README.md for Telegram, Google Calendar, and InstaBox deploy.",
        ]
    )
    ui.panel("🎁 You're all set!", lines, accent="#15803d")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="setup.wizard", description="ToyDrive Dispatch setup wizard")
    parser.add_argument("--answers", help="JSON answers file (non-interactive)")
    parser.add_argument("--defaults", action="store_true", help="Use built-in demo answers (non-interactive)")
    parser.add_argument("--out", default=".", help="Output directory (default: current directory)")
    parser.add_argument("--target", choices=("local", "instabox"), default=None,
                        help="Config target: local trial (default) or InstaBox VM")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be written without writing")
    parser.add_argument("--validate", action="store_true", help="Live-validate provided API keys")
    parser.add_argument("--init-db", action="store_true", help="Also create the local DB and seed sources + demo needs")
    parser.add_argument("--no-init-db", action="store_true", help="Never create the local DB")
    parser.add_argument("--no-seed-demo", action="store_true", help="Skip seeding labeled demo needs with --init-db")
    parser.add_argument("--answers-out", help="Interactive mode: save non-secret answers to this JSON file")
    parser.add_argument("--deploy", choices=("local", "workspace", "instabox", "files"), default=None,
                        help="Where to deploy after writing config (default: local / files for instabox target)")
    parser.add_argument("--machine", default=None, help="InstaBox machine name for --deploy instabox")
    parser.add_argument("--create-machine", action="store_true",
                        help="Create the InstaBox machine during --deploy instabox if it does not exist")
    parser.add_argument("--plain", action="store_true", help="Plain output (no colours or panels)")
    args = parser.parse_args(argv)

    ui = UI(plain=args.plain)
    out_dir = Path(args.out).expanduser().resolve()
    if out_dir.exists() and not out_dir.is_dir():
        ui.error(f"Output path is not a directory: {out_dir}")
        return 2

    try:
        if args.answers:
            raw = json.loads(Path(args.answers).read_text(encoding="utf-8"))
            answers = normalize_answers(raw)
            interactive_mode = False
        elif args.defaults:
            answers = default_answers()
            interactive_mode = False
        else:
            if not sys.stdin.isatty():
                ui.error("Interactive setup needs a terminal. Use --answers FILE or --defaults for automation.")
                return 2
            ui.banner()
            try:
                answers = interactive(ui, out_dir=out_dir, target=args.target or "local", validate=args.validate)
            except (KeyboardInterrupt, EOFError):
                ui.line()
                ui.warn("Setup cancelled — nothing was written.")
                return 130
            if answers is None:
                ui.warn("Setup cancelled — nothing was written.")
                return 0
            interactive_mode = True
            if args.answers_out:
                safe = {k: v for k, v in answers.items() if k not in ("keys", "google_calendar_json")}
                dest = Path(args.answers_out).expanduser().resolve()
                _atomic_write(dest, json.dumps(safe, indent=2) + "\n", 0o600)
                ui.success(f"Saved non-secret answers to {dest}")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        ui.error(str(exc))
        return 1

    if not interactive_mode:
        if args.target and args.deploy is None and args.target == "instabox" and answers.get("deploy") == "local":
            answers["deploy"] = "files"
        if args.deploy:
            answers["deploy"] = args.deploy
        if args.target:
            answers["target"] = args.target
        if answers.get("deploy") == "instabox":
            answers["target"] = "instabox"
        elif args.target == "instabox" and answers.get("deploy") == "files":
            answers["target"] = "instabox"
        elif args.target == "local" and args.deploy is None:
            answers["target"] = "local"
        if args.machine:
            answers["instabox"] = {**(answers.get("instabox") or {}), "machine": args.machine}
        if args.create_machine:
            answers["instabox"] = {**(answers.get("instabox") or {}), "create": True}

    target = answers.get("target") or "local"

    if args.validate and not interactive_mode:
        failed = False
        for name, value in (answers.get("keys") or {}).items():
            if not value:
                continue
            ok, msg = validate_key(name, str(value))
            ui.line(f"validate {name}: {'OK' if ok else 'FAIL'} ({msg})")
            if not ok:
                failed = True
        if failed:
            return 1

    if args.dry_run:
        try:
            _print_dry_run(ui, out_dir, answers, target)
        except (OSError, ValueError, RuntimeError) as exc:
            ui.error(str(exc))
            return 1
        return 0

    try:
        result = write_setup(out_dir, answers, target=target, backup=True)
    except (OSError, ValueError, RuntimeError) as exc:
        ui.error(str(exc))
        return 1

    if result["written"]:
        ui.success(f"Wrote {len(result['written'])} file(s) to {out_dir}:")
        for rel in result["written"]:
            ui.line(f"   • {rel}" + ("  (chmod 600)" if rel == ".env" or rel.startswith("keys/") else ""))
    else:
        ui.info(f"All generated files in {out_dir} are already up to date.")
    if result["unchanged"] and result["written"]:
        ui.info(f"Unchanged: {len(result['unchanged'])} file(s)")
    if result["backed_up"]:
        ui.info(
            f"Saved previous versions of {len(result['backed_up'])} file(s) to "
            f"{result['backup_dir']} (safe to delete; shipped example config is preserved there)."
        )

    do_init = bool(args.init_db)
    if interactive_mode and not args.no_init_db and target == "local":
        if ui.confirm("Create the local database and seed sample needs now?", True):
            do_init = True
    db_payload: dict | None = None
    if do_init and target == "local":
        try:
            db_payload = run_init_db(out_dir, seed_demo_now=not args.no_seed_demo)
        except (OSError, RuntimeError, ValueError) as exc:
            ui.error(str(exc))
            return 1
        ui.success(
            f"Database ready: {out_dir / '.local' / 'toydrive.db'} "
            f"(seeded {db_payload.get('seeded_sources', '?')} sources, "
            f"{db_payload.get('demo_inserted', 0) + db_payload.get('demo_updated', 0)} sample needs)"
        )

    deploy = answers.get("deploy") or "local"
    deploy_result: dict | None = None
    if deploy in ("workspace", "instabox"):
        try:
            deploy_result = _run_deploy(out_dir, answers, dry_run=False)
        except Exception as exc:
            ui.error(f"Deploy failed: {exc}")
            ui.warn("Your generated config files were still written; fix the issue and re-run with --deploy.")
            return 1
        if deploy_result:
            for action in deploy_result.get("actions") or []:
                if deploy_result.get("kind") == "instabox":
                    ui.success(action)
                else:
                    ui.info(f"   • {action}")
            for warning in deploy_result.get("warnings") or []:
                ui.warn(warning)

    if interactive_mode or deploy_result is not None or do_init:
        _final_panel(ui, out_dir, answers, target, db_payload, deploy_result)
    else:
        if target != "local":
            ui.info("Next: deploy later with ./setup.sh --deploy instabox --machine <name> (or see README).")
        elif (out_dir / ".local" / "toydrive.db").is_file():
            ui.info("Next: ./try-local.sh" if out_dir.resolve() == REPO_ROOT.resolve()
                    else f'Next: ./try-local.sh --config-dir "{out_dir}"')
        else:
            ui.info("Next: ./setup.sh --init-db (creates the database) or ./try-local.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())
