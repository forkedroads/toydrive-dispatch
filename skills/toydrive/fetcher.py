"""Page fetcher for ToyDrive Dispatch.

- SSRF protection: only http/https, rejects localhost and private/loopback/link-local
  address ranges (including after DNS resolution and on every redirect hop).
- Supports ``kind: html`` (BeautifulSoup cleaned text + outbound links) and
  ``kind: rss`` (stdlib ElementTree <item> parsing).
- Never fetches amazon.com / a.co / target.com registry URLs; those are preserved
  as clickable action links only.
- Optional ScaleDown compression hook with seamless fallback.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

USER_AGENT = (
    "ToyDriveDispatch/1.2 (local community holiday needs monitor; polite; "
    "+https://github.com/toydrive-dispatch)"
)


def _configured_timezone() -> str:
    return (os.environ.get("TOYDRIVE_TIMEZONE") or "").strip() or "America/Los_Angeles"


def _configured_area_label() -> str:
    return (os.environ.get("TOYDRIVE_METRO") or "").strip() or "your area"


def _configured_state() -> str:
    return (os.environ.get("TOYDRIVE_STATE") or "").strip() or "CA"
MAX_EXCERPT_CHARS = 12_000
MAX_REDIRECTS = 5
SCALEDOWN_QUERY = (
    "holiday toy drive needs, urgent items, volunteer shifts, drop-off addresses, "
    "hours, deadlines, and wishlist links"
)

BLOCKED_REGISTRY_HOSTS = ("amazon.com", "a.co", "target.com")


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def is_forbidden_ip(ip_value: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_value)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_url(url: str, *, resolve: bool = True, check_registry: bool = True) -> str:
    """Validate a URL for SSRF safety. Raises ValueError when unsafe."""
    if not url or not isinstance(url, str):
        raise ValueError("URL is required")
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Rejected non-HTTP(S) URL scheme: {scheme or '(none)'}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL is missing a hostname")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        raise ValueError(f"Rejected loopback hostname: {host}")
    if check_registry and _host_matches(host, BLOCKED_REGISTRY_HOSTS):
        raise ValueError(
            f"Refusing to fetch registry host directly: {host} "
            "(preserve registry URLs as action_url links only)"
        )

    # Literal IP address
    try:
        ipaddress.ip_address(host)
        if is_forbidden_ip(host):
            raise ValueError(f"Rejected private/loopback IP address: {host}")
        return url.strip()
    except ValueError as exc:
        if "Rejected" in str(exc):
            raise

    # Inside the NVIDIA OpenShell sandbox, DNS resolves allowlisted hostnames to
    # synthetic proxy addresses (198.18.0.0/15). OpenShell's default-deny egress
    # proxy enforces the real destination allowlist, so the host-side DNS check is
    # skipped only when explicitly running under that proxy.
    trust_proxy_dns = (os.environ.get("TOYDRIVE_TRUST_PROXY_DNS") or "").strip() == "1"
    if resolve and not trust_proxy_dns:
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve host {host}: {exc}") from exc
        for info in infos:
            addr = info[4][0]
            if is_forbidden_ip(addr):
                raise ValueError(
                    f"Rejected host {host}: resolves to private/loopback address {addr}"
                )
    return url.strip()


def _collapse_text(raw_text: str) -> str:
    lines: list[str] = []
    for line in raw_text.splitlines():
        cleaned = re.sub(r"[ \t\u00a0]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def extract_html(raw_html: str, base_url: str = "") -> tuple[str, list[str]]:
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()

    links: list[str] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href) if base_url else href
        if urlparse(absolute).scheme.lower() not in ("http", "https"):
            continue
        if absolute not in seen:
            seen.add(absolute)
            links.append(absolute)

    # Prefer the main content region to avoid nav/footer boilerplate crowding out
    # listings within the excerpt cap; fall back to the full body when <main> is
    # empty or JS-rendered.
    candidate = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"})
    candidate_text = ""
    if candidate is not None:
        candidate_text = _collapse_text(candidate.get_text(separator="\n"))
    if len(candidate_text) >= 200:
        text = candidate_text
    else:
        for tag in soup(["nav", "header", "footer", "aside"]):
            tag.decompose()
        root = soup.body or soup
        text = _collapse_text(root.get_text(separator="\n"))
    return text, links


def extract_rss(raw_xml: str, base_url: str = "") -> tuple[str, list[str]]:
    root = ET.fromstring(raw_xml)
    lines: list[str] = []
    links: list[str] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        description = (item.findtext("description") or "").strip()
        if description:
            description = BeautifulSoup(description, "html.parser").get_text(" ")
            description = re.sub(r"\s+", " ", description).strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        if title:
            lines.append(f"TITLE: {title}")
        if link:
            lines.append(f"LINK: {link}")
            absolute = urljoin(base_url, link) if base_url else link
            if urlparse(absolute).scheme.lower() in ("http", "https") and absolute not in links:
                links.append(absolute)
        if pub_date:
            lines.append(f"DATE: {pub_date}")
        if description:
            lines.append(f"SUMMARY: {description}")
        lines.append("")
    return "\n".join(lines).strip(), links


def extract_content(raw: str, kind: str, base_url: str = "") -> tuple[str, list[str]]:
    kind = (kind or "html").lower()
    if kind == "rss":
        return extract_rss(raw, base_url)
    return extract_html(raw, base_url)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _get_with_ssrf_guard(url: str, timeout: float = 15.0) -> httpx.Response:
    """GET with manual redirect handling, validating every hop against SSRF."""
    current = validate_url(url)
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    with httpx.Client(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for _ in range(MAX_REDIRECTS + 1):
            response = client.get(current)
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise RuntimeError(f"Redirect without Location header from {current}")
                current = validate_url(urljoin(current, location))
                continue
            response.raise_for_status()
            return response
    raise RuntimeError(f"Too many redirects fetching {url}")


def fetch_remote(url: str, kind: str = "html", timeout: float = 15.0) -> dict:
    response = _get_with_ssrf_guard(url, timeout=timeout)
    raw = response.text
    final_url = str(response.url)
    content_type = response.headers.get("content-type", "")
    effective_kind = kind
    if kind == "html" and "xml" in content_type.lower() and "html" not in content_type.lower():
        effective_kind = "rss"
    text, links = extract_content(raw, effective_kind, final_url)
    return {
        "text": text[:MAX_EXCERPT_CHARS],
        "links": links,
        "final_url": final_url,
        "status_code": response.status_code,
    }


def fetch_fixture(path: str | Path, kind: str = "html", base_url: str = "") -> dict:
    fixture_path = Path(path)
    raw = fixture_path.read_text(encoding="utf-8")
    text, links = extract_content(raw, kind, base_url)
    return {
        "text": text[:MAX_EXCERPT_CHARS],
        "links": links,
        "final_url": base_url or fixture_path.as_uri(),
        "status_code": 200,
    }


def _extract_compressed_text(payload: object) -> str | None:
    if isinstance(payload, str):
        return payload.strip() or None
    if not isinstance(payload, dict):
        return None
    for key in ("compressed_text", "compressed", "result", "text", "output", "summary", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            nested = _extract_compressed_text(value)
            if nested:
                return nested
    return None


# --------------------------------------------------------------------------- #
# Idealist live volunteer feed (public search index, JSON, no scraping)
# --------------------------------------------------------------------------- #
# VolunteerMatch has merged into Idealist; their search UI is powered by this
# public search-only Algolia index (app id + search-only key are embedded in
# Idealist's public pages). Used as a structured feed for frequent local
# volunteer opportunities. If the key ever rotates, re-extract it from
# https://www.idealist.org/en/volunteer.
IDEALIST_APP_ID = "NSV3AUESS7"
IDEALIST_SEARCH_KEY = "c2730ea10ab82787f2f3cc961e8c1e06"
IDEALIST_INDEX_NEWEST = "idealist7-production-action-opps-published-desc"
IDEALIST_SEARCH_URL = (
    f"https://{IDEALIST_APP_ID.lower()}-dsn.algolia.net/1/indexes/{IDEALIST_INDEX_NEWEST}"
)
# region -> (latitude, longitude, radius_meters). Fallback defaults for the
# original SF Bay Area deployment; the setup wizard generates
# config/regions.yaml for any metro, which takes precedence when present.
IDEALIST_REGION_QUERIES: dict[str, tuple[float, float, int]] = {
    "San Francisco": (37.7749, -122.4194, 15_000),
    "Peninsula": (37.5630, -122.3255, 25_000),
    "South Bay": (37.3382, -121.8863, 30_000),
    "East Bay": (37.8044, -122.2712, 28_000),
    "North Bay": (38.4404, -122.7141, 35_000),
}
IDEALIST_PAGE_SIZE = 100


def _regions_config_path() -> Path:
    # skills/toydrive/fetcher.py -> repo root is two parents up; the agent
    # workspace mirrors the same layout (/sandbox/config/regions.yaml).
    # TOYDRIVE_CONFIG_DIR points at an alternate wizard --out directory.
    override = (os.environ.get("TOYDRIVE_CONFIG_DIR") or "").strip()
    root = Path(override).expanduser() if override else Path(__file__).resolve().parents[2]
    return root / "config" / "regions.yaml"


def load_region_queries(path: str | Path | None = None) -> dict[str, tuple[float, float, int]]:
    """Region centers from config/regions.yaml, falling back to Bay Area defaults."""
    target = Path(path) if path else _regions_config_path()
    try:
        import yaml

        data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        regions = data.get("regions") or []
        out: dict[str, tuple[float, float, int]] = {}
        for r in regions:
            if not isinstance(r, dict) or not r.get("name"):
                continue
            out[str(r["name"])] = (
                float(r["lat"]),
                float(r["lng"]),
                int(r.get("radius_m") or 25_000),
            )
        return out or dict(IDEALIST_REGION_QUERIES)
    except Exception:
        return dict(IDEALIST_REGION_QUERIES)


def _idealist_url(hit: dict) -> str:
    raw = hit.get("url")
    path = ""
    if isinstance(raw, dict):
        path = raw.get("en") or raw.get("es") or next((v for v in raw.values() if isinstance(v, str)), "")
    elif isinstance(raw, str):
        path = raw
    if not path:
        path = f"/en/volunteer-opportunity/{hit.get('objectID', '')}"
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return "https://www.idealist.org" + path


def _idealist_deadline(ends: object) -> str | None:
    if not isinstance(ends, (int, float)) or ends <= 0:
        return None
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        dt = datetime.fromtimestamp(ends, tz=ZoneInfo(_configured_timezone()))
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return None


def map_idealist_hits_to_needs(hits: list[dict], *, source_id: str) -> list[dict]:
    """Deterministically map Idealist hits to normalized need objects."""
    # Dedupe by objectID and track multi-location duplicates (same title+org, different city).
    seen_ids: set[str] = set()
    cleaned: list[dict] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        oid = str(hit.get("objectID") or "")
        if oid and oid in seen_ids:
            continue
        if oid:
            seen_ids.add(oid)
        if not hit.get("name"):
            continue
        cleaned.append(hit)

    pair_counts: dict[tuple[str, str], int] = {}
    for hit in cleaned:
        key = (str(hit.get("name", "")).strip().lower(), str(hit.get("orgName") or "").strip().lower())
        pair_counts[key] = pair_counts.get(key, 0) + 1

    needs: list[dict] = []
    for hit in cleaned:
        name = str(hit.get("name", "")).strip()
        org = str(hit.get("orgName") or "Idealist organization").strip()
        city = str(hit.get("city") or "").strip()
        # Include the org in the title when not already present so generic titles
        # ("Donation Processing", "Volunteer") from different orgs don't collide on
        # the fingerprint (source_id + title + deadline).
        title = name if org.lower() in name.lower() else f"{name} — {org}"
        key = (name.lower(), org.lower())
        if pair_counts.get(key, 1) > 1 and city:
            title = f"{title} ({city})"

        action_text = str(hit.get("actionText") or "").strip()
        description = str(hit.get("description") or "").strip()
        if action_text and action_text.lower() not in description.lower():
            full_desc = f"{action_text}\n\n{description}".strip()
        else:
            full_desc = description or action_text or title
        if len(full_desc) > 4000:
            full_desc = full_desc[:3997].rstrip() + "..."

        starts = hit.get("starts")
        ends = hit.get("ends")
        deadline = _idealist_deadline(ends)
        schedule_bits: list[str] = []
        if isinstance(starts, (int, float)) and starts > 0:
            schedule_bits.append(f"Starts {_idealist_deadline(starts)}")
        if deadline:
            schedule_bits.append(f"Ends {deadline}")
        hours_text = "; ".join(schedule_bits) if schedule_bits else "See Idealist listing for schedule"
        location_type = str(hit.get("locationType") or "").strip()
        if location_type:
            hours_text += f" ({location_type.lower()})"

        needs.append(
            {
                "source_id": source_id,
                "title": title,
                "category": "volunteer_shift",
                "age_group": "all",
                "urgency": "high" if hit.get("canBeDoneInADay") else "medium",
                "description": full_desc,
                "location_name": org,
                "address": f"{city}, {_configured_state()}" if city else _configured_area_label(),
                "hours_text": hours_text,
                "deadline_iso": deadline,
                "contact_email": None,
                "contact_phone": None,
                "action_url": _idealist_url(hit),
                "quantity_needed": 1,
            }
        )
    return needs


def geocode_place(place: str) -> dict:
    """Geocode a place name via OpenStreetMap Nominatim (no API key)."""
    response = httpx.get(
        "https://nominatim.openstreetmap.org/search",
        params={"q": place, "format": "json", "limit": 1, "addressdetails": 1, "countrycodes": "us"},
        headers={"User-Agent": USER_AGENT},
        timeout=15.0,
    )
    response.raise_for_status()
    hits = response.json()
    if not hits:
        raise ValueError(f"Could not geocode place: {place}")
    hit = hits[0]
    address = hit.get("address") or {}
    iso = str(address.get("ISO3166-2-lvl4") or "")
    state_code = iso.split("-")[-1] if iso.startswith("US-") else ""
    city = address.get("city") or address.get("town") or address.get("village") or ""
    if not city:
        city = str(hit.get("display_name") or place).split(",")[0].strip()
    return {
        "lat": float(hit["lat"]),
        "lng": float(hit["lon"]),
        "city": city,
        "state_code": state_code,
        "state_name": str(address.get("state") or ""),
        "display_name": str(hit.get("display_name") or place),
    }


def fetch_idealist_at(
    lat: float, lng: float, radius_m: int, source_id: str, *, state_code: str | None = None
) -> dict:
    """Idealist feed around an arbitrary point (used for out-of-area search)."""
    filters = "country:US AND (locationType:ONSITE OR locationType:HYBRID)"
    if state_code:
        filters = f"country:US AND state:{state_code} AND (locationType:ONSITE OR locationType:HYBRID)"
    params = {
        "query": "",
        "hitsPerPage": IDEALIST_PAGE_SIZE,
        "filters": filters,
        "aroundLatLng": f"{lat},{lng}",
        "aroundRadius": int(radius_m),
    }
    headers = {
        "X-Algolia-Application-Id": IDEALIST_APP_ID,
        "X-Algolia-API-Key": IDEALIST_SEARCH_KEY,
        "Accept": "application/json",
    }
    response = httpx.get(IDEALIST_SEARCH_URL, params=params, headers=headers, timeout=15.0)
    if response.status_code != 200:
        raise RuntimeError(
            f"Idealist search index returned HTTP {response.status_code} "
            "(public search key may have rotated; re-extract from idealist.org/en/volunteer)"
        )
    hits = response.json().get("hits", [])
    needs = map_idealist_hits_to_needs(hits, source_id=source_id)

    summary_lines: list[str] = []
    links: list[str] = []
    for need in needs:
        summary_lines.append(
            f"{need['title']} | {need['location_name']} | {need['address']} | "
            f"{need['hours_text']} | {need['action_url']}"
        )
        links.append(need["action_url"])
    full_text = "\n".join(summary_lines)
    return {
        "text": full_text,
        "links": links,
        "needs": needs,
        "final_url": IDEALIST_SEARCH_URL,
        "status_code": 200,
    }


def _configured_state_code() -> str | None:
    try:
        import yaml

        data = yaml.safe_load(_regions_config_path().read_text(encoding="utf-8")) or {}
        state = str(data.get("state") or "").strip().upper()
        return state if len(state) == 2 else None
    except Exception:
        return None


def fetch_idealist(region: str, source_id: str) -> dict:
    """Fetch newest local ONSITE/HYBRID volunteer opportunities from Idealist's feed."""
    queries = load_region_queries()
    if region not in queries:
        raise ValueError(f"No Idealist region query configured for: {region}")
    lat, lng, radius = queries[region]
    return fetch_idealist_at(lat, lng, radius, source_id, state_code=_configured_state_code() or "CA")


# --------------------------------------------------------------------------- #
# Eventbrite discovery feed (public search pages, HTML, no API key)
# --------------------------------------------------------------------------- #
# Eventbrite removed public search from its official API in 2019, but its
# city/category discovery pages (e.g. /d/ca--san-jose/charity-and-causes/)
# server-render real event links. We parse those links, fetch each event
# detail page with the same SSRF guard, and deterministically map them to
# needs (mirroring the Idealist structured feed). Only events whose title
# or description signals giving/volunteering relevance are kept, so
# generic parties/conferences that share a category page are dropped.
EVENTBRITE_MAX_EVENTS = 12
EVENTBRITE_RELEVANCE = (
    "toy", "food", "volunteer", "donat", "giveaway", "giving", "charity",
    "foodbank", "food bank", "meal", "pantry", "drive", "community",
    "fundrais", "benefit", "holiday", "christmas", "neighbors", "rescue",
)
# Titles that signal a generic event, not a giving opportunity. Such an
# event is kept only when its own title also carries a strong giving
# keyword (so "Christmas Toy Drive Party" survives, an NYE cruise doesn't).
EVENTBRITE_TITLE_NOISE = (
    "conference", "cruise", "new year's", "new years", "gala", "summit",
    "seminar", "workshop", "training", "party", "festival", "concert", " night",
)
# Dropped regardless of other keywords (entertainment/commercial, not giving).
EVENTBRITE_TITLE_HARD_NOISE = ("haunted", "networking", "bazaar")
# Detail pages sometimes lead with a price/status banner instead of the title.
EVENTBRITE_GENERIC_TITLES = {"free event", "ticket sales have ended", "sales have ended", "sold out"}
EVENTBRITE_TITLE_STRONG = (
    "toy", "foodbank", "food bank", "pantry", "volunteer", "giveaway",
    "donat", "drive", "charity", "meal", "rescue",
)


def _eventbrite_category(title: str, description: str) -> str:
    blob = f"{title} {description}".lower()
    if "toy" in blob:
        return "toy"
    if any(k in blob for k in ("foodbank", "food bank", "food rescue", "meal", "pantry", "farmers market")):
        return "food"
    if "volunteer" in blob:
        return "volunteer_shift"
    return "essentials"


def _parse_eventbrite_detail(detail_text: str) -> dict:
    lines = [l.strip() for l in str(detail_text or "").splitlines() if l.strip()]
    org = None
    for i, line in enumerate(lines):
        if line == "By" and i + 1 < len(lines):
            org = lines[i + 1]
            break
    city_match = re.search(r"([A-Z][A-Za-z .'-]+,\s*CA)\b", detail_text or "")
    description = ""
    if "Overview" in lines:
        start = lines.index("Overview") + 1
        chunk: list[str] = []
        for line in lines[start:]:
            if line in ("Event Time:", "Location:", "Read more", "Good to know"):
                break
            chunk.append(line)
        description = " ".join(chunk)[:1200]
    if not description:
        description = " ".join(lines[1:6])[:600]
    hours = "Multiple dates — see Eventbrite listing" if "Multiple dates" in (detail_text or "") else "See Eventbrite listing for date/time"
    return {"org": org, "city": city_match.group(1) if city_match else None, "description": description, "hours": hours}


def _eventbrite_slug_title(url: str) -> str:
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"-tickets-\d+$", "", slug)
    return " ".join(w.capitalize() for w in slug.split("-") if w) or slug


def map_eventbrite_events_to_needs(events: list[dict], *, source_id: str) -> list[dict]:
    """Deterministically map Eventbrite events ({title, url, text}) to needs."""
    needs: list[dict] = []
    seen: set[str] = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        url = str(ev.get("url") or "").strip()
        text = str(ev.get("text") or "")
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        title = (lines[0] if lines else str(ev.get("title") or "")).strip()
        if title.lower() in EVENTBRITE_GENERIC_TITLES:
            title = _eventbrite_slug_title(url)
        if not title or not url:
            continue
        m = re.search(r"tickets-(\d+)", url)
        key = m.group(1) if m else url
        if key in seen:
            continue
        seen.add(key)
        detail = _parse_eventbrite_detail(text)
        description = detail["description"] or title
        blob = f"{title} {description}".lower()
        if not any(k in blob for k in EVENTBRITE_RELEVANCE):
            continue
        title_l = title.lower()
        if any(n in title_l for n in EVENTBRITE_TITLE_HARD_NOISE):
            continue
        if any(n in title_l for n in EVENTBRITE_TITLE_NOISE) and not any(
            s in title_l for s in EVENTBRITE_TITLE_STRONG
        ):
            continue
        needs.append(
            {
                "source_id": source_id,
                "title": title,
                "category": _eventbrite_category(title, description),
                "age_group": "all",
                "urgency": "high" if "urgent" in blob else "medium",
                "description": description,
                "location_name": detail["org"] or "Eventbrite organizer",
                "address": detail["city"] or _configured_area_label(),
                "hours_text": detail["hours"],
                "deadline_iso": None,
                "contact_email": None,
                "contact_phone": None,
                "action_url": url,
                "quantity_needed": 1,
            }
        )
    return needs


def _eventbrite_event_urls(search_html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(search_html, "html.parser")
    urls: list[str] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if "/e/" not in href or "tickets-" not in href:
            continue
        absolute = urljoin(base_url, href).split("?")[0]
        parsed = urlparse(absolute)
        if "eventbrite." not in (parsed.hostname or ""):
            continue
        absolute = parsed._replace(netloc="www.eventbrite.com").geturl()
        m = re.search(r"tickets-(\d+)", absolute)
        key = m.group(1) if m else absolute
        if key in seen:
            continue
        seen.add(key)
        urls.append(absolute)
    return urls


def fetch_eventbrite(search_url: str, source_id: str, *, limit: int = EVENTBRITE_MAX_EVENTS) -> dict:
    """Fetch an Eventbrite city/category discovery page as a structured feed."""
    response = _get_with_ssrf_guard(search_url)
    event_urls = _eventbrite_event_urls(response.text, str(response.url))[: max(1, int(limit))]
    events: list[dict] = []
    for url in event_urls:
        try:
            data = fetch_remote(url, "html")
        except Exception:
            continue
        events.append({"url": url, "text": data["text"]})
    needs = map_eventbrite_events_to_needs(events, source_id=source_id)
    summary_lines = [
        f"{n['title']} | {n['location_name']} | {n['address']} | {n['action_url']}" for n in needs
    ]
    return {
        "text": "\n".join(summary_lines),
        "links": [n["action_url"] for n in needs],
        "needs": needs,
        "final_url": str(response.url),
        "status_code": 200,
    }


# --------------------------------------------------------------------------- #
# ScaleDown structured alert formatting (extract model)
# --------------------------------------------------------------------------- #
def _scaledown_enabled() -> bool:
    if (os.environ.get("ENABLE_SCALEDOWN") or "").strip().lower() not in ("1", "true", "yes"):
        return False
    return bool((os.environ.get("SCALEDOWN_API_KEY") or "").strip())


ALERT_EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "listings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "need_id": {
                        "type": "string",
                        "description": "the listing id like #521 stated at the start of the listing",
                    },
                    "cause": {
                        "type": "string",
                        "description": "one short sentence: what the volunteer will do and the cause it supports",
                    },
                    "when": {
                        "type": "string",
                        "description": "when it happens: dates, times, schedule, or 'Ongoing / flexible' if not specified",
                    },
                    "requirements": {
                        "type": "string",
                        "description": "required skills, minimum age, training, background check, or time commitment; 'None listed' if none",
                    },
                    "short_name": {
                        "type": "string",
                        "description": "short 2-5 word Title Case calendar event name for this need, e.g. 'Holiday Project Santa Rosa' or 'Winter Bike Camp'; no punctuation or quotes",
                    },
                },
            },
        }
    },
}


def short_name_from_title(title: str) -> str:
    """Deterministic meaningful short name fallback from a need title."""
    name = str(title or "").strip()
    if " — " in name:
        name = name.split(" — ", 1)[0].strip()
    # Drop trailing parenthetical, e.g. "(ages 12-16)" / "(Santa Rosa)"
    if name.endswith(")") and "(" in name:
        name = name[: name.rfind("(")].strip()
    words = name.split()
    if len(words) > 6:
        name = " ".join(words[:6])
    name = re.sub(r"[\"'`]+", "", name).strip(" -–—:;,.")
    return name or str(title or "Volunteer opportunity").strip()[:40]


def slugify_short_name(name: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "toydrive-need"


def generate_short_name_with_scaledown(need: dict) -> str | None:
    """Ask ScaleDown extract for a short meaningful calendar name for one need."""
    if not _scaledown_enabled():
        return None
    api_key = (os.environ.get("SCALEDOWN_API_KEY") or "").strip()
    schema = {
        "type": "object",
        "properties": {
            "short_name": {
                "type": "string",
                "description": "short 2-5 word Title Case calendar event name for this need, e.g. 'Holiday Project Santa Rosa' or 'Winter Bike Camp'; no punctuation or quotes",
            }
        },
    }
    body = {
        "model": "extract",
        "messages": [{"role": "user", "content": _alert_input_text(need)}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "short_name", "schema": schema},
        },
    }
    try:
        response = httpx.post(
            "https://api.scaledown.ai/v1/chat/completions",
            json=body,
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            timeout=20.0,
        )
        if response.status_code != 200:
            return None
        content = json.loads(response.json()["choices"][0]["message"]["content"])
        name = str((content.get("structured_result") or {}).get("short_name") or "").strip()
        if not name:
            # Scalar-only extract requests return matches in ``entities``.
            for entity in content.get("entities") or []:
                if isinstance(entity, dict) and entity.get("type") == "short_name":
                    candidate = str(entity.get("text") or "").strip()
                    if candidate:
                        name = candidate
                        break
        return name[:80] or None
    except Exception:
        return None


def _alert_input_text(need: dict) -> str:
    deadline = need.get("deadline_iso") or "none listed"
    schedule = need.get("hours_text") or "not specified"
    return (
        f"Listing #{need['id']} ({need.get('region', 'Bay Area')}, "
        f"{need.get('urgency', 'medium')} urgency, {need.get('category', 'volunteer_shift')})\n"
        f"Title: {need.get('title', '')}\n"
        f"Organization: {need.get('source_name') or need.get('location_name') or ''}\n"
        f"Location: {need.get('address') or 'not specified'}\n"
        f"Deadline: {deadline}\n"
        f"Schedule: {schedule}\n"
        f"Description: {(need.get('description') or '')[:1500]}"
    )


def format_alerts_with_scaledown(needs: list[dict]) -> list[dict] | None:
    """Return [{need_id, cause, when, requirements}, ...] via ScaleDown extract, or None on failure."""
    if not _scaledown_enabled() or not needs:
        return None
    api_key = (os.environ.get("SCALEDOWN_API_KEY") or "").strip()
    body = {
        "model": "extract",
        "messages": [
            {"role": "user", "content": "\n\n".join(_alert_input_text(n) for n in needs)}
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "volunteer_alert", "schema": ALERT_EXTRACT_SCHEMA},
        },
    }
    try:
        response = httpx.post(
            "https://api.scaledown.ai/v1/chat/completions",
            json=body,
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            timeout=20.0,
        )
        if response.status_code != 200:
            return None
        content = json.loads(response.json()["choices"][0]["message"]["content"])
        listings = (content.get("structured_result") or {}).get("listings") or []
        parsed: list[dict] = []
        for item in listings:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("need_id") or "").lstrip("#").strip()
            if not raw_id.isdigit():
                continue
            parsed.append(
                {
                    "need_id": int(raw_id),
                    "cause": str(item.get("cause") or "").strip(),
                    "when": str(item.get("when") or "").strip(),
                    "requirements": str(item.get("requirements") or "None listed").strip(),
                    "short_name": str(item.get("short_name") or "").strip(),
                }
            )
        return parsed or None
    except Exception:
        return None


def compress_with_scaledown(text: str) -> tuple[str, bool]:
    """Optionally compress changed page text via ScaleDown.

    Returns ``(text, compressed)``. Falls back seamlessly to the input text with
    ``compressed=False`` when disabled, unconfigured, timed out, or non-200.
    """
    if (os.environ.get("ENABLE_SCALEDOWN") or "").strip().lower() not in ("1", "true", "yes"):
        return text, False
    api_key = (os.environ.get("SCALEDOWN_API_KEY") or "").strip()
    if not api_key:
        return text, False
    api_url = (os.environ.get("SCALEDOWN_API_URL") or "https://api.scaledown.ai/v1/compress").strip()
    try:
        response = httpx.post(
            api_url,
            json={"text": text, "query": SCALEDOWN_QUERY, "compression_query": SCALEDOWN_QUERY},
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=10.0,
        )
        if response.status_code != 200:
            return text, False
        compressed = _extract_compressed_text(response.json())
        if not compressed:
            return text, False
        return compressed[:MAX_EXCERPT_CHARS], True
    except Exception:
        return text, False
