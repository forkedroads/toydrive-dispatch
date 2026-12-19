"""Fetcher safety and extraction tests: SSRF, registry skip, HTML/RSS, ScaleDown."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from conftest import FIXTURE_CITYTEAM, SOURCES_YAML

import fetcher


# --------------------------------------------------------------------------- #
# SSRF protection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/drive",
        "http://localhost:8080/drive",
        "http://foo.localhost/drive",
        "http://127.0.0.1/drive",
        "http://127.8.9.10/drive",
        "http://10.0.0.1/drive",
        "http://169.254.169.254/latest/meta-data",
        "http://172.16.5.4/drive",
        "http://172.31.255.1/drive",
        "http://192.168.0.10/drive",
        "http://192.168.1.1/drive",
        "http://[::1]/drive",
        "http://[fe80::1]/drive",
        "ftp://example.com/drive",
        "file:///etc/passwd",
        "gopher://example.com/",
        "",
    ],
)
def test_validate_url_rejects_private_loopback_and_non_http(url):
    with pytest.raises(ValueError):
        fetcher.validate_url(url, resolve=False)


def test_validate_url_rejects_dns_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("10.1.2.3", 0))],
    )
    with pytest.raises(ValueError):
        fetcher.validate_url("https://sneaky.example.com/drive")


def test_validate_url_accepts_public_host(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )
    assert fetcher.validate_url("https://charity.example.org/drive") == "https://charity.example.org/drive"
    assert fetcher.validate_url("https://93.184.216.34/drive") == "https://93.184.216.34/drive"


def test_validate_url_allows_proxy_synthetic_dns_only_with_explicit_flag(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("198.18.0.2", 0))],
    )
    # Default host-side guard rejects benchmark/private range.
    with pytest.raises(ValueError):
        fetcher.validate_url("https://www.cityteam.org/drive")
    # Inside OpenShell (egress proxy enforces allowlist) synthetic DNS is accepted.
    monkeypatch.setenv("TOYDRIVE_TRUST_PROXY_DNS", "1")
    assert fetcher.validate_url("https://www.cityteam.org/drive") == "https://www.cityteam.org/drive"
    # Literal private/loopback IPs and localhost are still rejected.
    with pytest.raises(ValueError):
        fetcher.validate_url("http://127.0.0.1/drive")
    with pytest.raises(ValueError):
        fetcher.validate_url("http://localhost/drive")


def test_validate_url_rejects_redirect_to_private_host(monkeypatch):
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )
    # First hop validates as public; redirect target is loopback -> rejected.
    assert fetcher.validate_url("https://public.example.org/drive") is not None
    with pytest.raises(ValueError):
        fetcher.validate_url("http://127.0.0.1/internal")


# --------------------------------------------------------------------------- #
# Amazon / Target registry skip rule
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "url",
    [
        "https://www.amazon.com/registries/community/12345",
        "https://amazon.com/wishlist/abc",
        "https://a.co/d/xyz",
        "https://www.target.com/gift-registry/community/67890",
        "https://target.com/registry/123",
    ],
)
def test_registry_urls_are_never_fetched_directly(url):
    with pytest.raises(ValueError) as excinfo:
        fetcher.validate_url(url, resolve=False)
    assert "registry" in str(excinfo.value).lower() or "refusing" in str(excinfo.value).lower()


def test_registry_urls_preserved_as_clickable_action_links():
    raw = """
    <html><body>
      <p>Browse our wishlist: <a href="https://www.amazon.com/registries/community/12345">Amazon Wishlist</a></p>
      <p><a href="https://www.target.com/gift-registry/community/67890">Target Registry</a></p>
      <p><a href="/volunteer">Volunteer</a></p>
    </body></html>
    """
    _, links = fetcher.extract_html(raw, base_url="https://www.cityteam.org/holiday")
    assert "https://www.amazon.com/registries/community/12345" in links
    assert "https://www.target.com/gift-registry/community/67890" in links
    assert "https://www.cityteam.org/volunteer" in links


# --------------------------------------------------------------------------- #
# HTML / RSS extraction
# --------------------------------------------------------------------------- #
def test_beautifulsoup_extraction_on_sample_cityteam_fixture():
    raw = FIXTURE_CITYTEAM.read_text(encoding="utf-8")
    text, links = fetcher.extract_html(
        raw, base_url="https://www.cityteam.org/get-involved/sj-holiday-giving"
    )
    # Script and style content is stripped.
    assert "tracking script" not in text
    assert "window.analytics" not in text
    assert "display: none" not in text
    # Real page content is preserved.
    assert "CityTeam San Jose Holiday Giving 2026" in text
    assert "Unwrapped STEM kits and board games for teens" in text
    assert "1297 North 13th Street, San Jose, CA 95112" in text
    assert "December 22, 2026" in text
    assert "Saturday, December 19, 2026" in text
    # Links are absolutized and registry URLs preserved (not fetched here).
    assert "https://www.cityteam.org/volunteer/san-jose" in links
    assert "https://www.amazon.com/registries/community/12345" in links
    assert "https://www.target.com/gift-registry/community/67890" in links


def test_rss_extraction_uses_stdlib_item_parsing():
    xml = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <title>Bay Area Drives</title>
      <item>
        <title>Urgent toy drive Saturday</title>
        <link>https://example.org/drives/1</link>
        <description>&lt;p&gt;Collecting &lt;b&gt;unwrapped toys&lt;/b&gt; until Dec 21.&lt;/p&gt;</description>
        <pubDate>Fri, 18 Dec 2026 08:00:00 GMT</pubDate>
      </item>
    </channel></rss>
    """
    text, links = fetcher.extract_rss(xml, base_url="https://example.org/feed")
    assert "TITLE: Urgent toy drive Saturday" in text
    assert "Collecting unwrapped toys until Dec 21." in text
    assert "https://example.org/drives/1" in links


def test_content_hash_detects_changes():
    assert fetcher.sha256_text("abc") == fetcher.sha256_text("abc")
    assert fetcher.sha256_text("abc") != fetcher.sha256_text("abcd")


# --------------------------------------------------------------------------- #
# fetch CLI with fixture + change detection
# --------------------------------------------------------------------------- #
def test_fetch_fixture_reports_changed_then_unchanged(env, cli, tmp_path):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    _, first = cli(
        "fetch",
        "--source-id",
        "cityteam-sj",
        "--fixture",
        str(FIXTURE_CITYTEAM),
    )
    assert first["ok"] is True
    assert first["sources_checked"] == 1
    assert len(first["changed_sources"]) == 1
    changed = first["changed_sources"][0]
    assert changed["id"] == "cityteam-sj"
    assert changed["region"] == "South Bay"
    assert "Unwrapped STEM kits" in changed["text_excerpt"]
    assert changed["compressed"] is False
    assert len(changed["text_excerpt"]) <= 12000

    # Same fixture -> unchanged, empty changed_sources.
    _, second = cli(
        "fetch", "--source-id", "cityteam-sj", "--fixture", str(FIXTURE_CITYTEAM)
    )
    assert second["sources_checked"] == 1
    assert second["changed_sources"] == []

    # Modified fixture -> changed again.
    modified = tmp_path / "modified.html"
    modified.write_text(
        FIXTURE_CITYTEAM.read_text(encoding="utf-8").replace(
            "December 22, 2026", "December 23, 2026"
        ),
        encoding="utf-8",
    )
    _, third = cli("fetch", "--source-id", "cityteam-sj", "--fixture", str(modified))
    assert len(third["changed_sources"]) == 1
    assert "December 23, 2026" in third["changed_sources"][0]["text_excerpt"]


def test_fetch_fixture_without_selector_uses_first_enabled_source(env, cli):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    _, payload = cli("fetch", "--all", "--fixture", str(FIXTURE_CITYTEAM))
    assert payload["sources_checked"] == 1
    assert len(payload["changed_sources"]) == 1


def test_fetch_fixture_does_not_compress_when_scaledown_disabled(env, cli, monkeypatch, capsys):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    called = {"post": False}

    def fake_post(*args, **kwargs):
        called["post"] = True
        raise AssertionError("ScaleDown must not be called when disabled")

    monkeypatch.setattr(fetcher.httpx, "post", fake_post)
    import toydrive_cli as cli_mod

    rc = cli_mod.main(["fetch", "--source-id", "cityteam-sj", "--fixture", str(FIXTURE_CITYTEAM)])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload["ok"] is True
    assert payload["changed_sources"][0]["compressed"] is False
    assert called["post"] is False


# --------------------------------------------------------------------------- #
# Optional ScaleDown compression hook (mocked)
# --------------------------------------------------------------------------- #
class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_scaledown_compression_success(monkeypatch):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-test-key")
    monkeypatch.setenv("SCALEDOWN_API_URL", "https://api.scaledown.ai/v1/compress")
    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(url=url, json=json, headers=headers, timeout=timeout)
        return _FakeResponse(200, {"compressed_text": "COMPRESSED NEEDS SUMMARY"})

    monkeypatch.setattr(fetcher.httpx, "post", fake_post)
    text, compressed = fetcher.compress_with_scaledown("Long cleaned page text " * 50)
    assert compressed is True
    assert text == "COMPRESSED NEEDS SUMMARY"
    assert captured["url"] == "https://api.scaledown.ai/v1/compress"
    assert captured["headers"]["Authorization"] == "Bearer sd-test-key"
    assert captured["timeout"] == 10.0
    assert "holiday toy drive needs" in captured["json"]["query"].lower()
    assert "Long cleaned page text" in captured["json"]["text"]


def test_scaledown_timeout_falls_back_to_cleaned_excerpt(monkeypatch):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-test-key")

    def fake_post(*args, **kwargs):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(fetcher.httpx, "post", fake_post)
    original = "Original cleaned excerpt"
    text, compressed = fetcher.compress_with_scaledown(original)
    assert (text, compressed) == (original, False)


@pytest.mark.parametrize("status", [429, 500, 503])
def test_scaledown_non_200_falls_back(monkeypatch, status):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-test-key")
    monkeypatch.setattr(
        fetcher.httpx, "post", lambda *a, **k: _FakeResponse(status, {"error": "nope"})
    )
    original = "Original cleaned excerpt"
    assert fetcher.compress_with_scaledown(original) == (original, False)


def test_scaledown_requires_enable_flag_and_key(monkeypatch):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.delenv("SCALEDOWN_API_KEY", raising=False)
    monkeypatch.setattr(
        fetcher.httpx, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call"))
    )
    assert fetcher.compress_with_scaledown("text") == ("text", False)

    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-test-key")
    assert fetcher.compress_with_scaledown("text") == ("text", False)


def test_fetch_cli_marks_compressed_true_when_scaledown_succeeds(env, cli, monkeypatch, capsys):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-test-key")
    monkeypatch.setattr(
        fetcher.httpx,
        "post",
        lambda *a, **k: _FakeResponse(200, {"compressed_text": "SHORT COMPRESSED TEXT"}),
    )
    import toydrive_cli as cli_mod

    rc = cli_mod.main(["fetch", "--source-id", "cityteam-sj", "--fixture", str(FIXTURE_CITYTEAM)])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload["ok"] is True
    changed = payload["changed_sources"][0]
    assert changed["compressed"] is True
    assert changed["text_excerpt"] == "SHORT COMPRESSED TEXT"


# --------------------------------------------------------------------------- #
# Idealist live volunteer feed (public search index, JSON)
# --------------------------------------------------------------------------- #
class _IdealistResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def _idealist_hits():
    from datetime import datetime, timezone

    end_ts = int(datetime(2027, 1, 15, 7, 59, 59, tzinfo=timezone.utc).timestamp())
    start_ts = int(datetime(2027, 1, 10, 16, 0, 0, tzinfo=timezone.utc).timestamp())
    return [
        {
            "objectID": "oid-1",
            "name": "Weekend habitat restoration",
            "orgName": "Bay Area Parks",
            "city": "San Jose",
            "state": "CA",
            "locationType": "ONSITE",
            "actionText": "Help restore native habitat.",
            "description": "Plant native species and remove invasive weeds.",
            "url": {"en": "/en/volunteer-opportunity/oid-1-weekend-habitat-restoration"},
            "starts": start_ts,
            "ends": end_ts,
            "canBeDoneInADay": True,
        },
        {
            "objectID": "oid-2",
            "name": "Food pantry helper",
            "orgName": "Helping Hands",
            "city": "Santa Clara",
            "locationType": "ONSITE",
            "actionText": "Sort pantry donations.",
            "description": "Sort and box canned goods.",
            "url": "/en/volunteer-opportunity/oid-2-food-pantry-helper",
            "starts": None,
            "ends": None,
            "canBeDoneInADay": False,
        },
        {
            # Same title+org, different city -> title gets city suffix to keep fingerprints unique.
            "objectID": "oid-3",
            "name": "Food pantry helper",
            "orgName": "Helping Hands",
            "city": "Sunnyvale",
            "locationType": "HYBRID",
            "actionText": "Sort pantry donations.",
            "description": "Sort and box canned goods.",
            "url": {"en": "/en/volunteer-opportunity/oid-3-food-pantry-helper"},
            "canBeDoneInADay": False,
        },
        {
            # Duplicate objectID -> deduped.
            "objectID": "oid-1",
            "name": "Weekend habitat restoration duplicate",
            "orgName": "Bay Area Parks",
            "city": "San Jose",
            "url": {"en": "/en/volunteer-opportunity/oid-1"},
        },
        {"objectID": "oid-4", "orgName": "No title org"},  # missing name -> skipped
    ]


def test_map_idealist_hits_to_needs_maps_fields_and_dedupes():
    needs = fetcher.map_idealist_hits_to_needs(_idealist_hits(), source_id="idealist-south-bay")
    assert len(needs) == 3  # duplicate objectID + missing-name hit removed
    first = needs[0]
    assert first["source_id"] == "idealist-south-bay"
    assert first["title"] == "Weekend habitat restoration — Bay Area Parks"
    assert first["category"] == "volunteer_shift"
    assert first["urgency"] == "high"  # canBeDoneInADay
    assert first["location_name"] == "Bay Area Parks"
    assert first["address"] == "San Jose, CA"
    assert first["deadline_iso"] == "2027-01-14"  # PT date of UTC 2027-01-15 07:59
    assert "Starts 2027-01-10" in first["hours_text"]
    assert "onsite" in first["hours_text"]
    assert first["action_url"].startswith("https://www.idealist.org/en/volunteer-opportunity/oid-1")
    assert "Help restore native habitat." in first["description"]

    # Multi-location duplicates get city suffix; string url handled.
    second, third = needs[1], needs[2]
    assert second["title"] == "Food pantry helper — Helping Hands (Santa Clara)"
    assert third["title"] == "Food pantry helper — Helping Hands (Sunnyvale)"
    assert second["deadline_iso"] is None
    assert second["urgency"] == "medium"
    assert second["action_url"].startswith("https://www.idealist.org/en/volunteer-opportunity/oid-2")


def test_fetch_idealist_queries_public_index_and_returns_needs(monkeypatch):
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured.update(url=url, params=params, headers=headers, timeout=timeout)
        return _IdealistResponse(200, {"hits": _idealist_hits()})

    monkeypatch.setattr(fetcher.httpx, "get", fake_get)
    data = fetcher.fetch_idealist(region="South Bay", source_id="idealist-south-bay")
    assert captured["url"] == fetcher.IDEALIST_SEARCH_URL
    assert captured["headers"]["X-Algolia-Application-Id"] == fetcher.IDEALIST_APP_ID
    assert captured["headers"]["X-Algolia-API-Key"] == fetcher.IDEALIST_SEARCH_KEY
    assert captured["params"]["aroundLatLng"] == "37.3382,-121.8863"
    assert captured["params"]["aroundRadius"] == 30000
    assert "locationType:ONSITE" in captured["params"]["filters"]
    assert "state:CA" in captured["params"]["filters"]
    assert len(data["needs"]) == 3
    assert len(data["links"]) == 3
    assert "Weekend habitat restoration" in data["text"]


def _eventbrite_events():
    return [
        {
            "url": "https://www.eventbrite.com/e/holiday-toy-drive-tickets-111",
            "text": "Holiday Toy Drive\nBy\nCity Toys Org\nFollow\nSan Jose, CA\nMultiple dates\nOverview\nBring a new toy for local kids. Volunteers welcome.\nEvent Time:\n10:00 AM",
        },
        {
            "url": "https://www.eventbrite.com/e/foodbank-drop-off-tickets-222",
            "text": "FoodBank drop off\nBy\nFoodLifts\nFollow\nCupertino, CA\nOverview\nHelp unload produce for the food bank.\nLocation:\nCupertino, CA",
        },
        {  # duplicate ticket id -> dropped
            "url": "https://www.eventbrite.com/e/holiday-toy-drive-tickets-111",
            "text": "Holiday Toy Drive\nBy\nCity Toys Org\nSan Jose, CA\nOverview\nDuplicate listing.",
        },
        {  # no giving relevance -> dropped
            "url": "https://www.eventbrite.com/e/sunset-yacht-party-tickets-333",
            "text": "Sunset Yacht Party\nBy\nParty Co\nSan Francisco, CA\nOverview\nDance the night away on the bay.",
        },
        {  # noise title (conference) without strong giving title keyword -> dropped
            "url": "https://www.eventbrite.com/e/schools-conference-tickets-444",
            "text": "Inclusion Conference 2027\nBy\nSchools UK\nSan Francisco, CA\nOverview\nA community conference about holiday inclusion in schools.",
        },
        {  # noise word (party) but strong title keyword (toy drive) -> kept
            "url": "https://www.eventbrite.com/e/christmas-toy-drive-party-tickets-555",
            "text": "Christmas Toy Drive Party\nBy\nProvidence SF\nSan Francisco, CA\nOverview\nA night of giving: bring a toy for local kids.",
        },
    ]


def test_map_eventbrite_events_maps_filters_and_dedupes():
    needs = fetcher.map_eventbrite_events_to_needs(_eventbrite_events(), source_id="eventbrite-sj-charity")
    assert len(needs) == 3
    toy, food = needs[0], needs[1]
    assert needs[2]["title"] == "Christmas Toy Drive Party"
    assert needs[2]["category"] == "toy"
    assert toy["title"] == "Holiday Toy Drive"
    assert toy["category"] == "toy"
    assert toy["location_name"] == "City Toys Org"
    assert toy["address"] == "San Jose, CA"
    assert "Multiple dates" in toy["hours_text"]
    assert toy["action_url"].endswith("tickets-111")
    assert food["category"] == "food"
    assert food["address"] == "Cupertino, CA"


def test_fetch_eventbrite_parses_search_links_and_fetches_details(monkeypatch):
    search_html = """
    <html><body>
      <a href="/e/holiday-toy-drive-tickets-111?aff=x">Toy</a>
      <a href="https://www.eventbrite.co.uk/e/foodbank-drop-off-tickets-222">Food</a>
      <a href="/about">About</a>
    </body></html>
    """

    class _Resp:
        text = search_html
        url = "https://www.eventbrite.com/d/ca--san-jose/charity-and-causes/"

    monkeypatch.setattr(fetcher, "_get_with_ssrf_guard", lambda url: _Resp())
    details = {e["url"]: e for e in _eventbrite_events()}
    monkeypatch.setattr(
        fetcher, "fetch_remote", lambda url, kind="html", **k: {"text": details[url]["text"]}
    )
    data = fetcher.fetch_eventbrite("https://www.eventbrite.com/d/ca--san-jose/charity-and-causes/", source_id="eventbrite-sj-charity")
    assert len(data["needs"]) == 2
    # .co.uk detail links are normalized to www.eventbrite.com for policy/SSRF.
    assert all("www.eventbrite.com/e/" in n["action_url"] for n in data["needs"])
    assert "Holiday Toy Drive" in data["text"]


def test_fetch_idealist_unknown_region_and_non_200_errors(monkeypatch):
    with pytest.raises(ValueError):
        fetcher.fetch_idealist(region="Mars", source_id="idealist-x")
    monkeypatch.setattr(
        fetcher.httpx,
        "get",
        lambda *a, **k: _IdealistResponse(403, {"message": "invalid key"}),
    )
    with pytest.raises(RuntimeError) as excinfo:
        fetcher.fetch_idealist(region="South Bay", source_id="idealist-south-bay")
    assert "403" in str(excinfo.value)


def test_fetch_cli_idealist_returns_needs_then_unchanged_and_upserts(env, cli, monkeypatch, capsys):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    monkeypatch.setattr(
        fetcher.httpx,
        "get",
        lambda *a, **k: _IdealistResponse(200, {"hits": _idealist_hits()}),
    )
    import toydrive_cli as cli_mod

    rc = cli_mod.main(["fetch", "--source-id", "idealist-south-bay"])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload["ok"] is True
    assert payload["sources_checked"] == 1
    changed = payload["changed_sources"][0]
    assert changed["id"] == "idealist-south-bay"
    assert changed["region"] == "South Bay"
    assert len(changed["needs"]) == 3
    assert all(n["source_id"] == "idealist-south-bay" for n in changed["needs"])

    # Same hits -> unchanged (no duplicate work).
    rc = cli_mod.main(["fetch", "--source-id", "idealist-south-bay"])
    payload2 = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload2["changed_sources"] == []

    # Passing the provided needs straight to upsert-needs works and is idempotent.
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps(changed["needs"]))
    assert len(up["inserted_ids"]) == 3
    _, q = cli("query-needs", "--region", "South Bay", "--category", "volunteer_shift")
    assert len(q["needs"]) == 3
    assert all(n["region"] == "South Bay" for n in q["needs"])


def test_fetch_cli_upsert_feed_flag_auto_upserts_compact_summary(env, cli, monkeypatch, capsys):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    monkeypatch.setattr(
        fetcher.httpx,
        "get",
        lambda *a, **k: _IdealistResponse(200, {"hits": _idealist_hits()}),
    )
    import toydrive_cli as cli_mod

    rc = cli_mod.main(["fetch", "--source-id", "idealist-south-bay", "--upsert-feed"])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload["ok"] is True
    changed = payload["changed_sources"][0]
    # No giant needs array in the output; compact upsert summary instead.
    assert "needs" not in changed
    summary = changed["needs_upserted"]
    assert summary["inserted"] == 3
    assert summary["updated"] == 0
    assert summary["new_needs_total"] == 3
    assert len(summary["new_needs"]) == 3
    first = summary["new_needs"][0]
    assert first["need_id"] >= 1
    assert first["region"] == "South Bay"
    assert first["title"].startswith("Weekend habitat restoration")
    assert first["action_url"].startswith("https://www.idealist.org/")

    # Needs are already in the DB; re-fetching is unchanged and idempotent.
    _, q = cli("query-needs", "--region", "South Bay", "--category", "volunteer_shift")
    assert q["count"] == 3
    rc = cli_mod.main(["fetch", "--source-id", "idealist-south-bay", "--upsert-feed"])
    payload2 = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload2["changed_sources"] == []


# --------------------------------------------------------------------------- #
# ScaleDown structured alert formatting (format-alerts)
# --------------------------------------------------------------------------- #
class _SDChatResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _sd_need(id=1, title="Hot food distribution to unhoused", desc="Serve hot meals to unhoused neighbors every Saturday morning.\nBring closed-toe shoes."):
    return {
        "id": id, "title": title, "description": desc, "deadline_iso": "2026-12-20",
        "hours_text": "Sat 09:00-12:00", "address": "Milpitas, CA", "region": "South Bay",
        "urgency": "high", "category": "volunteer_shift", "source_name": "Zakat Foundation",
        "action_url": "https://www.idealist.org/en/volunteer-opportunity/x",
    }


def test_format_alerts_with_scaledown_success(monkeypatch):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-key")
    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(url=url, json=json, headers=headers)
        content = {
            "structured_result": {
                "listings": [
                    {
                        "need_id": "#1",
                        "cause": "Serve hot meals to unhoused neighbors.",
                        "when": "Sat 09:00-12:00",
                        "requirements": "Closed-toe shoes.",
                        "short_name": "Milpitas Hot Meals",
                    }
                ]
            }
        }
        return _SDChatResponse(
            {"choices": [{"message": {"content": json_mod.dumps(content)}}]}
        )

    import json as json_mod
    monkeypatch.setattr(fetcher.httpx, "post", fake_post)
    items = fetcher.format_alerts_with_scaledown([_sd_need()])
    assert items == [
        {
            "need_id": 1,
            "cause": "Serve hot meals to unhoused neighbors.",
            "when": "Sat 09:00-12:00",
            "requirements": "Closed-toe shoes.",
            "short_name": "Milpitas Hot Meals",
        }
    ]
    assert captured["url"] == "https://api.scaledown.ai/v1/chat/completions"
    assert captured["headers"]["x-api-key"] == "sd-key"
    assert captured["json"]["model"] == "extract"
    assert "listings" in captured["json"]["response_format"]["json_schema"]["schema"]["properties"]
    assert "Listing #1 (South Bay" in captured["json"]["messages"][0]["content"]


def test_format_alerts_with_scaledown_disabled_and_error(monkeypatch):
    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-key")
    assert fetcher.format_alerts_with_scaledown([_sd_need()]) is None
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setattr(
        fetcher.httpx, "post", lambda *a, **k: _SDChatResponse({}, status_code=500)
    )
    assert fetcher.format_alerts_with_scaledown([_sd_need()]) is None


def test_format_alerts_cli_builds_structured_alert(env, cli, monkeypatch, capsys):
    from conftest import DEMO_NEEDS_YAML

    cli("init-db", "--seed-config", str(SOURCES_YAML))
    _, up = cli("seed-demo", "--config", str(DEMO_NEEDS_YAML))
    need_id = up["inserted_ids"][1]  # shfb-urgent Saturday food-sorting shift
    monkeypatch.setenv("PUBLIC_BOARD_URL", "https://board.example.test")

    # Deterministic fallback (ScaleDown disabled).
    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    import toydrive_cli as cli_mod

    rc = cli_mod.main(["format-alerts", "--need-ids", str(need_id), "--total-new", "8"])
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload["ok"] is True
    assert payload["scaledown"] is False
    text = payload["alert_text"]
    assert "What:" in text and "When:" in text and "Req:" in text
    assert f"Claim #{need_id}" in text
    assert "https://board.example.test" in text
    assert "…and 7 more on the board" in text
    item = payload["items"][0]
    assert item["need_id"] == need_id
    assert item["when"] == "2026-12-20T09:00"

    # ScaleDown path with a mocked extract response.
    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-key")
    import json as json_mod

    content = {
        "structured_result": {
            "listings": [
                {
                    "need_id": f"#{need_id}",
                    "cause": "Sort and pack donated food for holiday distribution.",
                    "when": "Sat 09:00-12:00, Dec 20",
                    "requirements": "Closed-toe shoes; 14+ or accompanied by adult.",
                    "short_name": "Saturday Food Sorting",
                }
            ]
        }
    }
    monkeypatch.setattr(
        fetcher.httpx,
        "post",
        lambda *a, **k: _SDChatResponse(
            {"choices": [{"message": {"content": json_mod.dumps(content)}}]}
        ),
    )
    rc = cli_mod.main(["format-alerts", "--need-ids", str(need_id)])
    payload2 = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and payload2["ok"] is True
    assert payload2["scaledown"] is True
    assert "Sort and pack donated food" in payload2["alert_text"]
    assert "Closed-toe shoes" in payload2["alert_text"]
    assert payload2["items"][0]["when"] == "Sat 09:00-12:00, Dec 20"



def test_short_name_fallback_and_ics_uses_meaningful_calendar_name(env, cli, monkeypatch, capsys):
    cli("init-db", "--seed-config", str(SOURCES_YAML))
    need = {
        "source_id": "cityteam-sj",
        "title": "The Holiday Project — HOLIDAY PROJECT INC (Santa Rosa)",
        "category": "volunteer_shift",
        "urgency": "high",
        "description": "Spread good cheer to patients.",
        "deadline_iso": "2026-12-19",
        "quantity_needed": 1,
    }
    _, up = cli("upsert-needs", "--stdin-json", input_data=json.dumps([need]))
    need_id = up["inserted_ids"][0]
    assert fetcher.short_name_from_title(need["title"]) == "The Holiday Project"
    assert fetcher.slugify_short_name("The Holiday Project") == "the-holiday-project"

    # ScaleDown disabled -> deterministic fallback short name + meaningful filename.
    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    _, ics = cli("make-ics", "--need-id", str(need_id))
    path = Path(ics["ics_path"])
    assert path.name == "the-holiday-project.ics"
    raw = path.read_bytes().decode("utf-8")
    assert "SUMMARY:The Holiday Project" in raw
    unfolded = raw.replace("\r\n ", "")
    assert "Event: The Holiday Project — HOLIDAY PROJECT INC (Santa Rosa)" in unfolded

    # ScaleDown extract path -> short_name stored and used for SUMMARY + filename.
    import toydrive_cli as cli_mod

    monkeypatch.setenv("ENABLE_SCALEDOWN", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-key")
    need2 = {
        **need,
        "title": "Spread good cheer to patients in hospitals — Holiday Project Inc (Santa Rosa)",
    }
    _, up2 = cli("upsert-needs", "--stdin-json", input_data=json.dumps([need2]))
    need2_id = up2["inserted_ids"][0]
    monkeypatch.setattr(fetcher, "generate_short_name_with_scaledown", lambda n: "Holiday Cheer Santa Rosa")
    rc = cli_mod.main(["make-ics", "--need-id", str(need2_id)])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc == 0 and out["ok"] is True
    path2 = Path(out["ics_path"])
    assert path2.name == "holiday-cheer-santa-rosa.ics"
    assert "SUMMARY:Holiday Cheer Santa Rosa" in path2.read_bytes().decode("utf-8")
