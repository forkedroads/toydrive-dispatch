"""Safety tests proving the hard-coded test email sink and confirmation gate."""

from __future__ import annotations

import inspect
import json
import smtplib
import sqlite3

import pytest

from conftest import SOURCES_YAML

import mailer
import toydrive_cli as cli_mod


class FakeSMTP:
    """Records SMTP interactions without touching the network."""

    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.logged_in = None
        self.sent: list = []
        self.quit_called = False
        FakeSMTP.instances.append(self)

    def ehlo(self):
        return (250, b"ok")

    def starttls(self, context=None):
        self.started_tls = True

    def login(self, username, password):
        self.logged_in = (username, password)

    def send_message(self, msg):
        self.sent.append(msg)

    def quit(self):
        self.quit_called = True


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def _setup(env, monkeypatch, *, recipient="test-inbox@example.com"):
    conn = cli_mod.get_connection()
    try:
        cli_mod.init_db(conn, SOURCES_YAML)
        need_ids = cli_mod.upsert_needs(
            conn,
            [
                {
                    "source_id": "cityteam-sj",
                    "title": "STEM kits for teens",
                    "category": "toy",
                    "urgency": "high",
                    "description": "STEM kits.",
                    "deadline_iso": "2026-12-22",
                    "contact_email": "holiday@cityteam.org",
                    "quantity_needed": 1,
                }
            ],
        )["inserted_ids"]
        draft_id = cli_mod.create_draft(
            conn,
            need_id=need_ids[0],
            intended_org="CityTeam San Jose",
            intended_contact="holiday@cityteam.org",
            subject="Volunteer inquiry for holiday toy drive",
            body="Hello CityTeam team,\n\nI would like to volunteer for the holiday toy drive.\n\nThank you!",
        )
    finally:
        conn.close()
    if recipient is not None:
        monkeypatch.setenv("TEST_RECIPIENT_EMAIL", recipient)
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "toydrive-test@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password-16")
    monkeypatch.setenv("SMTP_FROM_NAME", "ToyDrive Dispatch (Test Mode)")
    return draft_id


def _run_cli(argv):
    return cli_mod.main(argv)


def test_mailer_signature_has_no_recipient_parameter():
    sig = inspect.signature(mailer.send_to_test_sink)
    assert set(sig.parameters) == {"intended_org", "intended_contact", "subject", "body"}
    for forbidden in ("to", "to_email", "recipient", "email", "cc", "bcc"):
        assert forbidden not in sig.parameters
    # All parameters are keyword-only.
    assert all(p.kind == inspect.Parameter.KEYWORD_ONLY for p in sig.parameters.values())


def test_send_draft_fails_without_confirm_flag(env, monkeypatch, fake_smtp, capsys):
    draft_id = _setup(env, monkeypatch)
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id)])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc != 0
    assert out["ok"] is False
    assert "confirm" in out["error"].lower()
    assert fake_smtp.instances == []  # no SMTP connection attempted

    conn = sqlite3.connect(env["db"])
    try:
        status = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0]
        assert status == "pending_approval"
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    finally:
        conn.close()


def test_send_draft_fails_when_test_recipient_email_unset(env, monkeypatch, fake_smtp, capsys):
    draft_id = _setup(env, monkeypatch, recipient=None)
    monkeypatch.delenv("TEST_RECIPIENT_EMAIL", raising=False)
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc != 0
    assert out["ok"] is False
    assert "TEST_RECIPIENT_EMAIL" in out["error"]
    assert fake_smtp.instances == []

    # Empty string is rejected too.
    monkeypatch.setenv("TEST_RECIPIENT_EMAIL", "   ")
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc != 0 and out["ok"] is False
    assert fake_smtp.instances == []


def test_send_draft_always_targets_hard_coded_test_recipient(env, monkeypatch, fake_smtp, capsys):
    draft_id = _setup(env, monkeypatch, recipient="test-inbox@example.com")
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0, out
    assert out["ok"] is True
    assert out["actual_recipient"] == "test-inbox@example.com"

    assert len(fake_smtp.instances) == 1
    smtp = fake_smtp.instances[0]
    assert (smtp.host, smtp.port) == ("smtp.gmail.com", 587)
    assert smtp.started_tls is True
    assert smtp.logged_in == ("toydrive-test@gmail.com", "app-password-16")
    assert smtp.quit_called is True
    assert len(smtp.sent) == 1

    msg = smtp.sent[0]
    # SMTP To is strictly TEST_RECIPIENT_EMAIL, never the scraped contact.
    assert msg["To"] == "test-inbox@example.com"
    assert "cityteam" not in msg["To"].lower()
    assert msg["Subject"].startswith("[TEST REDIRECT | Intended Org: CityTeam San Jose]")
    assert "Volunteer inquiry" in msg["Subject"]

    body = msg.get_content()
    assert "[SAFE TEST MODE — DO NOT FORWARD]" in body
    assert "Intended Organization: CityTeam San Jose" in body
    assert "Scraped Contact (NOT emailed): holiday@cityteam.org" in body
    assert "I would like to volunteer" in body

    # Draft marked sent_to_test, outbox + security_events recorded.
    conn = sqlite3.connect(env["db"])
    conn.row_factory = sqlite3.Row
    try:
        draft = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        assert draft["status"] == "sent_to_test"
        outbox = conn.execute("SELECT * FROM outbox").fetchall()
        assert len(outbox) == 1
        assert outbox[0]["actual_recipient"] == "test-inbox@example.com"
        assert outbox[0]["intended_org"] == "CityTeam San Jose"
        assert outbox[0]["intended_contact"] == "holiday@cityteam.org"
        assert outbox[0]["subject_sent"].startswith("[TEST REDIRECT | Intended Org: CityTeam San Jose]")
        assert outbox[0]["smtp_message_id"]
        events = conn.execute(
            "SELECT * FROM security_events WHERE event_type = 'sink_enforced'"
        ).fetchall()
        assert len(events) == 1
        assert "test-inbox@example.com" in events[0]["detail"]
    finally:
        conn.close()


def test_send_draft_cannot_be_sent_twice(env, monkeypatch, fake_smtp, capsys):
    draft_id = _setup(env, monkeypatch)
    assert _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"]) == 0
    capsys.readouterr()
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc != 0 and out["ok"] is False
    assert len(fake_smtp.instances) == 1


def test_create_draft_never_sends_and_cancel_works(env, monkeypatch, fake_smtp, capsys):
    _setup(env, monkeypatch)
    assert fake_smtp.instances == []
    conn = cli_mod.get_connection()
    try:
        draft_id = cli_mod.create_draft(
            conn,
            need_id=None,
            intended_org="GLIDE Memorial Church",
            intended_contact="info@glide.org",
            subject="Donation question",
            body="Hello!",
        )
        assert draft_id >= 2
        status = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()["status"]
        assert status == "pending_approval"
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    finally:
        conn.close()

    capsys.readouterr()
    rc = _run_cli(["cancel-draft", "--draft-id", str(draft_id)])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and out["ok"] is True and out["status"] == "cancelled"

    # Cancelled draft cannot be sent.
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc != 0 and out["ok"] is False
    assert fake_smtp.instances == []


def test_smtp_from_email_overrides_relay_login_but_to_stays_test_sink(env, monkeypatch, fake_smtp):
    draft_id = _setup(env, monkeypatch, recipient="test-inbox@example.com")
    monkeypatch.setenv("SMTP_USERNAME", "9a1b2c001@smtp-brevo.com")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "verified-sender@example.com")
    rc = _run_cli(["send-draft", "--draft-id", str(draft_id), "--confirm"])
    assert rc == 0
    msg = fake_smtp.instances[0].sent[0]
    assert "verified-sender@example.com" in msg["From"]
    assert msg["To"] == "test-inbox@example.com"


def test_mailer_rejects_empty_recipient_even_when_called_directly(env, monkeypatch):
    monkeypatch.delenv("TEST_RECIPIENT_EMAIL", raising=False)
    with pytest.raises(RuntimeError):
        mailer.send_to_test_sink(
            intended_org="Org",
            intended_contact="org@example.org",
            subject="Hi",
            body="Body",
        )
