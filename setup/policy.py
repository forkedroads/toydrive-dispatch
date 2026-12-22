"""Generate a default-deny NVIDIA OpenShell policy for a personalized setup.

Only hosts the user actually needs are allowed: their local nonprofit source
pages, their chosen model endpoints, Telegram/Google Calendar if configured,
ScaleDown if enabled, and their configured SMTP relay. Feeds/geocoding hosts
are added only when the corresponding source kind is generated.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from setup.models import normalize_models

BINARIES_PY_CURL = [
    {"path": "/usr/bin/python3*"},
    {"path": "/usr/local/bin/python3*"},
    {"path": "/usr/bin/curl"},
    {"path": "/usr/local/bin/curl"},
]
BINARIES_PY_CURL_NODE = BINARIES_PY_CURL + [
    {"path": "/usr/bin/node"},
    {"path": "/usr/local/bin/node"},
]

FILESYSTEM_POLICY = {
    "include_workdir": True,
    "read_only": ["/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt"],
    "read_write": ["/sandbox", "/agent", "/data", "/tmp", "/var/tmp", "/home"],
}


def _endpoint(
    host: str,
    port: int = 443,
    *,
    access: str = "read-only",
    tls_skip: bool = False,
) -> dict[str, Any]:
    endpoint: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "protocol": "rest",
        "enforcement": "enforce",
        "access": access,
    }
    if tls_skip:
        endpoint["tls"] = "skip"
    return endpoint


def _url_host_port(url: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(str(url or ""))
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return host, int(port)
    except ValueError:
        return None


def generate_policy_dict(a: dict[str, Any], models: dict[str, Any] | None = None) -> dict[str, Any]:
    models = models or a.get("models") or normalize_models(a.get("models"), keys=a.get("keys") or {})
    keys = a.get("keys") or {}
    policies: dict[str, Any] = {}

    # --- Local nonprofit source pages the user added (read-only GET) ---------
    source_endpoints: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for extra in a.get("extra_sources") or []:
        hp = _url_host_port(extra.get("url", ""))
        if not hp or hp in seen:
            continue
        seen.add(hp)
        host, port = hp
        scheme = urlparse(extra.get("url", "")).scheme
        source_endpoints.append(_endpoint(host, port, access="read-only", tls_skip=(scheme == "http")))
    if source_endpoints:
        policies["nonprofit_sources"] = {
            "name": f"{a.get('metro') or 'Local'} nonprofit holiday sources (read-only GET)",
            "endpoints": source_endpoints,
            "binaries": BINARIES_PY_CURL,
        }

    # --- Messaging, calendar, and model inference ----------------------------
    msg_endpoints: list[dict[str, Any]] = []
    msg_seen: set[tuple[str, int, str]] = set()

    def _add_msg(host: str, port: int, access: str) -> None:
        marker = (host, int(port), access)
        if marker in msg_seen:
            return
        msg_seen.add(marker)
        msg_endpoints.append(_endpoint(host, port, access=access))

    if keys.get("telegram") or a.get("telegram_user_id"):
        _add_msg("api.telegram.org", 443, "full")
    for ep in models.get("inference_endpoints") or []:
        _add_msg(str(ep["host"]), int(ep.get("port") or 443), "read-write")
    calendar_configured = bool(
        a.get("google_calendar_id")
        or a.get("google_calendar_json_path")
        or a.get("google_calendar_json")
    )
    if calendar_configured:
        _add_msg("www.googleapis.com", 443, "full")
        _add_msg("oauth2.googleapis.com", 443, "full")
    if msg_endpoints:
        policies["messaging_and_inference"] = {
            "name": "Telegram, Google Calendar, and model inference",
            "endpoints": msg_endpoints,
            "binaries": BINARIES_PY_CURL_NODE,
        }

    # --- Optional ScaleDown compression --------------------------------------
    if keys.get("scaledown"):
        policies["optional_scaledown_compression"] = {
            "name": "ScaleDown Tier-1 preprocessing (only used when ENABLE_SCALEDOWN=true)",
            "endpoints": [_endpoint("api.scaledown.ai", 443, access="read-write")],
            "binaries": BINARIES_PY_CURL,
        }

    # --- Eventbrite discovery (only if cities configured) ---------------------
    if a.get("eventbrite_cities"):
        policies["eventbrite_discovery_feed"] = {
            "name": "Eventbrite city/category discovery pages + event details (read-only GET)",
            "endpoints": [_endpoint("www.eventbrite.com", 443, access="read-only")],
            "binaries": BINARIES_PY_CURL,
        }

    # --- OpenStreetMap geocoding (always useful for search-area) --------------
    policies["geocoding"] = {
        "name": "OpenStreetMap Nominatim geocoding for on-demand area search (read-only GET)",
        "endpoints": [_endpoint("nominatim.openstreetmap.org", 443, access="read-only")],
        "binaries": BINARIES_PY_CURL,
    }

    # --- Idealist public index (only if a region has coordinates) -------------
    has_coords = any(
        float(r.get("lat") or 0.0) != 0.0 or float(r.get("lng") or 0.0) != 0.0
        for r in (a.get("regions") or [])
    )
    if has_coords:
        policies["idealist_volunteer_feed"] = {
            "name": "Idealist public volunteer search index (read-only GET JSON)",
            "endpoints": [_endpoint("nsv3auess7-dsn.algolia.net", 443, access="read-only")],
            "binaries": BINARIES_PY_CURL,
        }

    # --- Single configured test SMTP relay ------------------------------------
    smtp_configured = bool(
        a.get("test_recipient_email") or keys.get("smtp_username") or keys.get("smtp_password")
    )
    if smtp_configured:
        smtp_host = str(a.get("smtp_host") or "smtp-relay.brevo.com").strip().lower()
        try:
            smtp_port = int(a.get("smtp_port") or 2525)
        except (TypeError, ValueError):
            smtp_port = 2525
        policies["test_smtp_relay"] = {
            "name": "Single configured test-only SMTP relay (never a nonprofit mail server)",
            "endpoints": [
                {
                    "host": smtp_host,
                    "port": smtp_port,
                    "tls": "skip",
                }
            ],
            "binaries": BINARIES_PY_CURL,
        }

    return {
        "version": 1,
        "filesystem_policy": FILESYSTEM_POLICY,
        "landlock": {"compatibility": "best_effort"},
        "network_policies": policies,
    }


def generate_policy(a: dict[str, Any], models: dict[str, Any] | None = None) -> str:
    try:
        import yaml
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("PyYAML is required to generate openshell/policy.yaml") from exc

    data = generate_policy_dict(a, models)
    header = (
        "# ToyDrive Dispatch — NVIDIA OpenShell sandbox policy (schema version 1)\n"
        "# Generated by the setup wizard; default-deny: only the endpoints below are reachable\n"
        f"# from the sandbox. Metro: {a.get('metro') or 'your area'}. "
        "Regenerate with ./setup.sh if sources/models/SMTP change.\n\n"
    )

    class _NoAliasDumper(yaml.SafeDumper):
        def ignore_aliases(self, data):  # noqa: ANN001 - yaml hook
            return True

    return header + yaml.dump(
        data, Dumper=_NoAliasDumper, sort_keys=False, allow_unicode=True
    )
