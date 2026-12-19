#!/usr/bin/env python3
"""ToyDrive Dispatch setup wizard.

Generates a complete, personal ToyDrive configuration from questionnaire
answers: preferences, region centers, structured-feed sources, SOUL.md /
IDENTITY.md personality files, .env, and key files. Secrets are written
only to keys/ (chmod 600) and .env; they are never echoed or embedded in
any other generated file.

Usage:
    python3 -m setup.wizard                 # interactive questionnaire
    python3 -m setup.wizard --answers setup.answers.json --out ./my-toydrive
    python3 -m setup.wizard --answers ... --out ... --dry-run
    python3 -m setup.wizard --answers ... --out ... --validate  # ping APIs

Answers JSON shape: see DEFAULT_ANSWERS / build_files() keys. The wizard is
idempotent: re-running with the same output directory overwrites generated
files with the new answers.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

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


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "area"


def _yaml_dump(data: Any) -> str:
    if yaml is None:
        raise RuntimeError("PyYAML is required (pip install pyyaml)")
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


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
            "timezone": a.get("timezone") or "America/Los_Angeles",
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
                "lat": float(r["lat"]),
                "lng": float(r["lng"]),
                "radius_m": int(r.get("radius_m") or 25_000),
            }
            for r in a["regions"]
        ],
    }


def generate_sources(a: dict) -> dict:
    sources: list[dict] = []
    for r in a["regions"]:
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
                "id": extra["id"],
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


def generate_env(a: dict) -> str:
    keys = a.get("keys") or {}
    lines = [
        "# Generated by setup wizard. Secrets live in keys/ (chmod 600); never commit .env.",
        "TOYDRIVE_DB_PATH=/data/toydrive.db",
        "TOYDRIVE_ICS_DIR=/data/ics",
        "ENABLE_SCALEDOWN=" + ("true" if keys.get("scaledown") else "false"),
        "SCALEDOWN_API_URL=https://api.scaledown.ai/v1/compress",
        "TEST_RECIPIENT_EMAIL=" + str(a.get("test_recipient_email") or "your-test-inbox@example.com"),
        "SMTP_HOST=" + str(a.get("smtp_host") or "smtp-relay.brevo.com"),
        "SMTP_PORT=" + str(a.get("smtp_port") or 2525),
        "BOARD_PIN=" + str(a.get("board_pin") or "1225"),
        "PUBLIC_BOARD_URL=" + str(a.get("public_board_url") or "https://your-board-url.example"),
        "GOOGLE_CALENDAR_ID=" + str(a.get("google_calendar_id") or ""),
    ]
    return "\n".join(lines) + "\n"


# key file name -> env var it feeds at deploy time
KEY_FILES = {
    "openrouter": "OPENROUTER_API_KEY",
    "meta_model": "MODEL_API_KEY",
    "gemini_key": "GEMINI_API_KEY",
    "scaledown": "SCALEDOWN_API_KEY",
    "telegram": "TELEGRAM_BOT_TOKEN",
}


def build_files(a: dict) -> dict[str, str]:
    return {
        "config/preferences.yaml": _yaml_dump(generate_preferences(a)),
        "config/regions.yaml": _yaml_dump(generate_regions(a)),
        "config/sources.yaml": _yaml_dump(generate_sources(a)),
        "SOUL.md": generate_soul(a),
        "IDENTITY.md": generate_identity(a),
        ".env": generate_env(a),
    }


def write_setup(out_dir: Path, a: dict, *, dry_run: bool = False) -> dict:
    files = build_files(a)
    written: list[str] = []
    if not dry_run:
        for rel, content in files.items():
            target = out_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(rel)
        for name, value in (a.get("keys") or {}).items():
            if not value:
                continue
            key_path = out_dir / "keys" / name
            key_path.parent.mkdir(parents=True, exist_ok=True)
            key_path.write_text(str(value).strip() + "\n", encoding="utf-8")
            try:
                key_path.chmod(0o600)
            except OSError:
                pass
            written.append(f"keys/{name} (600)")
        env_path = out_dir / ".env"
        try:
            env_path.chmod(0o600)
        except OSError:
            pass
    return {"files": files, "written": written}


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
# Interactive questionnaire
# --------------------------------------------------------------------------- #
def _ask(prompt: str, default: str = "", *, secret: bool = False) -> str:
    import getpass

    label = f"{prompt} [{default}]: " if default else f"{prompt}: "
    value = (getpass.getpass(label) if secret else input(label)).strip()
    return value or default


def geocode(city: str, state: str) -> tuple[float, float] | None:
    """Best-effort OpenStreetMap Nominatim lookup (no API key)."""
    try:
        import httpx

        r = httpx.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": f"{city}, {state}, USA", "format": "json", "limit": 1},
            headers={"User-Agent": "ToyDriveDispatch-Setup/1.0"},
            timeout=15,
        )
        hits = r.json()
        if hits:
            return float(hits[0]["lat"]), float(hits[0]["lon"])
    except Exception:
        pass
    return None


def interactive() -> dict:
    print("== ToyDrive Dispatch setup ==\nIdentity")
    display_name = _ask("Your name (email sign-off)", "Your Name")
    metro = _ask("Metro area (e.g. 'Austin, TX')", "San Francisco Bay Area")
    state = metro.split(",")[-1].strip() if "," in metro else ""
    if not state:
        state = _ask("State (2-letter code, e.g. CA — needed for Eventbrite URLs)", "CA")
    home_area = _ask("Home area (e.g. 'South Austin, TX')", metro)
    timezone = _ask("Timezone", "America/Los_Angeles")
    print("\nPersonality: santa | warm | terse | custom")
    personality = _ask("Personality preset", "santa").lower()
    custom = _ask("Custom voice description (only if custom)") if personality == "custom" else ""

    print("\nRegions: name each sub-area and its center city. Blank name to finish.")
    regions: list[dict] = []
    while True:
        name = _ask(f"Region {len(regions)+1} name (blank to finish)")
        if not name:
            break
        city = _ask("  Center city", name)
        coords = geocode(city, metro.split(",")[-1].strip())
        if coords:
            print(f"  geocoded: {coords[0]:.4f}, {coords[1]:.4f}")
            lat, lng = coords
        else:
            lat = float(_ask("  Latitude (geocode failed, enter manually)", "0"))
            lng = float(_ask("  Longitude", "0"))
        radius = int(_ask("  Radius meters", "25000"))
        regions.append({"name": name, "city": city, "lat": lat, "lng": lng, "radius_m": radius})
    if not regions:
        regions = [{"name": metro, "city": metro, "lat": 0.0, "lng": 0.0, "radius_m": 25000}]

    keys: dict[str, str] = {}
    print("\nTokens (blank to skip; pasted values are never shown back):")
    for name, label in [
        ("telegram", "Telegram bot token"),
        ("openrouter", "OpenRouter API key"),
        ("meta_model", "Meta Model API key"),
        ("gemini_key", "Gemini API key"),
        ("scaledown", "ScaleDown API key"),
    ]:
        v = _ask(label, secret=True)
        if v:
            keys[name] = v
    telegram_user_id = _ask("Your numeric Telegram user ID (optional)")
    return {
        "display_name": display_name,
        "metro": metro,
        "state": state,
        "home_area": home_area,
        "timezone": timezone,
        "personality": personality,
        "personality_custom": custom,
        "regions": regions,
        "eventbrite_cities": [regions[0]["city"]],
        "telegram_user_id": telegram_user_id or None,
        "keys": keys,
    }


def run_init_db(out_dir: Path) -> dict:
    """Create the local SQLite DB and seed the generated sources (one step)."""
    import subprocess

    local = out_dir / ".local"
    local.mkdir(parents=True, exist_ok=True)
    cli = out_dir / "skills" / "toydrive" / "toydrive_cli.py"
    if not cli.is_file():
        cli = REPO_ROOT / "skills" / "toydrive" / "toydrive_cli.py"
    env = {
        **os.environ,
        "TOYDRIVE_DB_PATH": str(local / "toydrive.db"),
        "TOYDRIVE_ICS_DIR": str(local / "ics"),
        "TOYDRIVE_SKIP_DOTENV": "1",
    }
    proc = subprocess.run(
        [sys.executable, str(cli), "init-db", "--seed-config", str(out_dir / "config" / "sources.yaml")],
        capture_output=True, text=True, env=env, cwd=str(out_dir),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"init-db failed: {proc.stdout[-300:]} {proc.stderr[-300:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="setup.wizard", description="ToyDrive Dispatch setup wizard")
    parser.add_argument("--answers", help="JSON answers file (non-interactive)")
    parser.add_argument("--out", default=".", help="Output directory (default: current directory)")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be written")
    parser.add_argument("--validate", action="store_true", help="Live-validate provided API keys")
    parser.add_argument("--init-db", action="store_true", help="Also create the local DB and seed sources (one step)")
    parser.add_argument("--no-init-db", action="store_true", help="Never create the local DB")
    args = parser.parse_args(argv)

    answers: dict = json.loads(Path(args.answers).read_text(encoding="utf-8")) if args.answers else interactive()
    out_dir = Path(args.out).resolve()

    if args.validate:
        for name, value in (answers.get("keys") or {}).items():
            if not value:
                continue
            ok, msg = validate_key(name, str(value))
            print(f"validate {name}: {'OK' if ok else 'FAIL'} ({msg})")
            if not ok:
                return 1

    result = write_setup(out_dir, answers, dry_run=args.dry_run)
    if args.dry_run:
        for rel, content in result["files"].items():
            print(f"\n--- {rel} ---\n{content}")
        print(f"\n[dry-run] would also write key files for: {sorted((answers.get('keys') or {}).keys())}")
    else:
        print("Wrote:")
        for rel in result["written"]:
            print(f"  {rel}")
        do_init = args.init_db
        if not do_init and not args.no_init_db and not args.answers:
            do_init = _ask("Create the local database now? (recommended)", "y").lower().startswith("y")
        if do_init:
            payload = run_init_db(out_dir)
            print(f"\nDatabase ready: .local/toydrive.db (seeded {payload.get('seeded_sources', '?')} sources).")
            print("Next: run ./try-local.sh to smoke-test and open the board, or see README for the InstaBox deploy.")
        else:
            print("\nNext: ./setup.sh --init-db (creates the database), then ./try-local.sh, or see README for the InstaBox deploy.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
