"""RFC 5545 .ics builder and CLI make-ics tests."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import SOURCES_YAML

import ics_builder


SAMPLE_NEED = {
    "id": 7,
    "title": "Unwrapped STEM kits for teens",
    "description": "STEM kits, board games; ages 12-16.",
    "location_name": "CityTeam San Jose",
    "address": "1297 North 13th Street, San Jose, CA 95112",
    "hours_text": "Mon-Fri 09:00-16:00",
    "deadline_iso": "2026-12-22",
    "action_url": "https://www.cityteam.org/get-involved/sj-holiday-giving",
    "source_name": "CityTeam San Jose Holiday Giving",
}


def test_build_ics_contains_required_rfc5545_structure():
    content = ics_builder.build_ics(
        SAMPLE_NEED, event_start="2026-12-20T10:00", duration_min=90
    )
    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert "VERSION:2.0" in content
    assert "BEGIN:VEVENT" in content
    assert "END:VEVENT" in content
    assert "BEGIN:VALARM" in content
    assert "END:VALARM" in content
    assert "TRIGGER:-PT24H" in content
    assert "DTSTART:20261220T100000" in content
    assert "DTEND:20261220T113000" in content
    assert "LOCATION:1297 North 13th Street\\, San Jose\\, CA 95112" in content
    assert "SUMMARY:Unwrapped STEM kits for teens" in content
    # DESCRIPTION includes hours and source URL (line-folded if long).
    unfolded = content.replace("\r\n ", "")
    assert "Hours: Mon-Fri 09:00-16:00" in unfolded
    assert "https://www.cityteam.org/get-involved/sj-holiday-giving" in unfolded
    assert "END:VCALENDAR" in content
    # CRLF line endings per RFC 5545.
    assert "\n" not in content.replace("\r\n", "")
    # Every content line obeys the 75-octet folding limit.
    for line in content.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75


def test_build_ics_defaults_event_start_from_deadline_date():
    content = ics_builder.build_ics(SAMPLE_NEED)
    assert "DTSTART:20261222T090000" in content
    assert "DTEND:20261222T100000" in content


def test_build_ics_uses_deadline_datetime_when_present():
    need = {**SAMPLE_NEED, "deadline_iso": "2026-12-20T14:30"}
    content = ics_builder.build_ics(need)
    assert "DTSTART:20261220T143000" in content
    assert "DTEND:20261220T153000" in content


def test_escape_text_handles_special_characters():
    escaped = ics_builder.escape_text("Line1\nLine2; a,b\\c")
    assert escaped == "Line1\\nLine2\\; a\\,b\\\\c"


def test_make_ics_cli_writes_file_and_returns_path(env, cli):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    need = {
        "source_id": "cityteam-sj",
        "title": "Unwrapped STEM kits for teens",
        "category": "toy",
        "age_group": "teens",
        "urgency": "high",
        "description": "STEM kits and board games for teens.",
        "address": "1297 North 13th Street, San Jose, CA 95112",
        "hours_text": "Mon-Fri 09:00-16:00",
        "deadline_iso": "2026-12-22",
        "action_url": "https://www.cityteam.org/get-involved/sj-holiday-giving",
        "quantity_needed": 1,
    }
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([need]))
    need_id = up["inserted_ids"][0]

    _, payload = cli(
        "make-ics",
        "--need-id",
        str(need_id),
        "--event-start",
        "2026-12-20T10:00",
        "--duration-min",
        "45",
    )
    assert payload["ok"] is True
    ics_path = Path(payload["ics_path"])
    assert ics_path == env["ics"] / "unwrapped-stem-kits-for-teens.ics"
    assert ics_path.is_file()

    content = ics_path.read_bytes().decode("utf-8")
    assert "BEGIN:VCALENDAR" in content
    assert "BEGIN:VEVENT" in content
    assert "BEGIN:VALARM" in content
    assert "TRIGGER:-PT24H" in content
    unfolded = content.replace("\r\n ", "")
    assert "LOCATION:1297 North 13th Street" in unfolded
    assert "https://www.cityteam.org/get-involved/sj-holiday-giving" in unfolded
    assert "DTSTART:20261220T100000" in content
    assert "DTEND:20261220T104500" in content


def test_make_ics_unknown_need_fails_json(env, cli):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    proc, payload = cli("make-ics", "--need-id", "999", expect_ok=False)
    assert proc.returncode != 0
    assert payload["ok"] is False


def test_build_ics_status_tentative_and_confirmed():
    tentative = ics_builder.build_ics(SAMPLE_NEED, status="TENTATIVE")
    assert "STATUS:TENTATIVE" in tentative
    confirmed = ics_builder.build_ics(SAMPLE_NEED, status="CONFIRMED")
    assert "STATUS:CONFIRMED" in confirmed
    no_status = ics_builder.build_ics(SAMPLE_NEED)
    assert "STATUS:" not in no_status
