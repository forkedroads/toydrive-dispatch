"""Google Calendar sync for ToyDrive Dispatch (service-account route).

Creates/updates/deletes events on ONE dedicated Google Calendar that the
user shares with a service account ("Make changes to events"). Safety by
construction, mirroring the mailer invariant:
- The calendar ID comes only from GOOGLE_CALENDAR_ID env; no function
  accepts a different calendar target.
- Credentials come only from GOOGLE_CALENDAR_CREDENTIALS (path to the
  service-account JSON). Nothing here can reach any other calendar.
- Every failure is returned as {"ok": False, ...}; calendar sync must
  never block or fail a claim.
"""

from __future__ import annotations

import base64
import json
import os
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

import ics_builder

API_BASE = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
def timezone_name() -> str:
    return (os.environ.get("TOYDRIVE_TIMEZONE") or "").strip() or "America/Los_Angeles"


# Backwards-compatible module constant (prefer timezone_name()).
TIMEZONE = timezone_name()


def calendar_id() -> str:
    return (os.environ.get("GOOGLE_CALENDAR_ID") or "").strip()


def credentials_path() -> str:
    return (
        os.environ.get("GOOGLE_CALENDAR_CREDENTIALS")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or ""
    ).strip()


def credentials_json() -> str:
    return (os.environ.get("GOOGLE_CALENDAR_CREDENTIALS_JSON") or "").strip()


def is_configured() -> bool:
    if calendar_id() and credentials_json():
        return True
    creds = credentials_path()
    return bool(calendar_id() and creds and Path(creds).is_file())


def event_id_for_claim(claim_id: int) -> str:
    # Google event IDs: 5-1024 chars from [a-v0-9] (base32hex alphabet).
    return f"tdclaim{int(claim_id)}"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _access_token(creds: dict, *, http: Any = None) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": creds.get("private_key_id", "")}
    claim = {
        "iss": creds["client_email"],
        "scope": SCOPE,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claim, separators=(",", ":")).encode())
    )
    key = serialization.load_pem_private_key(
        str(creds["private_key"]).encode(), password=None
    )
    signature = key.sign(
        signing_input.encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    jwt = signing_input + "." + _b64url(signature)
    client = http or httpx
    resp = client.post(
        TOKEN_URL,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt,
        },
        timeout=20,
    )
    resp.raise_for_status()
    return str(resp.json()["access_token"])


def _api(method: str, path: str, token: str, body: dict | None = None, *, http: Any = None) -> httpx.Response:
    client = http or httpx
    return client.request(
        method,
        f"{API_BASE}{path}",
        headers={"Authorization": f"Bearer {token}"},
        json=body,
        timeout=20,
    )


def build_event_body(
    need: dict,
    *,
    claim_id: int,
    event_start: str | None = None,
    duration_min: int = 60,
    status: str = "tentative",
) -> dict:
    start = ics_builder._parse_event_start(need, event_start)
    end = start + timedelta(minutes=max(1, int(duration_min)))
    title = str(
        need.get("short_name") or need.get("title") or f"ToyDrive need #{need.get('id', '')}"
    ).strip()
    lines = [
        str(need.get("title") or title),
        "",
        str(need.get("description") or ""),
        "",
        f"Hours: {need.get('hours_text') or 'See listing'}",
    ]
    if need.get("action_url"):
        lines.append(f"Listing: {need['action_url']}")
    if need.get("source_name"):
        lines.append(f"Organization: {need['source_name']}")
    lines.append(f"ToyDrive need #{need.get('id', '')} / claim #{claim_id}")
    return {
        "id": event_id_for_claim(claim_id),
        "summary": title,
        "status": status if status in ("tentative", "confirmed") else "tentative",
        "location": str(need.get("address") or need.get("location_name") or ""),
        "description": "\n".join(lines),
        "start": {"dateTime": start.isoformat(), "timeZone": timezone_name()},
        "end": {"dateTime": end.isoformat(), "timeZone": timezone_name()},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": 1440}],
        },
        "extendedProperties": {
            "private": {"toydrive_claim_id": str(claim_id), "toydrive_need_id": str(need.get("id", ""))}
        },
    }


def _load_creds() -> dict:
    raw = credentials_json()
    if raw:
        return json.loads(raw)
    return json.loads(Path(credentials_path()).read_text(encoding="utf-8"))


def upsert_event(
    need: dict,
    *,
    claim_id: int,
    event_start: str | None = None,
    duration_min: int = 60,
    status: str = "tentative",
    _http: Any = None,
    _token: str | None = None,
) -> dict:
    """Create (or patch on conflict) the calendar event for a claim."""
    if not is_configured():
        return {"ok": False, "reason": "google_calendar_not_configured"}
    try:
        token = _token or _access_token(_load_creds(), http=_http)
        body = build_event_body(
            need, claim_id=claim_id, event_start=event_start,
            duration_min=duration_min, status=status,
        )
        cal = calendar_id()
        resp = _api("POST", f"/calendars/{cal}/events", token, body, http=_http)
        if resp.status_code == 409:  # already exists -> patch instead
            event_id = event_id_for_claim(claim_id)
            resp = _api("PATCH", f"/calendars/{cal}/events/{event_id}", token, body, http=_http)
        resp.raise_for_status()
        data = resp.json()
        return {
            "ok": True,
            "event_id": data.get("id") or event_id_for_claim(claim_id),
            "html_link": data.get("htmlLink"),
            "status": data.get("status"),
        }
    except Exception as exc:  # sync failure must never block a claim
        return {"ok": False, "reason": "calendar_sync_failed", "error": str(exc)[:300]}


def delete_event(claim_id: int, *, _http: Any = None, _token: str | None = None) -> dict:
    if not is_configured():
        return {"ok": False, "reason": "google_calendar_not_configured"}
    try:
        token = _token or _access_token(_load_creds(), http=_http)
        event_id = event_id_for_claim(claim_id)
        resp = _api("DELETE", f"/calendars/{calendar_id()}/events/{event_id}", token, http=_http)
        if resp.status_code in (200, 204, 404, 410):  # gone is the goal
            return {"ok": True, "event_id": event_id, "deleted": resp.status_code != 404}
        resp.raise_for_status()
        return {"ok": True, "event_id": event_id, "deleted": True}
    except Exception as exc:
        return {"ok": False, "reason": "calendar_sync_failed", "error": str(exc)[:300]}
