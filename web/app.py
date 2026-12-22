"""ToyDrive Dispatch — Mobile Needs Board (FastAPI + Jinja2 + HTMX).

Shares the SQLite database with ``skills/toydrive/toydrive_cli.py`` and delegates
all writes to the deterministic CLI functions (same safety invariants).
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

WEB_DIR = Path(__file__).resolve().parent
REPO_ROOT = WEB_DIR.parent
SKILL_DIR = REPO_ROOT / "skills" / "toydrive"
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

import toydrive_cli as cli  # noqa: E402

cli.load_dotenv()

REGIONS = ["San Francisco", "Peninsula", "South Bay", "East Bay", "North Bay"]
DEFAULT_METRO = "San Francisco Bay Area"
CATEGORIES = ["toy", "volunteer_shift", "essentials", "food"]
URGENCIES = ["high", "medium", "low"]


def _load_regions_config() -> tuple[str, list[str]]:
    """Metro + configured region names from config/regions.yaml (wizard-generated)."""
    override = (os.environ.get("TOYDRIVE_CONFIG_DIR") or "").strip()
    root = Path(override).expanduser() if override else REPO_ROOT
    path = root / "config" / "regions.yaml"
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        names = [
            str(r["name"])
            for r in (data.get("regions") or [])
            if isinstance(r, dict) and r.get("name")
        ]
        metro = str(data.get("metro") or "").strip()
        if names:
            return metro or DEFAULT_METRO, names
    except Exception:
        pass
    return DEFAULT_METRO, list(REGIONS)


def _all_regions_label(metro: str) -> str:
    if "bay area" in metro.lower():
        return "All Bay Area"
    short = metro.split(",")[0].strip() or metro
    return f"All {short}"

app = FastAPI(title="ToyDrive Dispatch — Mobile Needs Board", version="1.2.0")
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))


# --------------------------------------------------------------------------- #
# Template helpers
# --------------------------------------------------------------------------- #
def countdown_text(deadline_iso: str | None) -> str:
    if not deadline_iso:
        return "No deadline listed"
    raw = str(deadline_iso).strip()
    try:
        if "T" in raw:
            due = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
        else:
            due = datetime.fromisoformat(raw[:10]).replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
        delta = due - now
        total_seconds = delta.total_seconds()
        if total_seconds < 0:
            return "Deadline passed"
        days = int(total_seconds // 86400)
        hours = int((total_seconds % 86400) // 3600)
        if days >= 1:
            return f"Due in {days}d {hours}h"
        if hours >= 1:
            return f"Due in {hours}h"
        return "Due within the hour"
    except ValueError:
        return raw


templates.env.filters["countdown"] = countdown_text


def _configured_pin() -> str:
    return (os.environ.get("BOARD_PIN") or "").strip()


def _pin_ok(request: Request, pin: str | None) -> bool:
    expected = _configured_pin()
    if not expected:
        return True
    supplied = (pin if pin is not None else request.headers.get("x-board-pin") or "").strip()
    return supplied == expected


def _connection() -> sqlite3.Connection:
    return cli.get_connection()


def _claims_with_needs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.id AS claim_id, c.need_id AS claim_need_id, c.claimer_name, c.quantity,
               c.status AS claim_status, c.ics_path, c.google_event_link, c.followup_scheduled_at,
               c.created_at AS claim_created_at, c.updated_at AS claim_updated_at,
               n.id, n.title, n.category, n.age_group, n.urgency, n.description,
               n.location_name, n.address, n.hours_text, n.deadline_iso, n.action_url,
               n.quantity_needed, n.quantity_claimed, n.status AS need_status,
               s.region AS region, s.name AS source_name, s.url AS source_url
        FROM claims c
        JOIN needs n ON n.id = c.need_id
        JOIN sources s ON s.id = n.source_id
        WHERE c.status IN ('claimed', 'dropped_off')
        ORDER BY c.created_at DESC, c.id DESC
        LIMIT 100
        """
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        claim = {
            "id": data.pop("claim_id"),
            "need_id": data.pop("claim_need_id"),
            "claimer_name": data.pop("claimer_name"),
            "quantity": data.pop("quantity"),
            "status": data.pop("claim_status"),
            "ics_path": data.pop("ics_path"),
            "google_event_link": data.pop("google_event_link", None),
            "followup_scheduled_at": data.pop("followup_scheduled_at"),
            "created_at": data.pop("claim_created_at"),
            "updated_at": data.pop("claim_updated_at"),
        }
        need = data
        need["status"] = need.pop("need_status")
        items.append({"need": need, "claim": claim})
    return items


def _render_card(
    request: Request,
    need: dict[str, Any] | None,
    *,
    status_code: int = 200,
    error: str | None = None,
    notice: str | None = None,
    claim: dict[str, Any] | None = None,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="partials/need_card.html",
        context={
            "need": need,
            "claim": claim,
            "error": error,
            "notice": notice,
            "pin_required": bool(_configured_pin()),
        },
        status_code=status_code,
    )


def _get_claim(conn: sqlite3.Connection, claim_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/", response_class=HTMLResponse)
def board(
    request: Request,
    region: str = "",
    category: str = "",
    urgency: str = "",
    status: str = "open",
    tab: str = "needs",
    show_volunteers: str = "",
):
    if tab not in ("needs", "claims", "outbox", "security"):
        tab = "needs"
    if status not in ("open", "claimed", "completed", "expired", "any"):
        status = "open"
    # Volunteer shifts (category=volunteer_shift, mostly Idealist feed) are
    # hidden by default so donation needs aren't drowned out. Removing the
    # filter (?show_volunteers=1) or explicitly picking that category shows them.
    show_volunteers_bool = str(show_volunteers).lower() in ("1", "true", "yes", "on")
    if category == "volunteer_shift":
        show_volunteers_bool = True

    conn = _connection()
    try:
        if status == "open":
            # Board "open" means active: open needs plus partially/fully claimed ones.
            active = cli.query_needs(
                conn,
                status=None,
                region=region or None,
                category=category or None,
                urgency=urgency or None,
                limit=500,
            )
            needs = [n for n in active if n["status"] in ("open", "claimed")]
            if not show_volunteers_bool:
                needs = [n for n in needs if n.get("category") != "volunteer_shift"]
            needs = needs[:100]
        else:
            needs = cli.query_needs(
                conn,
                status=status,
                region=region or None,
                category=category or None,
                urgency=urgency or None,
                limit=100,
            )
            if not show_volunteers_bool:
                needs = [n for n in needs if n.get("category") != "volunteer_shift"]
        claims = _claims_with_needs(conn)
        outbox = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM outbox ORDER BY sent_at DESC, id DESC LIMIT 100"
            ).fetchall()
        ]
        security_events = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM security_events ORDER BY created_at DESC, id DESC LIMIT 100"
            ).fetchall()
        ]
        db_regions = [
            str(r["region"])
            for r in conn.execute(
                "SELECT DISTINCT region FROM sources WHERE region IS NOT NULL AND region != '' ORDER BY region"
            ).fetchall()
        ]
        if show_volunteers_bool:
            open_count = conn.execute(
                "SELECT COUNT(*) AS c FROM needs WHERE status IN ('open', 'claimed')"
            ).fetchone()["c"]
        else:
            open_count = conn.execute(
                "SELECT COUNT(*) AS c FROM needs WHERE status IN ('open', 'claimed') "
                "AND category != 'volunteer_shift'"
            ).fetchone()["c"]
    finally:
        cli.close_connection(conn)

    metro, configured_regions = _load_regions_config()
    regions = list(configured_regions)
    for name in db_regions:
        if name not in regions:
            regions.append(name)

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "tab": tab,
            "region": region,
            "category": category,
            "urgency": urgency,
            "status": status,
            "metro": metro,
            "all_label": _all_regions_label(metro),
            "regions": regions,
            "categories": CATEGORIES,
            "urgencies": URGENCIES,
            "needs": needs,
            "claims": claims,
            "outbox": outbox,
            "security_events": security_events,
            "open_count": open_count,
            "claims_count": len(claims),
            "show_volunteers": show_volunteers_bool,
            "pin_required": bool(_configured_pin()),
        },
    )


@app.post("/claims", response_class=HTMLResponse)
def create_claim(
    request: Request,
    need_id: int = Form(...),
    claimer_name: str = Form("Board User"),
    qty: int = Form(1),
    pin: str = Form(""),
):
    conn = _connection()
    try:
        need = cli.get_need_with_source(conn, need_id)
        if not _pin_ok(request, pin):
            return _render_card(
                request, need, status_code=403, error="Invalid or missing Board PIN."
            )
        try:
            result = cli.claim_need(conn, need_id=need_id, claimer=claimer_name, qty=qty)
        except ValueError as exc:
            return _render_card(request, need, status_code=409, error=str(exc))
        updated = cli.get_need_with_source(conn, need_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Need not found")
    finally:
        cli.close_connection(conn)

    if request.headers.get("hx-request") != "true":
        return RedirectResponse(url="/", status_code=303)
    return _render_card(
        request,
        updated,
        notice=f"Claimed {result['quantity']} (claim #{result['claim_id']}).",
    )


@app.post("/claims/{claim_id}/done", response_class=HTMLResponse)
def claim_done(request: Request, claim_id: int, pin: str = Form("")):
    conn = _connection()
    try:
        claim = _get_claim(conn, claim_id)
        if claim is None:
            raise HTTPException(status_code=404, detail="Claim not found")
        need = cli.get_need_with_source(conn, int(claim["need_id"]))
        if not _pin_ok(request, pin):
            return _render_card(
                request,
                need,
                claim=claim,
                status_code=403,
                error="Invalid or missing Board PIN.",
            )
        try:
            result = cli.mark_done(conn, claim_id=claim_id)
        except ValueError as exc:
            return _render_card(
                request, need, claim=claim, status_code=409, error=str(exc)
            )
        updated = cli.get_need_with_source(conn, int(claim["need_id"]))
        updated_claim = _get_claim(conn, claim_id)
    finally:
        cli.close_connection(conn)

    if request.headers.get("hx-request") != "true":
        return RedirectResponse(url="/?tab=claims", status_code=303)
    return _render_card(
        request,
        updated,
        claim=updated_claim,
        notice=f"Claim #{claim_id} marked dropped off (need is {result['need_status']}).",
    )


@app.post("/claims/{claim_id}/release", response_class=HTMLResponse)
def claim_release(request: Request, claim_id: int, pin: str = Form("")):
    conn = _connection()
    try:
        claim = _get_claim(conn, claim_id)
        if claim is None:
            raise HTTPException(status_code=404, detail="Claim not found")
        need = cli.get_need_with_source(conn, int(claim["need_id"]))
        if not _pin_ok(request, pin):
            return _render_card(
                request,
                need,
                claim=claim,
                status_code=403,
                error="Invalid or missing Board PIN.",
            )
        try:
            cli.release_claim(conn, claim_id=claim_id)
        except ValueError as exc:
            return _render_card(
                request, need, claim=claim, status_code=409, error=str(exc)
            )
        updated = cli.get_need_with_source(conn, int(claim["need_id"]))
    finally:
        cli.close_connection(conn)

    if request.headers.get("hx-request") != "true":
        return RedirectResponse(url="/?tab=claims", status_code=303)
    return _render_card(
        request,
        updated,
        claim=None,
        notice=f"Claim #{claim_id} released; need is open again.",
    )


@app.get("/needs/{need_id}/calendar.ics")
def need_calendar(need_id: int):
    conn = _connection()
    try:
        try:
            path = cli.make_ics_for_need(conn, need_id=need_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Need not found")
    finally:
        cli.close_connection(conn)
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8")
    return Response(
        content=content,
        media_type="text/calendar",
        headers={
            "Content-Disposition": f'attachment; filename="{file_path.name}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/health")
def health():
    try:
        conn = _connection()
        try:
            last_run = None
            try:
                row = conn.execute(
                    "SELECT * FROM runs ORDER BY id DESC LIMIT 1"
                ).fetchone()
                last_run = dict(row) if row else None
            except sqlite3.OperationalError:
                last_run = None
        finally:
            cli.close_connection(conn)
        return JSONResponse(
            {"status": "ok", "db": "connected", "last_run": last_run}
        )
    except Exception as exc:  # pragma: no cover
        return JSONResponse(
            {"status": "error", "db": "disconnected", "last_run": None, "error": str(exc)},
            status_code=503,
        )
