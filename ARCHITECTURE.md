# ToyDrive Dispatch — System Architecture

# ToyDrive Dispatch isolates execution in NVIDIA OpenShell while keeping inference keys on the host

Every scrape, database mutation, calendar update, and email send routes through a deterministic JSON CLI inside a default-deny Landlock sandbox, guaranteeing zero real outreach to Bay Area nonprofits while staying controllable from Telegram, the OpenClaw Android app, and a mobile Needs Board.

| Metric | Detail |
| --- | --- |
| **4 layers** | Phone surfaces, host gateway, OpenShell sandbox, and allowlisted egress |
| **5 models** | Automatic fallback from Meta Ember 1.1 through free OpenRouter tiers to Gemini |
| **7 tables** | SQLite WAL store shared by `toydrive_cli.py` and FastAPI Needs Board |
| **0 live org emails** | `send_to_test_sink()` hard-codes `TEST_RECIPIENT_EMAIL` exclusively |

## Strict orthogonal boundaries separate untrusted scraping and SQLite writes from host LLM keys

```mermaid
flowchart TB
  subgraph YOU["Your Phone — Tailnet & HTTPS"]
    direction LR
    TG["Telegram Bot<br/>Alerts · Claim & Draft buttons"]
    APP["OpenClaw Android App<br/>Tailscale Serve · wss:// tailnet"]
    BOARD["Mobile Needs Board<br/>Private HTTPS · BOARD_PIN"]
  end

  subgraph GW["Gateway Host — Keys outside sandbox"]
    direction LR
    AGENT["OpenClaw Agent<br/>SOUL.md · toydrive · 3h cron & -24h"]
    MODELS["5-Tier Model Chain<br/>Ember → Nemotron → Gemini"]
    AGENT --- MODELS
  end

  subgraph SB["NVIDIA OpenShell Sandbox — Default-deny egress · Landlock · Policy v1"]
    direction LR
    CLI["Deterministic CLI (toydrive_cli.py)<br/>fetch · upsert · claim · calendar · draft<br/>fetcher · calendar_sync · ics · mailer"]
    DB[("SQLite DB (WAL)<br/>7 tables · FK ON<br/>/data RW mount")]
    WEB["Board Web Service<br/>web/app.py · FastAPI + HTMX<br/>Reads DB · writes via CLI"]
    CLI --- DB
    DB --- WEB
  end

  subgraph EXT["Allowlisted Egress — openshell/policy.yaml"]
    direction LR
    FEEDS["Discovery Feeds<br/>14 Bay Area nonprofits<br/>Idealist · Eventbrite (:443)"]
    SD["ScaleDown API<br/>Optional HTML shrink<br/>api.scaledown.ai:443"]
    GCAL["Google Calendar<br/>Service acct + .ics<br/>Tentative → confirmed"]
    SINK["Test Email Sink<br/>Brevo SMTP (:2525)<br/>TEST_RECIPIENT_EMAIL"]
  end

  TG --> AGENT
  APP --> AGENT
  BOARD --> WEB
  AGENT -->|"exec JSON tool calls"| CLI
  CLI --> FEEDS
  CLI --> SD
  CLI --> GCAL
  CLI --> SINK

  classDef core fill:#9f1239,color:#ffffff,stroke:#881337
  classDef data fill:#fef3c7,color:#292524,stroke:#b45309
  class AGENT,CLI core
  class DB data
```

*Implemented architecture of `forkedroads/toydrive-dispatch` as inspected on December 18, 2026. All untrusted HTML parsing and SQLite writes execute inside the OpenShell container while inference credentials stay on the gateway host.*

Render the diagram themed with [Pele](https://pele.run/) (Mermaid → themed SVG): paste the source into the [Pele Playground](https://pele.run/playground) and apply this Christmas palette (Santa red, pine green, gold on snow cream; dark deep-pine variant below it):

```css
.pele {
  --pele-bg: #fffaf0;
  --pele-fg: #292524;
  --pele-muted: #857f6b;
  --pele-line: #57534e;
  --pele-surface: #ffffff;
  --pele-surface-alt: #fdf0e3;
  --pele-border: #d9c9a8;
  --pele-accent: #c1272d;
  --pele-critical: #c1272d;
  --pele-series-1: #c1272d;
  --pele-series-2: #1e7d46;
  --pele-series-3: #d4a017;
  --pele-series-4: #7c2d12;
  --pele-radius: 10px;
}
```

```css
/* Dark — deep pine night */
.pele {
  --pele-bg: #0e2418;
  --pele-fg: #f7f3e8;
  --pele-fg-on-light: #292524;
  --pele-muted: #b8c4b2;
  --pele-line: #d9c9a8;
  --pele-surface: #163826;
  --pele-surface-alt: #1c4530;
  --pele-border: #2f6b45;
  --pele-accent: #e5484d;
  --pele-critical: #e5484d;
  --pele-series-1: #e5484d;
  --pele-series-2: #4ade80;
  --pele-series-3: #facc15;
  --pele-series-4: #f59e0b;
  --pele-radius: 10px;
}
```

## Three deterministic loops govern alerts, claims, and test-only outreach

OpenClaw never touches SQLite, nonprofit URLs, Google Calendar, or SMTP directly. Every action crosses a typed JSON CLI boundary so side effects remain auditable, repeatable, and constrained by the OpenShell network policy.

### 3-hour discovery and alert cycle

A scheduled OpenClaw cron invokes `toydrive_cli.py fetch` across 14 Bay Area nonprofit hosts, 5 Idealist Algolia feeds, and 4 Eventbrite feeds, optionally compressing HTML through ScaleDown before structured upsert into SQLite.

New high-urgency needs dispatch to Telegram with inline `claim:*` and `draft:*` buttons, respecting quiet hours from 21:00 to 08:00 `America/Los_Angeles`.

### Claiming and calendar sync

Tapping Claim in Telegram or posting to `/claims` on the FastAPI Needs Board writes a claim record and creates a tentative Google Calendar event via service account (with an RFC 5545 `.ics` download carrying a `-PT24H` alarm as fallback).

Accepting moves the event to confirmed and arms a 24-hour reminder; releasing deletes the calendar entry and reopens the need.

### Approval-gated email sink

Drafting an inquiry writes a pending row to `drafts` and returns a preview for explicit user approval. No background cron can trigger outbound email.

On approval, `mailer.send_to_test_sink()` accepts no recipient argument, hard-codes `To: TEST_RECIPIENT_EMAIL`, prepends `[TEST REDIRECT | Intended Org: <org>]`, and logs the transmission to `outbox`.

## Five-tier model routing stays on the gateway host

Configured in `openshell/openclaw-model-chain.example.json`, inference traffic never enters the sandbox. If the primary Meta endpoint throttles or errors, OpenClaw cascades automatically across free OpenRouter models before falling back to paid Gemini Flash.

| Tier | Model identifier | Provider & auth key | Operational role |
| --- | --- | --- | --- |
| Primary | `meta/muse-ember-1.1` | Meta Model API (`MODEL_API_KEY`) | Default reasoning, skill routing, and alert drafting via `api.meta.ai/v1` |
| Fallback 1 | `openrouter/nvidia/nemotron-3.5-lightning:free` | OpenRouter (`OPENROUTER_API_KEY`) | Zero-cost primary failover for structured JSON extraction and summaries |
| Fallback 2 | `openrouter/z-ai/glm-5.3:free` | OpenRouter (`OPENROUTER_API_KEY`) | Secondary free-tier overflow when Nemotron hits rate limits |
| Fallback 3 | `openrouter/deepseek/deepseek-v4.1-flash-1214` | OpenRouter (`OPENROUTER_API_KEY`) | Low-cost fast fallback when free pools are saturated |
| Fallback 4 | `google/gemini-3.8-flash` | Google AI (`GEMINI_API_KEY`) | Final high-reliability backstop for complex HTML parsing and tool calls |

## OpenShell policy enforces default-deny egress and Landlock mounts

Validated against OpenShell v0.1.12 (`openshell/policy.yaml`, schema v1), the sandbox denies all outbound sockets by default and restricts filesystem writes strictly to workspace and runtime directories.

| Boundary surface | Enforcement rule | Permitted endpoints or paths |
| --- | --- | --- |
| Filesystem (read-only) | Landlock `best_effort` | `/usr`, `/lib`, `/lib64`, `/bin`, `/sbin`, `/etc`, `/opt` |
| Filesystem (read-write) | Landlock `best_effort` | `/sandbox`, `/agent`, `/data`, `/tmp`, `/var/tmp`, `/home` |
| Nonprofit & discovery feeds | TCP 443 | 14 SF Bay Area nonprofit domains, Idealist Algolia, Eventbrite, OSM Nominatim, optional Reddit |
| Preprocessing & calendar | TCP 443 | `api.scaledown.ai`, `www.googleapis.com`, `oauth2.googleapis.com` |
| Test email relay | TCP 2525 | `smtp-relay.brevo.com` with `tls: skip` for STARTTLS relay compatibility |
| Messaging & inference | TCP 443 | `api.telegram.org`, `api.meta.ai`, `openrouter.ai`, `integrate.api.nvidia.com`, `generativelanguage.googleapis.com` |

> **Port alignment check before live demo**
>
> `openshell/policy.yaml` allowlists Brevo SMTP on port `2525` (`tls: skip`), whereas `mailer.py` currently defaults to `SMTP_PORT=587`. Set `SMTP_PORT=2525` in `.env` (or update the default in `mailer.py`) so OpenShell does not block test-sink sends during your end-to-end smoke test.

## Source

- [forkedroads/toydrive-dispatch — GitHub Repository](https://github.com/forkedroads/toydrive-dispatch) (`openshell/policy.yaml`, `openshell/openclaw-model-chain.example.json`, `skills/toydrive/toydrive_cli.py`, `web/app.py`, `db/schema.sql`)
