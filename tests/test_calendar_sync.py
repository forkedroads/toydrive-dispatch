"""Google Calendar sync tests: event building, upsert/delete, claim lifecycle."""

from __future__ import annotations

import pytest

from conftest import SOURCES_YAML

import calendar_sync
import fetcher
import toydrive_cli as cli_mod


NEED = {
    "id": 7,
    "title": "Weekend pantry volunteer shift",
    "short_name": "Pantry Shift",
    "description": "Help sort food.",
    "address": "San Jose, CA",
    "location_name": "Second Harvest",
    "hours_text": "Sat 09:00-12:00",
    "deadline_iso": "2026-12-20",
    "action_url": "https://example.org/shift",
    "source_name": "Second Harvest",
}


def test_event_id_and_body():
    assert calendar_sync.event_id_for_claim(42) == "tdclaim42"
    body = calendar_sync.build_event_body(NEED, claim_id=42, status="tentative")
    assert body["id"] == "tdclaim42"
    assert body["summary"] == "Pantry Shift"
    assert body["status"] == "tentative"
    assert body["location"] == "San Jose, CA"
    assert body["start"]["timeZone"] == "America/Los_Angeles"
    assert body["start"]["dateTime"].startswith("2026-12-20T09:00")
    assert body["end"]["dateTime"].startswith("2026-12-20T10:00")
    assert body["reminders"]["overrides"] == [{"method": "popup", "minutes": 1440}]
    assert "claim #42" in body["description"]


class _Resp:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_credentials_json_env_configures(monkeypatch):
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "cal123@group.calendar.google.com")
    monkeypatch.setenv("GOOGLE_CALENDAR_CREDENTIALS_JSON", '{"client_email": "sa@example"}')
    monkeypatch.delenv("GOOGLE_CALENDAR_CREDENTIALS", raising=False)
    assert calendar_sync.is_configured() is True
    assert calendar_sync._load_creds()["client_email"] == "sa@example"


def test_upsert_not_configured(monkeypatch):
    monkeypatch.delenv("GOOGLE_CALENDAR_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CALENDAR_CREDENTIALS", raising=False)
    out = calendar_sync.upsert_event(NEED, claim_id=1)
    assert out["ok"] is False
    assert out["reason"] == "google_calendar_not_configured"


def test_upsert_create_then_conflict_patch(monkeypatch, tmp_path):
    creds = tmp_path / "sa.json"
    creds.write_text("{}")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "cal123@group.calendar.google.com")
    monkeypatch.setenv("GOOGLE_CALENDAR_CREDENTIALS", str(creds))
    calls = []

    class FakeHTTP:
        def request(self, method, url, headers=None, json=None, timeout=None):
            calls.append((method, url, (json or {}).get("status")))
            if method == "POST":
                return _Resp(409)
            return _Resp(200, {"id": "tdclaim5", "htmlLink": "https://cal/5", "status": "confirmed"})

    out = calendar_sync.upsert_event(
        NEED, claim_id=5, status="confirmed", _http=FakeHTTP(), _token="tok"
    )
    assert out["ok"] is True
    assert out["html_link"] == "https://cal/5"
    assert [c[0] for c in calls] == ["POST", "PATCH"]
    assert "calendars/cal123@group.calendar.google.com/events" in calls[0][1]


def test_delete_tolerates_missing_event(monkeypatch, tmp_path):
    creds = tmp_path / "sa.json"
    creds.write_text("{}")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "cal123@group.calendar.google.com")
    monkeypatch.setenv("GOOGLE_CALENDAR_CREDENTIALS", str(creds))

    class FakeHTTP:
        def request(self, method, url, headers=None, json=None, timeout=None):
            return _Resp(404)

    out = calendar_sync.delete_event(9, _http=FakeHTTP(), _token="tok")
    assert out["ok"] is True
    assert out["deleted"] is False


@pytest.fixture
def claim_env(env, monkeypatch):
    conn = cli_mod.get_connection()
    try:
        cli_mod.init_db(conn, SOURCES_YAML)
        need_id = cli_mod.upsert_needs(
            conn,
            [
                {
                    "source_id": "cityteam-sj",
                    "title": "Pantry volunteer shift",
                    "category": "volunteer_shift",
                    "urgency": "high",
                    "description": "Help sort food.",
                    "deadline_iso": "2026-12-20",
                    "quantity_needed": 1,
                }
            ],
        )["inserted_ids"][0]
    finally:
        conn.close()
    return need_id


def test_query_needs_compact_shape(claim_env, capsys):
    rc = cli_mod.main(["query-needs", "--status", "open", "--compact", "--limit", "5"])
    assert rc == 0
    import json

    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["count"] == 1
    need = payload["needs"][0]
    assert "description" not in need  # compact drops the heavy fields
    assert need["title"] == "Pantry volunteer shift"
    assert need["region"] == "South Bay"


def test_claim_accept_release_calendar_lifecycle(claim_env, monkeypatch):
    need_id = claim_env
    events = {}

    def fake_upsert(need, *, claim_id, event_start=None, duration_min=60, status="tentative"):
        events[claim_id] = status
        return {"ok": True, "event_id": f"tdclaim{claim_id}", "html_link": f"https://cal/{claim_id}", "status": status}

    def fake_delete(claim_id):
        events.pop(claim_id, None)
        return {"ok": True, "event_id": f"tdclaim{claim_id}", "deleted": True}

    monkeypatch.setattr(calendar_sync, "upsert_event", fake_upsert)
    monkeypatch.setattr(calendar_sync, "delete_event", fake_delete)

    conn = cli_mod.get_connection()
    try:
        claim = cli_mod.claim_need(conn, need_id=need_id, claimer="VJ Ram", qty=1)
        claim_id = claim["claim_id"]
        need = cli_mod.get_need_with_source(conn, need_id)
        out = cli_mod.sync_claim_calendar(conn, claim_id=claim_id, need=need, status="tentative")
        assert out["ok"] is True
        row = conn.execute(
            "SELECT google_event_id, google_event_link FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
        assert tuple(row) == (f"tdclaim{claim_id}", f"https://cal/{claim_id}")

        accepted = cli_mod.mark_accepted(conn, claim_id=claim_id)
        assert accepted["google_calendar"]["status"] == "confirmed"
        assert events[claim_id] == "confirmed"

        # Re-claim path for release check uses a fresh claim on another need is
        # unnecessary: release the accepted claim and expect a delete call.
        released = cli_mod.release_claim(conn, claim_id=claim_id)
        assert released["google_calendar"]["deleted"] is True
        assert claim_id not in events
    finally:
        conn.close()


def test_search_area_creates_dynamic_source_and_needs(claim_env, monkeypatch):
    monkeypatch.setattr(
        fetcher,
        "geocode_place",
        lambda place: {"lat": 34.0522, "lng": -118.2437, "city": "Los Angeles", "state_code": "CA", "display_name": "Los Angeles, CA"},
    )
    monkeypatch.setattr(
        fetcher,
        "fetch_idealist_at",
        lambda lat, lng, radius, source_id, state_code=None: {
            "needs": [
                {
                    "source_id": source_id,
                    "title": "LA food pantry shift",
                    "category": "volunteer_shift",
                    "urgency": "high",
                    "description": "Help in LA.",
                    "location_name": "LA Pantry",
                    "address": "Los Angeles, CA",
                    "deadline_iso": None,
                    "quantity_needed": 1,
                }
            ],
            "text": "",
            "links": [],
        },
    )
    conn = cli_mod.get_connection()
    try:
        out = cli_mod.search_area(conn, place="LA", radius_km=50)
        assert out["region"] == "Los Angeles"
        assert out["source_id"] == "idealist-los-angeles"
        assert out["inserted"] == 1
        assert out["new_needs"][0]["title"] == "LA food pantry shift"
        found = cli_mod.query_needs(conn, status="open", region="Los Angeles")
        assert len(found) == 1
        by_city = cli_mod.query_needs(conn, status="open", search="Los Angeles")
        assert len(by_city) == 1  # address/neighborhood now searched too
    finally:
        conn.close()
