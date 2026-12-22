"""Setup wizard tests: generation, secret hygiene, regions, backups, UI."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from setup.wizard import (
    build_files,
    generate_sources,
    normalize_answers,
    run_init_db,
    validate_email,
    validate_pin,
    validate_public_url,
    validate_radius,
    validate_state,
    validate_timezone,
    write_setup,
)

import fetcher
import toydrive_cli as cli_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


ANSWERS = {
    "display_name": "VJ Ram",
    "metro": "San Francisco Bay Area",
    "state": "CA",
    "home_area": "South San Jose, CA",
    "timezone": "America/Los_Angeles",
    "personality": "santa",
    "regions": [
        {"name": "South Bay", "city": "San Jose", "lat": 37.3382, "lng": -121.8863, "radius_m": 30000},
        {"name": "East Bay", "city": "Oakland", "lat": 37.8044, "lng": -122.2712, "radius_m": 28000},
    ],
    "eventbrite_cities": ["San Jose"],
    "categories": ["toy", "volunteer_shift"],
    "telegram_user_id": "9017865256",
    "test_recipient_email": "test@example.com",
    "keys": {"openrouter": "sk-or-test-secret", "telegram": "123:bot-token-secret"},
}

AUSTIN = {
    **ANSWERS,
    "display_name": "Alex Austin",
    "metro": "Austin, TX",
    "state": "TX",
    "home_area": "East Austin, TX",
    "timezone": "America/Chicago",
    "regions": [{"name": "Central Austin", "city": "Austin", "lat": 30.2672, "lng": -97.7431, "radius_m": 20000}],
    "eventbrite_cities": ["Austin"],
    "keys": {},
}


def test_wizard_generates_complete_setup(tmp_path):
    result = write_setup(tmp_path, ANSWERS)
    for rel in (
        "config/preferences.yaml",
        "config/regions.yaml",
        "config/sources.yaml",
        "SOUL.md",
        "IDENTITY.md",
        ".env",
        "keys/openrouter",
        "keys/telegram",
    ):
        assert (tmp_path / rel).is_file(), rel

    prefs = yaml.safe_load((tmp_path / "config/preferences.yaml").read_text())
    assert prefs["user"]["display_name"] == "VJ Ram"
    assert prefs["user"]["telegram_user_id"] == "9017865256"
    assert prefs["user"]["preferred_categories"] == ["toy", "volunteer_shift"]

    regions = yaml.safe_load((tmp_path / "config/regions.yaml").read_text())
    assert [r["name"] for r in regions["regions"]] == ["South Bay", "East Bay"]

    sources = yaml.safe_load((tmp_path / "config/sources.yaml").read_text())["sources"]
    kinds = [s["kind"] for s in sources]
    assert kinds.count("idealist") == 2
    assert kinds.count("eventbrite") == 1
    assert sources[-1]["url"] == "https://www.eventbrite.com/d/ca--san-jose/charity-and-causes/"

    soul = (tmp_path / "SOUL.md").read_text()
    assert "Local Santa" in soul and "San Francisco Bay Area" in soul

    # Secrets appear only in key files (and never in generated prose/config).
    for rel, content in build_files(ANSWERS).items():
        assert "sk-or-test-secret" not in content, rel
        assert "bot-token-secret" not in content, rel
    mode = stat.S_IMODE((tmp_path / "keys/openrouter").stat().st_mode)
    assert mode == 0o600
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    assert "written" in result and "config/preferences.yaml" in result["written"]


def test_env_is_complete_and_uses_local_paths(tmp_path):
    out = tmp_path.resolve()
    write_setup(out, ANSWERS)
    env_text = (out / ".env").read_text()
    for key in (
        "TOYDRIVE_DB_PATH",
        "TOYDRIVE_ICS_DIR",
        "ENABLE_SCALEDOWN",
        "SCALEDOWN_API_URL",
        "TEST_RECIPIENT_EMAIL",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_FROM_EMAIL",
        "SMTP_FROM_NAME",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_CALENDAR_CREDENTIALS",
        "WEB_HOST",
        "WEB_PORT",
        "BOARD_PIN",
        "PUBLIC_BOARD_URL",
        "TELEGRAM_ALLOWED_USER_ID",
    ):
        assert f"{key}=" in env_text, key
    assert f"TOYDRIVE_DB_PATH={out / '.local' / 'toydrive.db'}" in env_text
    assert f"TOYDRIVE_ICS_DIR={out / '.local' / 'ics'}" in env_text
    assert f"GOOGLE_CALENDAR_CREDENTIALS={out / 'keys' / 'google_calendar.json'}" in env_text
    assert "TEST_RECIPIENT_EMAIL=test@example.com" in env_text
    assert "TELEGRAM_ALLOWED_USER_ID=9017865256" in env_text
    assert "WEB_HOST=127.0.0.1" in env_text
    # Secrets never leak into .env.
    assert "sk-or-test-secret" not in env_text
    assert "bot-token-secret" not in env_text


def test_instabox_target_uses_data_paths(tmp_path):
    write_setup(tmp_path, ANSWERS, target="instabox")
    env_text = (tmp_path / ".env").read_text()
    assert "target: instabox" in env_text
    assert "TOYDRIVE_DB_PATH=/data/toydrive.db" in env_text
    assert "TOYDRIVE_ICS_DIR=/data/ics" in env_text
    assert "WEB_HOST=0.0.0.0" in env_text
    assert "GOOGLE_CALENDAR_CREDENTIALS=/workspace/toydrive-dispatch/keys/google_calendar.json" in env_text


def test_google_calendar_json_copied_to_keys(tmp_path):
    src = tmp_path / "sa.json"
    src.write_text(json.dumps({"client_email": "svc@example.iam.gserviceaccount.com", "private_key": "secret"}))
    answers = {**ANSWERS, "google_calendar_id": "cal@group.calendar.google.com", "google_calendar_json_path": str(src)}
    write_setup(tmp_path / "out", answers)
    dest = tmp_path / "out" / "keys" / "google_calendar.json"
    assert dest.is_file()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert "svc@example.iam.gserviceaccount.com" not in (tmp_path / "out" / ".env").read_text()


def test_unknown_key_names_are_rejected(tmp_path):
    bad = {**ANSWERS, "keys": {"../escape": "oops"}}
    with pytest.raises(ValueError, match="Unknown key file"):
        write_setup(tmp_path, bad)
    assert not (tmp_path / "escape").exists()


def test_rerun_backs_up_changed_files_and_skips_identical(tmp_path):
    first = write_setup(tmp_path, ANSWERS)
    assert first["written"]
    changed = {**ANSWERS, "display_name": "New Name"}
    second = write_setup(tmp_path, changed)
    assert "config/preferences.yaml" in second["backed_up"]
    assert second["backup_dir"]
    backup = Path(second["backup_dir"]) / "config" / "preferences.yaml"
    assert "VJ Ram" in backup.read_text()
    assert "New Name" in (tmp_path / "config/preferences.yaml").read_text()
    third = write_setup(tmp_path, changed)
    assert third["written"] == []
    assert "config/preferences.yaml" in third["unchanged"]


def test_normalize_answers_rejects_bad_values():
    base = dict(AUSTIN)
    cases = [
        ({"timezone": "Mars/Olympus"}, "timezone"),
        ({"state": "ZZ"}, "state"),
        ({"personality": "grumpy"}, "personality"),
        ({"test_recipient_email": "not-an-email"}, "test_recipient_email"),
        ({"board_pin": "12"}, "board_pin"),
        ({"keys": {"nope": "x"}}, "Unknown key"),
        ({"regions": []}, "regions"),
        ({"regions": [{"name": "X", "lat": 999, "lng": 0}]}, "coordinates"),
        ({"regions": [{"name": "X", "radius_m": 10}]}, "radius"),
        ({"extra_sources": [{"name": "Bad", "url": "http://127.0.0.1/x"}]}, "public website"),
    ]
    for override, needle in cases:
        with pytest.raises(ValueError) as excinfo:
            normalize_answers({**base, **override})
        assert needle.lower() in str(excinfo.value).lower(), (override, str(excinfo.value))


def test_normalize_answers_fills_defaults():
    minimal = {
        "metro": "Austin, TX",
        "regions": [{"name": "Central Austin", "city": "Austin", "lat": 30.2672, "lng": -97.7431}],
    }
    a = normalize_answers(minimal)
    assert a["state"] == "TX"
    assert a["timezone"] == "America/Chicago"
    assert a["display_name"] == "Your Name"
    assert a["eventbrite_cities"] == ["Austin"]
    assert a["target"] == "local"
    assert a["board_pin"] == "1225"


def test_validators():
    assert validate_email("a@b.co") is None
    assert validate_email("nope") is not None
    assert validate_timezone("America/Chicago") is None
    assert validate_timezone("Not/AZone") is not None
    assert validate_state("tx") is None
    assert validate_state("XX") is not None
    assert validate_pin("1225") is None and validate_pin("12") is not None
    assert validate_radius("25000") is None and validate_radius("10") is not None
    assert validate_public_url("https://example.org/drive") is None
    for bad in (
        "ftp://example.org/x",
        "http://localhost/x",
        "http://127.0.0.1/x",
        "http://10.0.0.5/x",
        "http://192.168.1.2/x",
        "https://box.local/x",
    ):
        assert validate_public_url(bad) is not None, bad


def test_load_dotenv_maps_keys_and_config_dir(tmp_path, monkeypatch):
    write_setup(tmp_path, ANSWERS)
    monkeypatch.setenv("TOYDRIVE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("TOYDRIVE_SKIP_DOTENV", raising=False)
    for var in (
        "OPENROUTER_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "BOARD_PIN",
        "TOYDRIVE_DB_PATH",
        "TEST_RECIPIENT_EMAIL",
    ):
        monkeypatch.delenv(var, raising=False)
    cli_mod.load_dotenv()
    assert os.environ["OPENROUTER_API_KEY"] == "sk-or-test-secret"
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "123:bot-token-secret"
    assert os.environ["BOARD_PIN"] == "1225"
    assert os.environ["TOYDRIVE_DB_PATH"] == str(tmp_path.resolve() / ".local" / "toydrive.db")
    assert os.environ["TEST_RECIPIENT_EMAIL"] == "test@example.com"


def test_wizard_regions_drive_fetcher(tmp_path):
    write_setup(tmp_path, ANSWERS)
    queries = fetcher.load_region_queries(tmp_path / "config/regions.yaml")
    assert queries["South Bay"] == (37.3382, -121.8863, 30000)
    assert queries["East Bay"] == (37.8044, -122.2712, 28000)
    # Missing file falls back to the Bay Area reference defaults.
    fallback = fetcher.load_region_queries(tmp_path / "config/nope.yaml")
    assert "South Bay" in fallback


def test_generate_sources_for_second_metro():
    sources = generate_sources(AUSTIN)["sources"]
    assert sources[0]["id"] == "idealist-central-austin"
    assert sources[0]["region"] == "Central Austin"
    assert sources[1]["url"] == "https://www.eventbrite.com/d/tx--austin/charity-and-causes/"


def test_region_without_coordinates_skips_idealist_source():
    answers = {
        **AUSTIN,
        "regions": [{"name": "Offline Area", "city": "Nowhere", "lat": 0.0, "lng": 0.0, "radius_m": 25000}],
    }
    sources = generate_sources(answers)["sources"]
    assert all(s["kind"] != "idealist" for s in sources)
    assert any(s["kind"] == "eventbrite" for s in sources)


def test_extra_sources_are_included_and_slugged():
    answers = {
        **AUSTIN,
        "extra_sources": [
            {"name": "Austin Toy Drive!", "url": "https://example.org/austin-drive"},
            {"name": "Austin Toy Drive!", "url": "https://example.org/second"},
        ],
    }
    sources = generate_sources(normalize_answers(answers))["sources"]
    html = [s for s in sources if s["kind"] == "html"]
    assert [s["id"] for s in html] == ["austin-toy-drive", "austin-toy-drive-2"]


def test_run_init_db_seeds_generated_sources_and_demo(tmp_path):
    out = tmp_path.resolve()
    write_setup(out, AUSTIN)
    payload = run_init_db(out)
    assert payload["ok"] is True
    assert payload["seeded_sources"] == 2
    assert payload["demo_inserted"] == 8
    db = out / ".local" / "toydrive.db"
    assert db.is_file()
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM needs").fetchone()[0] == 8
        demo_sources = conn.execute("SELECT COUNT(*) FROM sources WHERE kind = 'demo'").fetchone()[0]
        assert demo_sources == 8
        # All demo needs are clearly labeled and visible on the board's default view.
        descriptions = [r[0] for r in conn.execute("SELECT description FROM needs").fetchall()]
        assert all("[DEMO SEED]" in d for d in descriptions)
    finally:
        conn.close()
    again = run_init_db(out)
    assert again["demo_inserted"] == 0
    assert again["demo_updated"] == 8


def test_board_uses_wizard_regions_and_metro(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import app as web_module

    out = tmp_path.resolve()
    write_setup(out, AUSTIN)
    run_init_db(out)
    monkeypatch.setenv("TOYDRIVE_CONFIG_DIR", str(out))
    monkeypatch.setenv("TOYDRIVE_DB_PATH", str(out / ".local" / "toydrive.db"))
    monkeypatch.setenv("TOYDRIVE_ICS_DIR", str(out / ".local" / "ics"))
    monkeypatch.setenv("TOYDRIVE_SKIP_DOTENV", "1")
    monkeypatch.setenv("BOARD_PIN", "1225")
    client = TestClient(web_module.app)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "All Austin" in html
    assert "Central Austin" in html
    assert "Austin, TX holiday needs" in html
    assert "Sample" in html  # demo-seed region pill appears
    assert "All Bay Area" not in html


def test_wizard_cli_defaults_noninteractive(tmp_path):
    out = tmp_path.resolve()
    env = {**os.environ, "TOYDRIVE_SKIP_DOTENV": "1", "NO_COLOR": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "setup.wizard", "--defaults", "--out", str(out), "--init-db", "--plain"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert (out / "config" / "preferences.yaml").is_file()
    assert (out / ".local" / "toydrive.db").is_file()
    assert "You're all set" in proc.stdout


def test_wizard_cli_dry_run_writes_nothing(tmp_path):
    out = tmp_path.resolve()
    answers_file = tmp_path / "answers.json"
    answers_file.write_text(json.dumps(AUSTIN))
    env = {**os.environ, "TOYDRIVE_SKIP_DOTENV": "1", "NO_COLOR": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "setup.wizard", "--answers", str(answers_file), "--out", str(out), "--dry-run", "--plain"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "config/sources.yaml" in proc.stdout
    assert "[dry-run] nothing was written" in proc.stdout
    assert not (out / "config").exists()
    assert not (out / ".env").exists()


def test_wizard_cli_bad_answers_fails_cleanly(tmp_path):
    answers_file = tmp_path / "answers.json"
    answers_file.write_text(json.dumps({**AUSTIN, "timezone": "Mars/Olympus"}))
    env = {**os.environ, "TOYDRIVE_SKIP_DOTENV": "1", "NO_COLOR": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "setup.wizard", "--answers", str(answers_file), "--out", str(tmp_path / "out"), "--plain"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "timezone" in (proc.stdout + proc.stderr).lower()
    assert "Traceback" not in (proc.stdout + proc.stderr)
