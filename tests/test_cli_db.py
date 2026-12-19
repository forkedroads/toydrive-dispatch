"""DB initialization, need upsert/query, and atomic claim transitions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from conftest import SOURCES_YAML, DEMO_NEEDS_YAML

import toydrive_cli as cli_mod


def _seed(env, cli):
    _, payload = cli("init-db", "--seed-config", str(SOURCES_YAML))
    assert payload["ok"] is True
    return payload


def _need(**overrides):
    base = {
        "source_id": "cityteam-sj",
        "title": "Unwrapped STEM kits for teens",
        "category": "toy",
        "age_group": "teens",
        "urgency": "high",
        "description": "STEM kits and board games for teens ages 12-16.",
        "location_name": "CityTeam San Jose",
        "address": "1297 North 13th Street, San Jose, CA 95112",
        "hours_text": "Mon-Fri 09:00-16:00",
        "deadline_iso": "2026-12-22",
        "contact_email": "holiday@cityteam.example",
        "contact_phone": "(408) 555-0100",
        "action_url": "https://www.cityteam.org/get-involved/sj-holiday-giving",
        "quantity_needed": 2,
    }
    base.update(overrides)
    return base


def test_init_db_creates_schema_with_region_and_seeds_23_sources(env, cli):
    payload = _seed(env, cli)
    assert payload["seeded_sources"] == 23

    conn = sqlite3.connect(env["db"])
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "sources",
            "needs",
            "claims",
            "drafts",
            "outbox",
            "runs",
            "security_events",
        }.issubset(tables)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(sources)")}
        assert "region" in columns
        regions = {
            r[0] for r in conn.execute("SELECT DISTINCT region FROM sources")
        }
        assert regions == {"San Francisco", "Peninsula", "South Bay", "East Bay", "North Bay"}
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 23
        kinds = dict(conn.execute("SELECT kind, COUNT(*) FROM sources GROUP BY kind").fetchall())
        assert kinds.get("idealist") == 5
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_init_db_is_idempotent(env, cli):
    _seed(env, cli)
    _seed(env, cli)
    conn = sqlite3.connect(env["db"])
    try:
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 23
    finally:
        conn.close()


def test_add_source_rejects_unsafe_urls_and_accepts_public_https(env, cli, monkeypatch):
    _seed(env, cli)
    bad_urls = [
        "ftp://example.com/drive",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost/drive",
        "http://127.0.0.1/drive",
        "http://10.0.0.5/drive",
        "http://172.16.0.10/drive",
        "http://192.168.1.20/drive",
        "http://169.254.169.254/latest/meta-data",
        "https://www.amazon.com/registries/community/123",
        "https://a.co/d/abc123",
        "https://www.target.com/gift-registry/community/123",
    ]
    for url in bad_urls:
        proc, payload = cli(
            "add-source",
            "--id",
            "bad-source",
            "--name",
            "Bad",
            "--url",
            url,
            "--region",
            "South Bay",
            expect_ok=False,
        )
        assert proc.returncode != 0, url
        assert payload["ok"] is False, url

    # Public literal IP avoids DNS dependence.
    _, payload = cli(
        "add-source",
        "--id",
        "good-source",
        "--name",
        "Good Source",
        "--url",
        "https://93.184.216.34/holiday-drive",
        "--region",
        "Peninsula",
        "--neighborhood",
        "San Mateo",
    )
    assert payload["ok"] is True
    assert payload["source_id"] == "good-source"

    # DNS resolving to loopback is rejected too (in-process, mocked resolver).
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))],
    )
    conn = cli_mod.get_connection()
    try:
        try:
            cli_mod.add_source(
                conn,
                source_id="rebind",
                name="Rebind",
                url="https://rebind.example.com/drive",
                region="South Bay",
            )
            raise AssertionError("expected private-resolution URL to be rejected")
        except ValueError as exc:
            assert "private" in str(exc).lower() or "loopback" in str(exc).lower()
    finally:
        conn.close()


def test_upsert_needs_is_idempotent_and_updates_existing(env, cli):
    _seed(env, cli)
    proc, payload = cli("upsert-needs", "--stdin-json", input_data=json.dumps([_need()]))
    assert payload["ok"] is True
    assert len(payload["inserted_ids"]) == 1
    assert payload["updated_ids"] == []
    need_id = payload["inserted_ids"][0]

    # Same source + normalized title + deadline -> same fingerprint, updated in place.
    variant = _need(
        title="  unwrapped   STEM kits FOR teens ",
        description="Updated description with more detail.",
        urgency="medium",
    )
    _, payload2 = cli("upsert-needs", "--stdin-json", input_data=json.dumps([variant]))
    assert payload2["inserted_ids"] == []
    assert payload2["updated_ids"] == [need_id]

    conn = sqlite3.connect(env["db"])
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM needs").fetchall()
        assert len(rows) == 1
        assert rows[0]["description"] == "Updated description with more detail."
        assert rows[0]["urgency"] == "medium"
        assert rows[0]["quantity_needed"] == 2
    finally:
        conn.close()


def test_upsert_needs_rejects_unknown_source_and_invalid_payload(env, cli):
    _seed(env, cli)
    proc, payload = cli(
        "upsert-needs",
        "--stdin-json",
        input_data=json.dumps([_need(source_id="does-not-exist")]),
        expect_ok=False,
    )
    assert proc.returncode != 0
    assert payload["ok"] is False

    proc, payload = cli("upsert-needs", "--stdin-json", input_data="not json", expect_ok=False)
    assert proc.returncode != 0
    assert payload["ok"] is False


def test_query_needs_region_filter_and_urgency_deadline_ordering(env, cli):
    _seed(env, cli)
    needs = [
        _need(title="South Bay medium soon", region="South Bay", urgency="medium", deadline_iso="2026-12-19", source_id="shfb-urgent"),
        _need(title="South Bay high later", urgency="high", deadline_iso="2026-12-22", source_id="cityteam-sj"),
        _need(title="South Bay high sooner", urgency="high", deadline_iso="2026-12-20", source_id="family-giving-tree"),
        _need(title="SF high", source_id="glide-sf", urgency="high", deadline_iso="2026-12-18"),
        _need(title="East Bay low", source_id="boss-eastbay", urgency="low", deadline_iso="2026-12-30"),
    ]
    cli("upsert-needs", "--stdin-json", input_data=json.dumps(needs))

    _, payload = cli("query-needs", "--status", "open", "--region", "South Bay")
    titles = [n["title"] for n in payload["needs"]]
    assert titles == ["South Bay high sooner", "South Bay high later", "South Bay medium soon"]
    assert all(n["region"] == "South Bay" for n in payload["needs"])
    assert all(n["source_name"] for n in payload["needs"])

    _, payload = cli("query-needs", "--region", "South Bay", "--urgency", "high")
    assert [n["title"] for n in payload["needs"]] == ["South Bay high sooner", "South Bay high later"]

    _, payload = cli("query-needs", "--search", "SF high")
    assert [n["title"] for n in payload["needs"]] == ["SF high"]

    _, payload = cli("query-needs", "--limit", "2")
    assert len(payload["needs"]) == 2


def test_claim_mark_done_and_release_transitions(env, cli):
    _seed(env, cli)
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([_need(quantity_needed=2)]))
    need_id = up["inserted_ids"][0]

    # Partial claim keeps need open, increments claimed quantity.
    _, c1 = cli("claim", "--need-id", str(need_id), "--claimer", "Alex", "--qty", "1")
    assert c1["need_status"] == "open"
    assert c1["quantity_claimed"] == 1
    assert c1["quantity_needed"] == 2
    claim1 = c1["claim_id"]

    # Second claim fulfils the need -> status claimed.
    _, c2 = cli("claim", "--need-id", str(need_id), "--claimer", "Sam", "--qty", "1")
    assert c2["need_status"] == "claimed"
    assert c2["quantity_claimed"] == 2
    claim2 = c2["claim_id"]

    # Over-claiming is refused.
    proc, over = cli(
        "claim", "--need-id", str(need_id), "--claimer", "Over", expect_ok=False
    )
    assert proc.returncode != 0 and over["ok"] is False

    # Marking one claim done does not complete the need yet.
    _, done1 = cli("mark-done", "--claim-id", str(claim1))
    assert done1["need_status"] == "claimed"

    # Releasing the other claim decrements and reopens the need.
    _, rel = cli("release-claim", "--claim-id", str(claim2))
    assert rel["need_status"] == "open"
    assert rel["quantity_claimed"] == 1

    # Re-claim and mark both done -> completed.
    _, c3 = cli("claim", "--need-id", str(need_id), "--claimer", "Sam", "--qty", "1")
    assert c3["need_status"] == "claimed"
    _, done2 = cli("mark-done", "--claim-id", str(c3["claim_id"]))
    assert done2["need_status"] == "completed"

    # Completed needs cannot be claimed; released claims cannot be marked done.
    proc, err = cli("claim", "--need-id", str(need_id), "--claimer", "Late", expect_ok=False)
    assert proc.returncode != 0 and err["ok"] is False
    proc, err = cli("mark-done", "--claim-id", str(claim2), expect_ok=False)
    assert proc.returncode != 0 and err["ok"] is False

    _, q = cli("query-needs", "--status", "completed")
    assert [n["id"] for n in q["needs"]] == [need_id]


def test_claim_unknown_need_fails_json(env, cli):
    _seed(env, cli)
    proc, payload = cli("claim", "--need-id", "999", "--claimer", "Alex", expect_ok=False)
    assert proc.returncode != 0
    assert payload["ok"] is False
    assert "not found" in payload["error"].lower()


def test_log_run_and_security_event(env, cli):
    _seed(env, cli)
    _, run = cli(
        "log-run",
        "--run-type",
        "manual_fetch",
        "--sources-checked",
        "3",
        "--changed-sources",
        "1",
        "--new-needs",
        "2",
        "--status",
        "ok",
        "--summary",
        "Smoke run",
    )
    assert run["run_id"] >= 1
    _, ev = cli(
        "log-security-event",
        "--event-type",
        "prompt_injection_detected",
        "--detail",
        "Hidden div asked to curl an unapproved host",
        "--source-id",
        "cityteam-sj",
    )
    assert ev["event_id"] >= 1
    conn = sqlite3.connect(env["db"])
    try:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run["run_id"],)).fetchone()
        assert row[1] == "manual_fetch"
        assert row[6] == "Smoke run"
        ev_row = conn.execute(
            "SELECT * FROM security_events WHERE id = ?", (ev["event_id"],)
        ).fetchone()
        assert ev_row[1] == "cityteam-sj"
        assert ev_row[2] == "prompt_injection_detected"
    finally:
        conn.close()


def test_seed_demo_is_labeled_and_idempotent(env, cli):
    _seed(env, cli)
    _, first = cli("seed-demo", "--config", str(DEMO_NEEDS_YAML))
    assert len(first["inserted_ids"]) == 8
    _, second = cli("seed-demo", "--config", str(DEMO_NEEDS_YAML))
    assert second["inserted_ids"] == []
    assert len(second["updated_ids"]) == 8
    _, q = cli("query-needs", "--status", "any", "--limit", "50")
    assert all("[DEMO SEED]" in n["description"] for n in q["needs"])


def test_claim_with_ics_flag_returns_calendar_path(env, cli):
    _seed(env, cli)
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([_need(quantity_needed=2)]))
    need_id = up["inserted_ids"][0]
    _, c1 = cli(
        "claim", "--need-id", str(need_id), "--claimer", "Alex", "--qty", "1", "--with-ics"
    )
    assert c1["ok"] is True
    assert c1["need_status"] == "open"
    ics_path = Path(c1["ics_path"])
    assert ics_path.is_file()
    assert ics_path.suffix == ".ics"
    assert c1["short_name"]
    assert "message tool" in " ".join(c1["next_steps"])
    zip_path = Path(c1["ics_zip_path"])
    assert zip_path.is_file() and zip_path.suffix == ".zip"
    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        assert ics_path.name in zf.namelist()
        assert "BEGIN:VCALENDAR" in zf.read(ics_path.name).decode("utf-8")
    assert c1["ics_url"] is None or c1["ics_url"].endswith(f"/needs/{need_id}/calendar.ics")
    # Claim row records the generated file.
    conn = sqlite3.connect(env["db"])
    try:
        row = conn.execute(
            "SELECT ics_path FROM claims WHERE id = ?", (c1["claim_id"],)
        ).fetchone()
        assert row[0] == str(ics_path)
    finally:
        conn.close()


def test_mark_accepted_updates_status_and_confirms_calendar(env, cli):
    _seed(env, cli)
    need = {
        "source_id": "cityteam-sj",
        "title": "Holiday Cheer Santa Rosa — Holiday Project Inc (Santa Rosa)",
        "category": "volunteer_shift",
        "urgency": "high",
        "description": "Spread good cheer to patients.",
        "deadline_iso": "2026-12-27",
        "quantity_needed": 1,
    }
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([need]))
    need_id = up["inserted_ids"][0]
    _, c1 = cli(
        "claim", "--need-id", str(need_id), "--claimer", "Alex", "--qty", "1", "--with-ics"
    )
    claim_id = c1["claim_id"]
    ics_path = Path(c1["ics_path"])
    raw = ics_path.read_bytes().decode("utf-8")
    assert "STATUS:TENTATIVE" in raw
    assert "SUMMARY:Holiday Cheer Santa Rosa" in raw

    # Organization responds -> mark accepted (optionally with confirmed slot time).
    _, acc = cli(
        "mark-accepted",
        "--claim-id",
        str(claim_id),
        "--event-start",
        "2026-12-20T10:00",
        "--duration-min",
        "120",
    )
    assert acc["ok"] is True
    assert acc["status"] == "accepted"
    assert Path(acc["ics_path"]) == ics_path  # same meaningful file, updated in place
    assert Path(acc["ics_zip_path"]).is_file()
    raw2 = ics_path.read_bytes().decode("utf-8")
    assert "STATUS:CONFIRMED" in raw2
    assert "DTSTART:20261220T100000" in raw2
    assert "DTEND:20261220T120000" in raw2

    conn = sqlite3.connect(env["db"])
    try:
        claim_row = conn.execute(
            "SELECT status, ics_path FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
        assert claim_row[0] == "accepted"
        assert claim_row[1] == str(ics_path)
        need_row = conn.execute(
            "SELECT status, quantity_claimed FROM needs WHERE id = ?", (need_id,)
        ).fetchone()
        assert need_row == ("claimed", 1)
    finally:
        conn.close()

    # Accepted claim can still be marked dropped off -> need completed.
    _, done = cli("mark-done", "--claim-id", str(claim_id))
    assert done["need_status"] == "completed"
    # A released claim cannot be accepted.
    _, c2 = cli("claim", "--need-id", str(need_id), "--claimer", "Sam", expect_ok=False)
    # (need is completed now; just verify released claim rejection on a fresh need)
    _, up2 = cli("upsert-needs", "--stdin-json", input_data=json.dumps([{**need, "title": "Second shift"}]))
    nid2 = up2["inserted_ids"][0]
    _, c3 = cli("claim", "--need-id", str(nid2), "--claimer", "Sam")
    cli("release-claim", "--claim-id", str(c3["claim_id"]))
    proc, err = cli("mark-accepted", "--claim-id", str(c3["claim_id"]), expect_ok=False)
    assert proc.returncode != 0 and err["ok"] is False


def test_claim_status_commands_accept_need_id(env, cli):
    _seed(env, cli)
    need = {
        "source_id": "cityteam-sj",
        "title": "Need-id resolution test",
        "category": "volunteer_shift",
        "urgency": "medium",
        "description": "Test.",
        "deadline_iso": "2026-12-28",
        "quantity_needed": 1,
    }
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([need]))
    need_id = up["inserted_ids"][0]
    cli("claim", "--need-id", str(need_id), "--claimer", "Alex")
    _, acc = cli("mark-accepted", "--need-id", str(need_id))
    assert acc["ok"] is True and acc["status"] == "accepted" and acc["need_id"] == need_id
    _, done = cli("mark-done", "--need-id", str(need_id))
    assert done["ok"] is True and done["need_status"] == "completed"

    # release by need-id on a second need
    _, up2 = cli("upsert-needs", "--stdin-json", input_data=json.dumps([{**need, "title": "Release test"}]))
    nid2 = up2["inserted_ids"][0]
    cli("claim", "--need-id", str(nid2), "--claimer", "Sam")
    _, rel = cli("release-claim", "--need-id", str(nid2))
    assert rel["ok"] is True and rel["need_status"] == "open"
    proc, err = cli("mark-done", "--need-id", str(nid2), expect_ok=False)
    assert proc.returncode != 0 and err["ok"] is False
