"""Mobile Needs Board tests: rendering, filters, PIN, HTMX flows, .ics, health."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from conftest import SOURCES_YAML

import toydrive_cli as cli_mod


@pytest.fixture
def web(env, monkeypatch):
    import app as web_module

    conn = cli_mod.get_connection()
    try:
        cli_mod.init_db(conn, SOURCES_YAML)
        ids = cli_mod.upsert_needs(
            conn,
            [
                {
                    "source_id": "cityteam-sj",
                    "title": "South Bay STEM kits for teens",
                    "category": "toy",
                    "age_group": "teens",
                    "urgency": "high",
                    "description": "STEM kits and board games.",
                    "location_name": "CityTeam San Jose",
                    "address": "1297 North 13th Street, San Jose, CA 95112",
                    "hours_text": "Mon-Fri 09:00-16:00",
                    "deadline_iso": "2026-12-22",
                    "action_url": "https://www.cityteam.org/get-involved/sj-holiday-giving",
                    "quantity_needed": 1,
                },
                {
                    "source_id": "glide-sf",
                    "title": "San Francisco holiday meal boxes",
                    "category": "food",
                    "urgency": "medium",
                    "description": "Holiday meal boxes for Tenderloin families.",
                    "address": "330 Ellis Street, San Francisco, CA 94102",
                    "hours_text": "Mon-Fri 10:00-16:00",
                    "deadline_iso": "2026-12-21",
                    "quantity_needed": 2,
                },
            ],
        )["inserted_ids"]
    finally:
        conn.close()
    client = TestClient(web_module.app)
    return {"client": client, "ids": ids}


def _claim(client, need_id, pin="1225", qty=1):
    return client.post(
        "/claims",
        data={"need_id": str(need_id), "claimer_name": "Board User", "qty": str(qty), "pin": pin},
        headers={"HX-Request": "true"},
    )


def test_get_index_renders_mobile_board_with_region_pills_and_tabs(web):
    resp = web["client"].get("/")
    assert resp.status_code == 200
    html = resp.text
    for pill in ["All Bay Area", "San Francisco", "Peninsula", "South Bay", "East Bay", "North Bay"]:
        assert pill in html
    for tab in ["Needs", "My Claims", "Test Outbox", "Security Log"]:
        assert tab in html
    assert "South Bay STEM kits for teens" in html
    assert "San Francisco holiday meal boxes" in html
    assert 'name="viewport"' in html
    assert "board-pin" in html


def _insert_volunteer_need():
    conn = cli_mod.get_connection()
    try:
        ids = cli_mod.upsert_needs(
            conn,
            [
                {
                    "source_id": "idealist-south-bay",
                    "title": "Weekend pantry volunteer shift — Second Harvest",
                    "category": "volunteer_shift",
                    "urgency": "high",
                    "description": "Help sort food at the pantry.",
                    "location_name": "Second Harvest",
                    "address": "4001 North 1st Street, San Jose, CA",
                    "hours_text": "Sat 09:00-12:00",
                    "deadline_iso": "2026-12-20",
                    "quantity_needed": 1,
                }
            ],
        )["inserted_ids"]
    finally:
        conn.close()
    return ids[0]


def test_volunteer_shifts_hidden_by_default(web):
    _insert_volunteer_need()
    resp = web["client"].get("/")
    assert resp.status_code == 200
    assert "South Bay STEM kits for teens" in resp.text
    assert "Weekend pantry volunteer shift" not in resp.text
    # Toggle to remove the filter is offered.
    assert "show_volunteers=1" in resp.text


def test_volunteer_shifts_shown_when_filter_removed(web):
    _insert_volunteer_need()
    resp = web["client"].get("/", params={"show_volunteers": "1"})
    assert resp.status_code == 200
    assert "Weekend pantry volunteer shift" in resp.text
    assert "South Bay STEM kits for teens" in resp.text


def test_volunteer_shifts_shown_when_category_selected(web):
    _insert_volunteer_need()
    resp = web["client"].get("/", params={"category": "volunteer_shift"})
    assert resp.status_code == 200
    assert "Weekend pantry volunteer shift" in resp.text
    assert "South Bay STEM kits for teens" not in resp.text


def test_region_filter(web):
    client = web["client"]
    resp = client.get("/", params={"region": "South Bay"})
    assert resp.status_code == 200
    assert "South Bay STEM kits for teens" in resp.text
    assert "San Francisco holiday meal boxes" not in resp.text

    resp = client.get("/", params={"region": "San Francisco"})
    assert "San Francisco holiday meal boxes" in resp.text
    assert "South Bay STEM kits for teens" not in resp.text


def test_health_endpoint(web):
    client = web["client"]
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["db"] == "connected"
    assert data["last_run"] is None

    conn = cli_mod.get_connection()
    try:
        cli_mod.log_run(
            conn,
            run_type="cron_fetch",
            sources_checked=14,
            changed_sources=2,
            new_needs=1,
            status="ok",
            summary="test run",
        )
    finally:
        conn.close()
    data = client.get("/health").json()
    assert data["status"] == "ok"
    assert data["last_run"]["run_type"] == "cron_fetch"
    assert data["last_run"]["sources_checked"] == 14


def test_pin_enforcement_blocks_claim_without_or_with_wrong_pin(web):
    client = web["client"]
    need_id = web["ids"][0]

    resp = _claim(client, need_id, pin="")
    assert resp.status_code == 403
    assert "PIN" in resp.text

    resp = _claim(client, need_id, pin="0000")
    assert resp.status_code == 403

    conn = sqlite3.connect(cli_mod.db_path())
    try:
        need = conn.execute("SELECT status, quantity_claimed FROM needs WHERE id = ?", (need_id,)).fetchone()
        assert need == ("open", 0)
        assert conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 0
    finally:
        conn.close()


def test_htmx_claim_then_done_flow(web):
    client = web["client"]
    need_id = web["ids"][0]

    resp = _claim(client, need_id)
    assert resp.status_code == 200
    assert "1 / 1 claimed" in resp.text
    assert "claimed" in resp.text

    conn = sqlite3.connect(cli_mod.db_path())
    conn.row_factory = sqlite3.Row
    try:
        need = conn.execute("SELECT * FROM needs WHERE id = ?", (need_id,)).fetchone()
        assert need["status"] == "claimed"
        assert need["quantity_claimed"] == 1
        claim = conn.execute("SELECT * FROM claims WHERE need_id = ?", (need_id,)).fetchone()
        claim_id = claim["id"]
        assert claim["status"] == "claimed"
    finally:
        conn.close()

    # Claim appears on My Claims tab.
    resp = client.get("/", params={"tab": "claims"})
    assert resp.status_code == 200
    assert f"Claim #{claim_id}" in resp.text
    assert "Mark dropped off" in resp.text

    # Wrong PIN on done is rejected.
    resp = client.post(
        f"/claims/{claim_id}/done",
        data={"pin": "9999"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 403

    # Correct PIN marks dropped off and completes the need.
    resp = client.post(
        f"/claims/{claim_id}/done",
        data={"pin": "1225"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert "completed" in resp.text

    conn = sqlite3.connect(cli_mod.db_path())
    try:
        need_status = conn.execute("SELECT status FROM needs WHERE id = ?", (need_id,)).fetchone()[0]
        claim_status = conn.execute("SELECT status FROM claims WHERE id = ?", (claim_id,)).fetchone()[0]
        assert need_status == "completed"
        assert claim_status == "dropped_off"
    finally:
        conn.close()


def test_htmx_release_flow_reopens_need(web):
    client = web["client"]
    need_id = web["ids"][0]
    resp = _claim(client, need_id)
    assert resp.status_code == 200

    conn = sqlite3.connect(cli_mod.db_path())
    claim_id = conn.execute("SELECT id FROM claims WHERE need_id = ?", (need_id,)).fetchone()[0]
    conn.close()

    resp = client.post(
        f"/claims/{claim_id}/release",
        data={"pin": "1225"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert "0 / 1 claimed" in resp.text

    conn = sqlite3.connect(cli_mod.db_path())
    try:
        need = conn.execute("SELECT status, quantity_claimed FROM needs WHERE id = ?", (need_id,)).fetchone()
        claim_status = conn.execute("SELECT status FROM claims WHERE id = ?", (claim_id,)).fetchone()[0]
        assert need == ("open", 0)
        assert claim_status == "released"
    finally:
        conn.close()


def test_partial_claim_respects_remaining_quantity(web):
    client = web["client"]
    need_id = web["ids"][1]  # quantity_needed = 2
    resp = _claim(client, need_id, qty=1)
    assert resp.status_code == 200
    assert "1 / 2 claimed" in resp.text

    # Over-claiming returns a conflict card with an error.
    resp = _claim(client, need_id, qty=5)
    assert resp.status_code == 409
    assert "remaining" in resp.text.lower()


def test_calendar_ics_download_headers(web):
    client = web["client"]
    need_id = web["ids"][0]
    resp = client.get(f"/needs/{need_id}/calendar.ics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/calendar")
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "south-bay-stem-kits-for-teens.ics" in disposition
    body = resp.text
    assert "BEGIN:VCALENDAR" in body
    assert "BEGIN:VEVENT" in body
    assert "BEGIN:VALARM" in body
    assert "TRIGGER:-PT24H" in body
    assert "1297 North 13th Street" in body.replace("\r\n ", "")

    assert client.get("/needs/9999/calendar.ics").status_code == 404


def test_outbox_and_security_tabs(web):
    client = web["client"]
    conn = cli_mod.get_connection()
    try:
        draft_id = cli_mod.create_draft(
            conn,
            need_id=web["ids"][0],
            intended_org="CityTeam San Jose",
            intended_contact="holiday@cityteam.org",
            subject="Volunteer inquiry",
            body="Hello",
        )
        conn.execute(
            """
            INSERT INTO outbox (draft_id, actual_recipient, intended_org, intended_contact,
                                subject_sent, body_sent, smtp_message_id, sent_at)
            VALUES (?, 'test-inbox@example.com', 'CityTeam San Jose', 'holiday@cityteam.org',
                    '[TEST REDIRECT | Intended Org: CityTeam San Jose] Volunteer inquiry',
                    'body', '<msg-123@test>', '2026-12-18T10:00:00Z')
            """,
            (draft_id,),
        )
        cli_mod.log_security_event(
            conn,
            event_type="openshell_egress_blocked",
            detail="Blocked egress to exfil.example.invalid",
            source_id="cityteam-sj",
        )
        cli_mod.log_security_event(
            conn,
            event_type="sink_enforced",
            detail="Draft sent only to test-inbox@example.com",
        )
    finally:
        conn.close()

    resp = client.get("/", params={"tab": "outbox"})
    assert resp.status_code == 200
    assert "[TEST REDIRECT | Intended Org: CityTeam San Jose] Volunteer inquiry" in resp.text
    assert "test-inbox@example.com" in resp.text
    assert "msg-123@test" in resp.text
    assert "holiday@cityteam.org" in resp.text

    resp = client.get("/", params={"tab": "security"})
    assert resp.status_code == 200
    assert "openshell_egress_blocked" in resp.text
    assert "Blocked egress to exfil.example.invalid" in resp.text
    assert "sink_enforced" in resp.text
