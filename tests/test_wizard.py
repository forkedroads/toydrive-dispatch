"""Setup wizard tests: generation, secret hygiene, region integration."""

from __future__ import annotations

import stat

import yaml

from setup.wizard import build_files, generate_sources, run_init_db, write_setup

import fetcher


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


def test_wizard_regions_drive_fetcher(tmp_path):
    write_setup(tmp_path, ANSWERS)
    queries = fetcher.load_region_queries(tmp_path / "config/regions.yaml")
    assert queries["South Bay"] == (37.3382, -121.8863, 30000)
    assert queries["East Bay"] == (37.8044, -122.2712, 28000)
    # Missing file falls back to the Bay Area reference defaults.
    fallback = fetcher.load_region_queries(tmp_path / "config/nope.yaml")
    assert "South Bay" in fallback


def test_generate_sources_for_second_metro():
    austin = {
        **ANSWERS,
        "metro": "Austin",
        "state": "TX",
        "regions": [{"name": "Central Austin", "city": "Austin", "lat": 30.2672, "lng": -97.7431, "radius_m": 20000}],
        "eventbrite_cities": ["Austin"],
    }
    sources = generate_sources(austin)["sources"]
    assert sources[0]["id"] == "idealist-central-austin"
    assert sources[0]["region"] == "Central Austin"
    assert sources[1]["url"] == "https://www.eventbrite.com/d/tx--austin/charity-and-causes/"


def test_run_init_db_seeds_generated_sources(tmp_path):
    write_setup(tmp_path, ANSWERS)
    payload = run_init_db(tmp_path)
    assert payload["ok"] is True
    assert payload["seeded_sources"] == 3
    assert (tmp_path / ".local" / "toydrive.db").is_file()
