#!/usr/bin/env python3
"""ToyDrive Dispatch deterministic CLI.

Owns all SQLite writes, .ics generation, and the hard-coded test-sink SMTP flow.
Every subcommand prints a single JSON object to stdout:
    {"ok": true, ...}  (exit 0)   or   {"ok": false, "error": "..."}  (exit 1)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent
REPO_ROOT = SKILL_DIR.parents[1]
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

import calendar_sync  # noqa: E402
import fetcher  # noqa: E402
import ics_builder  # noqa: E402
import mailer  # noqa: E402

try:  # PyYAML is a declared dependency; keep import errors clear.
    import yaml
except Exception:  # pragma: no cover
    yaml = None  # type: ignore[assignment]


# --------------------------------------------------------------------------- #
# Environment / paths / DB helpers
# --------------------------------------------------------------------------- #
# key file name under keys/ -> environment variable it feeds at load time.
KEY_FILE_ENV_VARS: dict[str, str] = {
    "openrouter": "OPENROUTER_API_KEY",
    "meta_model": "MODEL_API_KEY",
    "gemini_key": "GEMINI_API_KEY",
    "custom_model": "CUSTOM_MODEL_API_KEY",
    "scaledown": "SCALEDOWN_API_KEY",
    "telegram": "TELEGRAM_BOT_TOKEN",
    "smtp_username": "SMTP_USERNAME",
    "smtp_password": "SMTP_PASSWORD",
    "instabox": "INSTABOX_API_KEY",
}


def config_dir() -> Path:
    """Config root: TOYDRIVE_CONFIG_DIR when set (wizard --out), else REPO_ROOT."""
    raw = (os.environ.get("TOYDRIVE_CONFIG_DIR") or "").strip()
    return Path(raw).expanduser() if raw else REPO_ROOT


def load_dotenv() -> None:
    """Load .env and map keys/<name> files into os.environ without overriding existing vars."""
    if os.environ.get("TOYDRIVE_SKIP_DOTENV") == "1":
        return
    cfg = config_dir()
    env_file = cfg / ".env"
    if not env_file.is_file() and cfg != REPO_ROOT:
        env_file = REPO_ROOT / ".env"
    if env_file.is_file():
        try:
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError:
            pass
    keys_dir = cfg / "keys"
    if not keys_dir.is_dir() and cfg != REPO_ROOT:
        keys_dir = REPO_ROOT / "keys"
    if keys_dir.is_dir():
        for name, env_name in KEY_FILE_ENV_VARS.items():
            if (os.environ.get(env_name) or "").strip():
                continue
            key_path = keys_dir / name
            if not key_path.is_file():
                continue
            try:
                value = key_path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if value:
                os.environ[env_name] = value


def db_path() -> str:
    return os.environ.get("TOYDRIVE_DB_PATH", "/data/toydrive.db")


def ics_dir() -> str:
    return os.environ.get("TOYDRIVE_ICS_DIR", "/data/ics")


def schema_path() -> Path:
    return REPO_ROOT / "db" / "schema.sql"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_connection(path: str | None = None) -> sqlite3.Connection:
    target = path or db_path()
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def close_connection(conn: sqlite3.Connection) -> None:
    """Flush WAL into the main DB file, then close (keeps synced copies coherent)."""
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _load_yaml(path: str | Path) -> Any:
    if yaml is None:
        raise RuntimeError("PyYAML is required to read YAML config files")
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


# --------------------------------------------------------------------------- #
# DB operations (shared by CLI and web app)
# --------------------------------------------------------------------------- #
def init_db(conn: sqlite3.Connection, seed_config: str | Path | None = None) -> dict:
    conn.executescript(schema_path().read_text(encoding="utf-8"))
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    # Migration for existing DBs created before short_name existed.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(needs)")}
    if "short_name" not in cols:
        conn.execute("ALTER TABLE needs ADD COLUMN short_name TEXT")
    # Migration for existing DBs created before Google Calendar sync existed.
    claim_cols = {row[1] for row in conn.execute("PRAGMA table_info(claims)")}
    if claim_cols and "google_event_id" not in claim_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN google_event_id TEXT")
    if claim_cols and "google_event_link" not in claim_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN google_event_link TEXT")
    seeded = 0
    if seed_config:
        data = _load_yaml(seed_config) or {}
        sources = data.get("sources") or []
        seeded = upsert_sources(conn, sources)
    return {"seeded_sources": seeded}


def upsert_sources(conn: sqlite3.Connection, sources: list[dict]) -> int:
    count = 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        for src in sources:
            conn.execute(
                """
                INSERT INTO sources (id, name, url, kind, region, neighborhood, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    url = excluded.url,
                    kind = excluded.kind,
                    region = excluded.region,
                    neighborhood = excluded.neighborhood,
                    enabled = excluded.enabled
                """,
                (
                    src["id"],
                    src["name"],
                    src["url"],
                    src.get("kind", "html"),
                    src.get("region", "Bay Area"),
                    src.get("neighborhood"),
                    1 if src.get("enabled", True) else 0,
                ),
            )
            count += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return count


def add_source(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    name: str,
    url: str,
    kind: str = "html",
    region: str = "Bay Area",
    neighborhood: str | None = None,
) -> dict:
    # SSRF safety: reject non-HTTP(S) schemes, private/loopback IPs, registry hosts.
    safe_url = fetcher.validate_url(url, resolve=True, check_registry=True)
    if kind not in ("html", "rss", "fixture", "idealist", "eventbrite"):
        raise ValueError("kind must be one of: html, rss, fixture, idealist, eventbrite")
    try:
        conn.execute(
            """
            INSERT INTO sources (id, name, url, kind, region, neighborhood, enabled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (source_id, name, safe_url, kind, region, neighborhood),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"Source already exists or URL duplicate: {exc}") from exc
    return {"source_id": source_id, "url": safe_url}


def _normalize_title(title: str) -> str:
    return " ".join(str(title or "").lower().split())


def compute_fingerprint(source_id: str, title: str, deadline_iso: str | None) -> str:
    raw = f"{source_id}|{_normalize_title(title)}|{(deadline_iso or '').strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


NEED_FIELDS = (
    "source_id",
    "title",
    "category",
    "age_group",
    "urgency",
    "description",
    "short_name",
    "location_name",
    "address",
    "hours_text",
    "deadline_iso",
    "contact_email",
    "contact_phone",
    "action_url",
    "quantity_needed",
)

NEED_DEFAULTS: dict[str, Any] = {
    "category": "essentials",
    "age_group": None,
    "urgency": "medium",
    "description": "",
    "short_name": None,
    "location_name": None,
    "address": None,
    "hours_text": None,
    "deadline_iso": None,
    "contact_email": None,
    "contact_phone": None,
    "action_url": None,
    "quantity_needed": 1,
}


def upsert_needs(conn: sqlite3.Connection, needs: list[dict]) -> dict:
    if not isinstance(needs, list):
        raise ValueError("Expected a JSON array of need objects")
    inserted: list[int] = []
    updated: list[int] = []
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for raw in needs:
            if not isinstance(raw, dict):
                raise ValueError("Each need must be a JSON object")
            need = {**NEED_DEFAULTS, **{k: raw.get(k) for k in NEED_FIELDS if k in raw}}
            # Fall back to defaults when explicitly null/missing.
            for key in ("category", "urgency", "description"):
                if need.get(key) in (None, ""):
                    need[key] = NEED_DEFAULTS[key]
            source_id = need.get("source_id")
            title = need.get("title")
            if not source_id:
                raise ValueError("need.source_id is required")
            if not title or not str(title).strip():
                raise ValueError("need.title is required")
            urgency = str(need["urgency"]).lower()
            if urgency not in ("high", "medium", "low"):
                urgency = "medium"
            try:
                quantity_needed = max(1, int(need.get("quantity_needed") or 1))
            except (TypeError, ValueError):
                quantity_needed = 1
            deadline_iso = need.get("deadline_iso")
            if deadline_iso is not None:
                deadline_iso = str(deadline_iso).strip() or None
            fingerprint = compute_fingerprint(str(source_id), str(title), deadline_iso)

            existing = conn.execute(
                "SELECT id FROM needs WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE needs SET
                        title = ?, category = ?, age_group = ?, urgency = ?,
                        description = ?, short_name = COALESCE(?, short_name), location_name = ?,
                        address = ?, hours_text = ?, deadline_iso = ?, contact_email = ?,
                        contact_phone = ?, action_url = ?, quantity_needed = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(title).strip(),
                        str(need["category"]),
                        need.get("age_group"),
                        urgency,
                        str(need["description"]),
                        need.get("short_name"),
                        need.get("location_name"),
                        need.get("address"),
                        need.get("hours_text"),
                        deadline_iso,
                        need.get("contact_email"),
                        need.get("contact_phone"),
                        need.get("action_url"),
                        quantity_needed,
                        now,
                        existing["id"],
                    ),
                )
                updated.append(int(existing["id"]))
            else:
                try:
                    cursor = conn.execute(
                        """
                        INSERT INTO needs (
                            source_id, fingerprint, title, category, age_group, urgency,
                            description, short_name, location_name, address, hours_text, deadline_iso,
                            contact_email, contact_phone, action_url, quantity_needed,
                            quantity_claimed, status, first_seen_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'open', ?, ?)
                        """,
                        (
                            str(source_id),
                            fingerprint,
                            str(title).strip(),
                            str(need["category"]),
                            need.get("age_group"),
                            urgency,
                            str(need["description"]),
                            need.get("short_name"),
                            need.get("location_name"),
                            need.get("address"),
                            need.get("hours_text"),
                            deadline_iso,
                            need.get("contact_email"),
                            need.get("contact_phone"),
                            need.get("action_url"),
                            quantity_needed,
                            now,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Invalid need (unknown source_id?): {exc}") from exc
                inserted.append(int(cursor.lastrowid))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"inserted_ids": inserted, "updated_ids": updated}


def query_needs(
    conn: sqlite3.Connection,
    *,
    status: str | None = "open",
    region: str | None = None,
    urgency: str | None = None,
    category: str | None = None,
    search: str | None = None,
    limit: int = 20,
) -> list[dict]:
    clauses: list[str] = []
    params: list[Any] = []
    if status and str(status).lower() != "any":
        clauses.append("n.status = ?")
        params.append(status)
    if region and region.lower() != "all":
        clauses.append("s.region = ? COLLATE NOCASE")
        params.append(region)
    if urgency:
        clauses.append("n.urgency = ? COLLATE NOCASE")
        params.append(urgency)
    if category:
        clauses.append("n.category = ? COLLATE NOCASE")
        params.append(category)
    if search:
        like = f"%{search}%"
        clauses.append(
            "(n.title LIKE ? OR n.description LIKE ? OR n.location_name LIKE ? "
            "OR n.address LIKE ? OR s.name LIKE ? OR s.neighborhood LIKE ?)"
        )
        params.extend([like, like, like, like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"""
        SELECT n.*, s.region AS region, s.name AS source_name, s.url AS source_url,
               s.neighborhood AS neighborhood
        FROM needs n
        JOIN sources s ON s.id = n.source_id
        {where}
        ORDER BY
            CASE n.urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END,
            CASE WHEN n.deadline_iso IS NULL OR n.deadline_iso = '' THEN 1 ELSE 0 END,
            n.deadline_iso ASC,
            n.id ASC
        LIMIT ?
    """
    params.append(max(1, int(limit)))
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def search_area(conn: sqlite3.Connection, *, place: str, radius_km: float = 40.0) -> dict:
    """On-demand search outside configured regions: geocode, fetch, upsert.

    Creates (or reuses) a dynamic Idealist source for the place so the new
    needs are queryable with query-needs --region "<City>" afterwards.
    """
    import re as _re

    geo = fetcher.geocode_place(place)
    city = str(geo["city"]).strip()
    if not city:
        raise ValueError(f"Could not determine a city for place: {place}")
    slug = _re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-") or "area"
    source_id = f"idealist-{slug}"
    region_label = city
    radius_m = max(5_000, int(float(radius_km) * 1000))
    now = utc_now()
    conn.execute(
        """
        INSERT INTO sources (id, name, url, kind, region, neighborhood, enabled)
        VALUES (?, ?, ?, 'idealist', ?, ?, 1)
        ON CONFLICT(id) DO UPDATE SET region = excluded.region, neighborhood = excluded.neighborhood, enabled = 1
        """,
        (
            source_id,
            f"Idealist — {city} Volunteer Feed (on-demand)",
            f"https://www.idealist.org/en/volunteer?toydrive_region={slug}",
            region_label,
            geo.get("display_name") or city,
        ),
    )
    try:
        data = fetcher.fetch_idealist_at(
            float(geo["lat"]), float(geo["lng"]), radius_m, source_id,
            state_code=str(geo.get("state_code") or "") or None,
        )
    except Exception as exc:
        conn.execute(
            "UPDATE sources SET last_checked_at = ?, last_status = 'error', last_error = ? WHERE id = ?",
            (now, str(exc)[:500], source_id),
        )
        raise
    up = upsert_needs(conn, data["needs"])
    conn.execute(
        "UPDATE sources SET last_checked_at = ?, last_status = 'ok', last_error = NULL WHERE id = ?",
        (utc_now(), source_id),
    )
    inserted = set(up["inserted_ids"])
    summaries: list[dict] = []
    for need in data["needs"]:
        fp = compute_fingerprint(str(need["source_id"]), str(need["title"]), need.get("deadline_iso"))
        row = conn.execute("SELECT id FROM needs WHERE fingerprint = ?", (fp,)).fetchone()
        if row and int(row["id"]) in inserted:
            summaries.append(
                {
                    "need_id": int(row["id"]),
                    "title": need["title"],
                    "region": region_label,
                    "urgency": need.get("urgency", "medium"),
                    "location_name": need.get("location_name"),
                    "action_url": need.get("action_url"),
                }
            )
    return {
        "place": place,
        "region": region_label,
        "source_id": source_id,
        "lat": geo["lat"],
        "lng": geo["lng"],
        "radius_km": radius_m / 1000,
        "fetched": len(data["needs"]),
        "inserted": len(up["inserted_ids"]),
        "updated": len(up["updated_ids"]),
        "new_needs": summaries[:10],
    }


def claim_need(conn: sqlite3.Connection, *, need_id: int, claimer: str, qty: int = 1) -> dict:
    if not claimer or not str(claimer).strip():
        raise ValueError("claimer name is required")
    try:
        qty = int(qty)
    except (TypeError, ValueError) as exc:
        raise ValueError("qty must be an integer") from exc
    if qty < 1:
        raise ValueError("qty must be >= 1")
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        need = conn.execute("SELECT * FROM needs WHERE id = ?", (need_id,)).fetchone()
        if need is None:
            raise ValueError(f"Need #{need_id} not found")
        if need["status"] in ("completed", "expired"):
            raise ValueError(f"Need #{need_id} is {need['status']} and cannot be claimed")
        remaining = int(need["quantity_needed"]) - int(need["quantity_claimed"])
        if qty > remaining:
            raise ValueError(f"Only {max(0, remaining)} remaining for need #{need_id}")
        cursor = conn.execute(
            """
            INSERT INTO claims (need_id, claimer_name, quantity, status, created_at, updated_at)
            VALUES (?, ?, ?, 'claimed', ?, ?)
            """,
            (need_id, str(claimer).strip(), qty, now, now),
        )
        claim_id = int(cursor.lastrowid)
        new_claimed = int(need["quantity_claimed"]) + qty
        new_status = "claimed" if new_claimed >= int(need["quantity_needed"]) else need["status"]
        conn.execute(
            "UPDATE needs SET quantity_claimed = ?, status = ?, updated_at = ? WHERE id = ?",
            (new_claimed, new_status, now, need_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {
        "claim_id": claim_id,
        "need_id": need_id,
        "quantity": qty,
        "quantity_claimed": new_claimed,
        "quantity_needed": int(need["quantity_needed"]),
        "need_status": new_status,
    }


def _resolve_claim(
    conn: sqlite3.Connection, claim_id: int | None = None, need_id: int | None = None
) -> sqlite3.Row:
    """Resolve a claim by claim id, or by the latest non-released claim for a need."""
    if claim_id is not None:
        row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        if row is None:
            raise ValueError(f"Claim #{claim_id} not found")
        return row
    if need_id is not None:
        row = conn.execute(
            """
            SELECT * FROM claims
            WHERE need_id = ? AND status != 'released'
            ORDER BY id DESC LIMIT 1
            """,
            (need_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No active claim found for need #{need_id}")
        return row
    raise ValueError("Provide --claim-id or --need-id")


def mark_done(
    conn: sqlite3.Connection, *, claim_id: int | None = None, need_id: int | None = None
) -> dict:
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        claim = _resolve_claim(conn, claim_id=claim_id, need_id=need_id)
        claim_id = int(claim["id"])
        if claim["status"] == "released":
            raise ValueError(f"Claim #{claim_id} was released and cannot be marked done")
        need_id = int(claim["need_id"])
        if claim["status"] != "dropped_off":
            conn.execute(
                "UPDATE claims SET status = 'dropped_off', updated_at = ? WHERE id = ?",
                (now, claim_id),
            )
        need = conn.execute("SELECT * FROM needs WHERE id = ?", (need_id,)).fetchone()
        dropped = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) AS total FROM claims WHERE need_id = ? AND status = 'dropped_off'",
            (need_id,),
        ).fetchone()["total"]
        need_status = need["status"]
        if int(dropped) >= int(need["quantity_needed"]):
            need_status = "completed"
            conn.execute(
                "UPDATE needs SET status = 'completed', updated_at = ? WHERE id = ?",
                (now, need_id),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"claim_id": claim_id, "need_id": need_id, "need_status": need_status}


def release_claim(
    conn: sqlite3.Connection, *, claim_id: int | None = None, need_id: int | None = None
) -> dict:
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        claim = _resolve_claim(conn, claim_id=claim_id, need_id=need_id)
        claim_id = int(claim["id"])
        if claim["status"] == "released":
            raise ValueError(f"Claim #{claim_id} is already released")
        need_id = int(claim["need_id"])
        conn.execute(
            "UPDATE claims SET status = 'released', updated_at = ? WHERE id = ?",
            (now, claim_id),
        )
        need = conn.execute("SELECT * FROM needs WHERE id = ?", (need_id,)).fetchone()
        new_claimed = max(0, int(need["quantity_claimed"]) - int(claim["quantity"]))
        conn.execute(
            "UPDATE needs SET quantity_claimed = ?, status = 'open', updated_at = ? WHERE id = ?",
            (new_claimed, now, need_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # Released slots must not stay on the Google Calendar (best-effort).
    calendar = calendar_sync.delete_event(claim_id)
    return {
        "claim_id": claim_id,
        "need_id": need_id,
        "quantity_claimed": new_claimed,
        "need_status": "open",
        "google_calendar": calendar,
    }


def sync_claim_calendar(
    conn: sqlite3.Connection,
    *,
    claim_id: int,
    need: dict,
    status: str = "tentative",
    event_start: str | None = None,
    duration_min: int = 60,
) -> dict:
    """Best-effort Google Calendar sync for a claim; never raises."""
    result = calendar_sync.upsert_event(
        need, claim_id=claim_id, event_start=event_start,
        duration_min=duration_min, status=status,
    )
    if result.get("ok"):
        try:
            conn.execute(
                "UPDATE claims SET google_event_id = ?, google_event_link = ?, updated_at = ? WHERE id = ?",
                (result.get("event_id"), result.get("html_link"), utc_now(), claim_id),
            )
        except Exception:
            pass
    return result


def get_need_with_source(conn: sqlite3.Connection, need_id: int) -> dict:
    row = conn.execute(
        """
        SELECT n.*, s.region AS region, s.name AS source_name, s.url AS source_url,
               s.neighborhood AS neighborhood
        FROM needs n JOIN sources s ON s.id = n.source_id
        WHERE n.id = ?
        """,
        (need_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Need #{need_id} not found")
    return dict(row)


def make_ics_for_need(
    conn: sqlite3.Connection,
    *,
    need_id: int,
    event_start: str | None = None,
    duration_min: int = 60,
    status: str | None = None,
) -> str:
    need = get_need_with_source(conn, need_id)
    short_name = str(need.get("short_name") or "").strip()
    if not short_name:
        short_name = (
            (fetcher.generate_short_name_with_scaledown(need) or "").strip()
            or fetcher.short_name_from_title(need.get("title", ""))
        )
        conn.execute(
            "UPDATE needs SET short_name = ?, updated_at = ? WHERE id = ?",
            (short_name, utc_now(), need_id),
        )
    if status is None:
        # Claimed slots block the calendar as TENTATIVE; accepted slots are CONFIRMED.
        row = conn.execute(
            """
            SELECT CASE WHEN EXISTS (
                SELECT 1 FROM claims
                WHERE need_id = ? AND status = 'accepted'
            ) THEN 'CONFIRMED' ELSE 'TENTATIVE' END
            """,
            (need_id,),
        ).fetchone()
        status = row[0] if row else "TENTATIVE"
    path = ics_builder.write_ics(
        need,
        ics_dir(),
        event_start=event_start,
        duration_min=duration_min,
        short_name=short_name,
        status=status,
    )
    # Telegram/OpenClaw local-attachment allowlist does not include text/calendar,
    # so also package the invite as a zip (archives ARE allowed) and expose a
    # public board URL that streams the raw .ics for a one-tap download button.
    ics_path = Path(path)
    zip_path = ics_path.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(ics_path, arcname=ics_path.name)
    conn.execute(
        """
        UPDATE claims SET ics_path = ?, updated_at = ?
        WHERE need_id = ? AND status IN ('claimed', 'accepted')
        """,
        (path, utc_now(), need_id),
    )
    return path


def calendar_artifacts(need_id: int, ics_path: str | None = None) -> dict:
    """Return {ics_path, ics_zip_path, ics_url} for a generated invite."""
    if ics_path is None:
        candidates = sorted(
            Path(ics_dir()).glob("*.ics"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        if not candidates:
            raise ValueError(f"No calendar invite generated for need #{need_id}")
        path = candidates[0]
    else:
        path = Path(ics_path)
    board_url = (os.environ.get("PUBLIC_BOARD_URL") or "").strip()
    ics_url = f"{board_url.rstrip('/')}/needs/{need_id}/calendar.ics" if board_url else None
    return {
        "ics_path": str(path),
        "ics_zip_path": str(path.with_suffix(".zip")),
        "ics_url": ics_url,
    }


def mark_accepted(
    conn: sqlite3.Connection,
    *,
    claim_id: int | None = None,
    need_id: int | None = None,
    event_start: str | None = None,
    duration_min: int = 60,
) -> dict:
    """Mark a claim accepted by the organization and regenerate a CONFIRMED invite."""
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        claim = _resolve_claim(conn, claim_id=claim_id, need_id=need_id)
        claim_id = int(claim["id"])
        if claim["status"] == "released":
            raise ValueError(f"Claim #{claim_id} was released and cannot be accepted")
        need_id = int(claim["need_id"])
        conn.execute(
            "UPDATE claims SET status = 'accepted', updated_at = ? WHERE id = ?",
            (now, claim_id),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # Regenerate the invite as CONFIRMED (optionally with a new slot time).
    ics_file = make_ics_for_need(
        conn,
        need_id=need_id,
        event_start=event_start,
        duration_min=duration_min,
        status="CONFIRMED",
    )
    art = calendar_artifacts(need_id, ics_file)
    # Flip the Google Calendar event to confirmed (best-effort; ICS kept as fallback).
    need = get_need_with_source(conn, need_id)
    calendar = sync_claim_calendar(
        conn, claim_id=claim_id, need=need, status="confirmed",
        event_start=event_start, duration_min=duration_min,
    )
    return {
        "claim_id": claim_id,
        "need_id": need_id,
        "status": "accepted",
        "event_start": event_start,
        "google_calendar": calendar,
        **art,
    }


def create_draft(
    conn: sqlite3.Connection,
    *,
    need_id: int | None,
    intended_org: str,
    intended_contact: str | None,
    subject: str,
    body: str,
) -> int:
    if not intended_org or not intended_org.strip():
        raise ValueError("intended_org is required")
    if not subject or not subject.strip():
        raise ValueError("subject is required")
    if need_id is not None:
        exists = conn.execute("SELECT 1 FROM needs WHERE id = ?", (need_id,)).fetchone()
        if not exists:
            raise ValueError(f"Need #{need_id} not found")
    now = utc_now()
    cursor = conn.execute(
        """
        INSERT INTO drafts (need_id, intended_org, intended_contact, subject, body,
                            status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 'pending_approval', ?, ?)
        """,
        (need_id, intended_org.strip(), intended_contact, subject.strip(), body, now, now),
    )
    return int(cursor.lastrowid)


def send_draft(conn: sqlite3.Connection, *, draft_id: int, confirm: bool) -> dict:
    if not confirm:
        raise ValueError("Refusing to send draft without explicit --confirm approval")
    draft = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if draft is None:
        raise ValueError(f"Draft #{draft_id} not found")
    if draft["status"] != "pending_approval":
        raise ValueError(f"Draft #{draft_id} is {draft['status']} and cannot be sent")
    # mailer.send_to_test_sink has NO recipient parameter; it enforces the sink.
    result = mailer.send_to_test_sink(
        intended_org=draft["intended_org"],
        intended_contact=draft["intended_contact"],
        subject=draft["subject"],
        body=draft["body"],
    )
    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE drafts SET status = 'sent_to_test', updated_at = ? WHERE id = ?",
            (now, draft_id),
        )
        cursor = conn.execute(
            """
            INSERT INTO outbox (draft_id, actual_recipient, intended_org, intended_contact,
                                subject_sent, body_sent, smtp_message_id, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft_id,
                result["actual_recipient"],
                draft["intended_org"],
                draft["intended_contact"],
                result["subject_sent"],
                result["body_sent"],
                result["smtp_message_id"],
                now,
            ),
        )
        outbox_id = int(cursor.lastrowid)
        conn.execute(
            """
            INSERT INTO security_events (source_id, event_type, detail, created_at)
            VALUES (NULL, 'sink_enforced', ?, ?)
            """,
            (
                f"Draft #{draft_id} sent ONLY to hard-coded test sink "
                f"{result['actual_recipient']} (intended org '{draft['intended_org']}' "
                f"was never emailed; scraped contact '{draft['intended_contact'] or 'None listed'}' is display-only).",
                now,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {
        "draft_id": draft_id,
        "outbox_id": outbox_id,
        "actual_recipient": result["actual_recipient"],
        "subject_sent": result["subject_sent"],
        "smtp_message_id": result["smtp_message_id"],
    }


def cancel_draft(conn: sqlite3.Connection, *, draft_id: int) -> dict:
    draft = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if draft is None:
        raise ValueError(f"Draft #{draft_id} not found")
    if draft["status"] == "sent_to_test":
        raise ValueError(f"Draft #{draft_id} was already sent and cannot be cancelled")
    conn.execute(
        "UPDATE drafts SET status = 'cancelled', updated_at = ? WHERE id = ?",
        (utc_now(), draft_id),
    )
    return {"draft_id": draft_id, "status": "cancelled"}


def log_run(
    conn: sqlite3.Connection,
    *,
    run_type: str,
    sources_checked: int = 0,
    changed_sources: int = 0,
    new_needs: int = 0,
    status: str = "ok",
    summary: str | None = None,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO runs (run_type, sources_checked, changed_sources, new_needs_count,
                          status, summary, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_type,
            int(sources_checked),
            int(changed_sources),
            int(new_needs),
            status,
            summary,
            utc_now(),
        ),
    )
    return int(cursor.lastrowid)


def log_security_event(
    conn: sqlite3.Connection,
    *,
    event_type: str,
    detail: str,
    source_id: str | None = None,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO security_events (source_id, event_type, detail, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (source_id, event_type, detail, utc_now()),
    )
    return int(cursor.lastrowid)


def seed_demo(conn: sqlite3.Connection, config_path: str | Path) -> dict:
    data = _load_yaml(config_path) or {}
    needs = data.get("needs") or []
    # Demo needs are clearly labeled and must work for any metro: create
    # placeholder sources for any referenced source_id that isn't configured
    # (e.g. a wizard-generated Austin setup). Existing real sources are kept.
    existing = {row["id"] for row in conn.execute("SELECT id FROM sources").fetchall()}
    placeholders: dict[str, dict] = {}
    for need in needs:
        if not isinstance(need, dict):
            continue
        source_id = str(need.get("source_id") or "").strip()
        if source_id and source_id not in existing and source_id not in placeholders:
            location = str(need.get("location_name") or source_id).strip()
            placeholders[source_id] = {
                "id": source_id,
                "name": f"[DEMO] {location}",
                "url": f"https://demo.invalid/{source_id}",
                "kind": "demo",
                "region": "Sample",
                "neighborhood": "Sample data",
                "enabled": False,
            }
    if placeholders:
        upsert_sources(conn, list(placeholders.values()))
    prepared = []
    for need in needs:
        item = dict(need)
        description = str(item.get("description") or "")
        if "[DEMO SEED]" not in description:
            item["description"] = f"[DEMO SEED] {description}".strip()
        prepared.append(item)
    return upsert_needs(conn, prepared)


# --------------------------------------------------------------------------- #
# Fetch command implementation
# --------------------------------------------------------------------------- #
def _select_sources(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    if args.source_id:
        rows = conn.execute("SELECT * FROM sources WHERE id = ?", (args.source_id,)).fetchall()
        if not rows:
            raise ValueError(f"Source '{args.source_id}' not found")
        return list(rows)
    if args.region:
        return list(
            conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 AND region = ? COLLATE NOCASE ORDER BY region, id",
                (args.region,),
            ).fetchall()
        )
    rows = list(conn.execute("SELECT * FROM sources WHERE enabled = 1 ORDER BY region, id").fetchall())
    if args.fixture and rows:
        # Fixture mode with no explicit selector: exercise the first enabled source.
        return rows[:1]
    return rows


def run_fetch(conn: sqlite3.Connection, args: argparse.Namespace) -> dict:
    if args.fixture and not Path(args.fixture).is_file():
        raise ValueError(f"Fixture file not found: {args.fixture}")
    sources = _select_sources(conn, args)
    changed_sources: list[dict] = []
    errors: list[dict] = []
    now = utc_now()

    for source in sources:
        try:
            if args.fixture:
                fixture_kind = "html" if source["kind"] in ("idealist", "eventbrite") else source["kind"]
                data = fetcher.fetch_fixture(
                    args.fixture, kind=fixture_kind, base_url=source["url"]
                )
            elif source["kind"] == "idealist":
                data = fetcher.fetch_idealist(region=source["region"], source_id=source["id"])
            elif source["kind"] == "eventbrite":
                data = fetcher.fetch_eventbrite(source["url"], source_id=source["id"])
            else:
                data = fetcher.fetch_remote(source["url"], kind=source["kind"])
        except Exception as exc:
            conn.execute(
                """
                UPDATE sources SET last_checked_at = ?, last_status = 'error', last_error = ?
                WHERE id = ?
                """,
                (now, str(exc)[:500], source["id"]),
            )
            errors.append({"id": source["id"], "error": str(exc)})
            continue

        cleaned_text = data["text"]
        content_hash = fetcher.sha256_text(cleaned_text)
        if source["last_content_hash"] == content_hash:
            conn.execute(
                """
                UPDATE sources SET last_checked_at = ?, last_status = 'unchanged', last_error = NULL
                WHERE id = ?
                """,
                (now, source["id"]),
            )
            continue

        excerpt = cleaned_text
        compressed = False
        if (os.environ.get("ENABLE_SCALEDOWN") or "").strip().lower() in ("1", "true", "yes"):
            excerpt, compressed = fetcher.compress_with_scaledown(cleaned_text)

        conn.execute(
            """
            UPDATE sources SET last_checked_at = ?, last_content_hash = ?,
                               last_status = 'ok', last_error = NULL
            WHERE id = ?
            """,
            (now, content_hash, source["id"]),
        )
        changed_entry = {
            "id": source["id"],
            "name": source["name"],
            "region": source["region"],
            "url": source["url"],
            "text_excerpt": excerpt[: fetcher.MAX_EXCERPT_CHARS],
            "compressed": compressed,
            "links": data.get("links", [])[:50],
        }
        if "needs" in data:
            # Structured feeds (Idealist) are already mapped to normalized needs.
            if getattr(args, "upsert_feed", False):
                feed_needs = data["needs"]
                up = upsert_needs(conn, feed_needs)
                inserted_set = set(up["inserted_ids"])
                new_summaries: list[dict] = []
                for need in feed_needs:
                    fp = compute_fingerprint(
                        str(need["source_id"]), str(need["title"]), need.get("deadline_iso")
                    )
                    row = conn.execute(
                        "SELECT id FROM needs WHERE fingerprint = ?", (fp,)
                    ).fetchone()
                    if row and int(row["id"]) in inserted_set:
                        new_summaries.append(
                            {
                                "need_id": int(row["id"]),
                                "title": need["title"],
                                "region": source["region"],
                                "urgency": need.get("urgency", "medium"),
                                "deadline_iso": need.get("deadline_iso"),
                                "location_name": need.get("location_name"),
                                "action_url": need.get("action_url"),
                                "source_id": source["id"],
                            }
                        )
                changed_entry["needs_upserted"] = {
                    "inserted": len(up["inserted_ids"]),
                    "updated": len(up["updated_ids"]),
                    "new_needs_total": len(new_summaries),
                    "new_needs": new_summaries[:10],
                }
                # Keep the agent-facing payload small (avoids model idle timeouts):
                # the full listing text/links are not needed once the feed is upserted.
                changed_entry["text_excerpt"] = (
                    f"Structured feed '{source['id']}': {len(feed_needs)} listings fetched; "
                    f"{len(up['inserted_ids'])} new, {len(up['updated_ids'])} updated."
                )
                changed_entry["links"] = []
            else:
                # Agent can pass these directly to upsert-needs without LLM extraction.
                changed_entry["needs"] = data["needs"]
        changed_sources.append(changed_entry)

    return {
        "sources_checked": len(sources),
        "changed_sources": changed_sources,
        "errors": errors,
    }


def _fallback_alert_item(need: dict) -> dict:
    """Deterministic what/when/requirements from DB fields (no ScaleDown)."""
    description = str(need.get("description") or "").strip()
    cause = description.splitlines()[0].strip() if description else ""
    if not cause:
        cause = str(need.get("title") or "").strip()
    if len(cause) > 140:
        cause = cause[:137].rstrip() + "..."
    when = str(need.get("deadline_iso") or "").strip() or str(need.get("hours_text") or "").strip() or "Ongoing / flexible"
    short_name = str(need.get("short_name") or "").strip() or fetcher.short_name_from_title(need.get("title", ""))
    return {
        "need_id": int(need["id"]),
        "cause": cause,
        "when": when,
        "requirements": "None listed",
        "short_name": short_name,
    }


def build_alert_text(
    needs: list[dict],
    items_by_id: dict[int, dict],
    board_url: str,
    total_new: int | None,
) -> str:
    regions = sorted({str(n.get("region") or "Bay Area") for n in needs})
    lines: list[str] = [f"🆕 {len(needs)} new need(s) · {' / '.join(regions)}", ""]
    for need in needs:
        need_id = int(need["id"])
        item = items_by_id.get(need_id) or _fallback_alert_item(need)
        org = str(need.get("source_name") or need.get("location_name") or "").strip()
        lines.append(f"#{need_id} · {org}")
        lines.append(f"  What: {item.get('cause', '')}")
        lines.append(f"  When: {item.get('when', '')}")
        lines.append(f"  Req:  {item.get('requirements', 'None listed')}")
        action_url = need.get("action_url") or board_url
        if action_url:
            lines.append(f"  🔗 {action_url}")
        lines.append(f'  ✅ Claim: reply "Claim #{need_id}"')
        lines.append("")
    if total_new is not None and total_new > len(needs):
        lines.append(f"…and {total_new - len(needs)} more on the board: {board_url or 'see Needs Board'}")
    elif board_url:
        lines.append(f"Board: {board_url}")
    return "\n".join(lines).strip()


# --------------------------------------------------------------------------- #
# argparse wiring
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toydrive_cli.py", description="ToyDrive Dispatch deterministic CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="Create schema and seed sources")
    p.add_argument("--seed-config", default=None)

    p = sub.add_parser("add-source", help="Add a source with SSRF validation")
    p.add_argument("--id", required=True, dest="source_id")
    p.add_argument("--name", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--kind", default="html")
    p.add_argument("--region", default="Bay Area")
    p.add_argument("--neighborhood", default=None)

    p = sub.add_parser("fetch", help="Fetch enabled sources and report changed pages")
    p.add_argument("--all", action="store_true", dest="fetch_all")
    p.add_argument("--source-id", default=None)
    p.add_argument("--region", default=None)
    p.add_argument("--fixture", default=None)
    p.add_argument(
        "--upsert-feed",
        action="store_true",
        dest="upsert_feed",
        help="Deterministically upsert structured feed needs (kind: idealist) in-place and return a compact summary instead of full needs arrays",
    )

    p = sub.add_parser("search-area", help="On-demand Idealist search for a place outside configured regions")
    p.add_argument("--place", required=True, help="Place to search, e.g. 'Los Angeles, CA' or 'LA'")
    p.add_argument("--radius-km", type=float, default=40.0, dest="radius_km")

    p = sub.add_parser("upsert-needs", help="Upsert normalized needs from stdin JSON")
    p.add_argument("--stdin-json", action="store_true", dest="stdin_json")

    p = sub.add_parser("query-needs", help="Query needs")
    p.add_argument("--status", default="open")
    p.add_argument("--region", default=None)
    p.add_argument("--urgency", default=None)
    p.add_argument("--category", default=None)
    p.add_argument("--search", default=None)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument(
        "--compact",
        action="store_true",
        help="Return summary fields only (small output; preferred for chat ranking)",
    )

    p = sub.add_parser("claim", help="Atomically claim a need")
    p.add_argument("--need-id", type=int, required=True)
    p.add_argument("--claimer", required=True)
    p.add_argument("--qty", type=int, default=1)
    p.add_argument(
        "--with-ics",
        action="store_true",
        dest="with_ics",
        help="Also generate the .ics calendar file in the same call (fallback)",
    )
    p.add_argument(
        "--with-calendar",
        action="store_true",
        dest="with_calendar",
        help="Also create the Google Calendar event (tentative) in the same call (preferred)",
    )

    p = sub.add_parser("mark-done", help="Mark a claim dropped off")
    p.add_argument("--claim-id", type=int, default=None)
    p.add_argument("--need-id", type=int, default=None, help="Resolve the latest active claim for this need")

    p = sub.add_parser(
        "mark-accepted",
        help="Mark a claim accepted by the org; regenerates a CONFIRMED .ics (optionally with a new slot time)",
    )
    p.add_argument("--claim-id", type=int, default=None)
    p.add_argument("--need-id", type=int, default=None, help="Resolve the latest active claim for this need")
    p.add_argument("--event-start", default=None, help="Confirmed slot start (ISO) if the org gave a specific time")
    p.add_argument("--duration-min", type=int, default=60)

    p = sub.add_parser("release-claim", help="Release a claim and reopen the need")
    p.add_argument("--claim-id", type=int, default=None)
    p.add_argument("--need-id", type=int, default=None, help="Resolve the latest active claim for this need")

    p = sub.add_parser("make-ics", help="Generate RFC 5545 .ics for a need")
    p.add_argument("--need-id", type=int, required=True)
    p.add_argument("--event-start", default=None)
    p.add_argument("--duration-min", type=int, default=60)

    p = sub.add_parser("create-draft", help="Create a pending_approval email draft")
    p.add_argument("--need-id", type=int, default=None)
    p.add_argument("--intended-org", required=True)
    p.add_argument("--intended-contact", default=None)
    p.add_argument("--subject", required=True)
    p.add_argument("--body", required=True)

    p = sub.add_parser("send-draft", help="Send draft to hard-coded TEST_RECIPIENT_EMAIL")
    p.add_argument("--draft-id", type=int, required=True)
    p.add_argument("--confirm", action="store_true")

    p = sub.add_parser("cancel-draft", help="Cancel a pending draft")
    p.add_argument("--draft-id", type=int, required=True)

    p = sub.add_parser("log-run", help="Append a run row")
    p.add_argument("--run-type", required=True)
    p.add_argument("--sources-checked", type=int, default=0)
    p.add_argument("--changed-sources", type=int, default=0)
    p.add_argument("--new-needs", type=int, default=0)
    p.add_argument("--status", default="ok")
    p.add_argument("--summary", default=None)

    p = sub.add_parser("log-security-event", help="Append a security_events row")
    p.add_argument("--event-type", required=True)
    p.add_argument("--detail", required=True)
    p.add_argument("--source-id", default=None)

    p = sub.add_parser(
        "format-alerts",
        help="Build a structured Telegram alert text for selected needs (what/when/requirements)",
    )
    p.add_argument("--need-ids", default=None, help="Comma-separated need ids (preferred)")
    p.add_argument("--top", type=int, default=5, help="Top N open needs when --need-ids omitted")
    p.add_argument("--status", default="open")
    p.add_argument("--region", default=None)
    p.add_argument("--urgency", default=None)
    p.add_argument("--category", default=None)
    p.add_argument("--total-new", type=int, default=None, help="Total new needs, for the '...and N more' line")

    p = sub.add_parser("seed-demo", help="Insert clearly-labeled curated demo needs")
    p.add_argument("--config", default=str(config_dir() / "config" / "demo_needs.yaml"))

    return parser


def dispatch(args: argparse.Namespace) -> dict:
    command = args.command
    if command == "init-db":
        conn = get_connection()
        try:
            return init_db(conn, args.seed_config)
        finally:
            close_connection(conn)
    if command == "fetch":
        conn = get_connection()
        try:
            return run_fetch(conn, args)
        finally:
            close_connection(conn)

    conn = get_connection()
    try:
        if command == "add-source":
            return add_source(
                conn,
                source_id=args.source_id,
                name=args.name,
                url=args.url,
                kind=args.kind,
                region=args.region,
                neighborhood=args.neighborhood,
            )
        if command == "search-area":
            return search_area(conn, place=args.place, radius_km=args.radius_km)
        if command == "upsert-needs":
            raw = sys.stdin.read() if args.stdin_json else ""
            if not raw.strip():
                raise ValueError("upsert-needs requires JSON on stdin with --stdin-json")
            payload = json.loads(raw)
            if isinstance(payload, dict) and "needs" in payload:
                payload = payload["needs"]
            return upsert_needs(conn, payload)
        if command == "query-needs":
            needs = query_needs(
                conn,
                status=args.status,
                region=args.region,
                urgency=args.urgency,
                category=args.category,
                search=args.search,
                limit=args.limit,
            )
            if getattr(args, "compact", False):
                compact_keys = (
                    "id", "title", "short_name", "category", "age_group", "urgency",
                    "location_name", "address", "deadline_iso", "region",
                    "source_name", "quantity_needed", "quantity_claimed", "status",
                )
                needs = [{k: n.get(k) for k in compact_keys} for n in needs]
            return {"needs": needs, "count": len(needs)}
        if command == "claim":
            result = claim_need(conn, need_id=args.need_id, claimer=args.claimer, qty=args.qty)
            if getattr(args, "with_calendar", False) or getattr(args, "with_ics", False):
                need = get_need_with_source(conn, args.need_id)
                # Preferred: live Google Calendar event (tentative slot block).
                result["google_calendar"] = sync_claim_calendar(
                    conn, claim_id=int(result["claim_id"]), need=need, status="tentative"
                )
                if getattr(args, "with_ics", False):
                    ics_file = make_ics_for_need(conn, need_id=args.need_id)
                    result.update(calendar_artifacts(args.need_id, ics_file))
                    # make_ics_for_need generates/persists short_name; re-read it.
                    need = get_need_with_source(conn, args.need_id)
                result["short_name"] = need.get("short_name")
                result["next_steps"] = [
                    "Send the confirmation via the message tool: if google_calendar.ok, include a URL button to google_calendar.html_link (View in Google Calendar) and NO .ics attachment; otherwise fall back to media=ics_zip_path plus ics_url. Always include Draft email / Org accepted / Release buttons",
                    "Schedule the one-shot follow-up reminder via the automations tool",
                ]
            return result
        if command == "mark-done":
            return mark_done(conn, claim_id=args.claim_id, need_id=args.need_id)
        if command == "mark-accepted":
            return mark_accepted(
                conn,
                claim_id=args.claim_id,
                need_id=args.need_id,
                event_start=args.event_start,
                duration_min=args.duration_min,
            )
        if command == "release-claim":
            return release_claim(conn, claim_id=args.claim_id, need_id=args.need_id)
        if command == "make-ics":
            path = make_ics_for_need(
                conn,
                need_id=args.need_id,
                event_start=args.event_start,
                duration_min=args.duration_min,
            )
            return {"ics_path": path, "need_id": args.need_id}
        if command == "create-draft":
            draft_id = create_draft(
                conn,
                need_id=args.need_id,
                intended_org=args.intended_org,
                intended_contact=args.intended_contact,
                subject=args.subject,
                body=args.body,
            )
            return {"draft_id": draft_id, "status": "pending_approval"}
        if command == "send-draft":
            return send_draft(conn, draft_id=args.draft_id, confirm=bool(args.confirm))
        if command == "cancel-draft":
            return cancel_draft(conn, draft_id=args.draft_id)
        if command == "log-run":
            run_id = log_run(
                conn,
                run_type=args.run_type,
                sources_checked=args.sources_checked,
                changed_sources=args.changed_sources,
                new_needs=args.new_needs,
                status=args.status,
                summary=args.summary,
            )
            return {"run_id": run_id}
        if command == "log-security-event":
            event_id = log_security_event(
                conn,
                event_type=args.event_type,
                detail=args.detail,
                source_id=args.source_id,
            )
            return {"event_id": event_id}
        if command == "format-alerts":
            if args.need_ids:
                ids = [int(x) for x in str(args.need_ids).split(",") if str(x).strip().isdigit()]
                needs = [get_need_with_source(conn, need_id) for need_id in ids]
            else:
                needs = query_needs(
                    conn,
                    status=args.status,
                    region=args.region,
                    urgency=args.urgency,
                    category=args.category,
                    limit=max(1, int(args.top)),
                )
            if not needs:
                return {"alert_text": "", "items": [], "needs_count": 0, "scaledown": False}
            scaledown_items = fetcher.format_alerts_with_scaledown(needs)
            used_scaledown = scaledown_items is not None
            items_by_id: dict[int, dict] = {}
            if scaledown_items:
                for item in scaledown_items:
                    items_by_id[int(item["need_id"])] = item
            # Fall back per-need for anything ScaleDown did not map.
            for need in needs:
                if int(need["id"]) not in items_by_id:
                    items_by_id[int(need["id"])] = _fallback_alert_item(need)
            # Persist meaningful short calendar names for later make-ics calls.
            for nid, item in items_by_id.items():
                sn = str(item.get("short_name") or "").strip()
                if sn:
                    conn.execute(
                        "UPDATE needs SET short_name = ?, updated_at = ? "
                        "WHERE id = ? AND (short_name IS NULL OR short_name = '')",
                        (sn, utc_now(), nid),
                    )
            board_url = (os.environ.get("PUBLIC_BOARD_URL") or "").strip()
            alert_text = build_alert_text(needs, items_by_id, board_url, args.total_new)
            return {
                "alert_text": alert_text,
                "items": [items_by_id[int(n["id"])] for n in needs],
                "needs_count": len(needs),
                "scaledown": used_scaledown,
            }
        if command == "seed-demo":
            return seed_demo(conn, args.config)
        raise ValueError(f"Unknown command: {command}")
    finally:
        close_connection(conn)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = dispatch(args)
        output = {"ok": True, **result}
        print(json.dumps(output, ensure_ascii=False, default=str))
        return 0
    except Exception as exc:  # deterministic JSON error contract
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
