

## What it does

ToyDrive Dispatch helps one person (or a small family/group) actually follow
through on holiday giving in their own metro area — instead of intending to
volunteer, forgetting, and missing the deadline.

Every 3 hours it checks local toy drives, food pantries, and volunteer
shifts for you. When something new matches your areas, interests, and
availability, it pings you on Telegram (or in the OpenClaw phone app) with
a tidy summary and one-tap buttons. From that message you can:

- **Claim it** — and the slot is immediately blocked on your Google
  Calendar as a tentative event, so you can't double-book yourself.
- **Ask for a draft email** — written in *your* voice, previewed for your
  approval, and (for safety) delivered only to your own test inbox, never
  to a real nonprofit.
- **Confirm when the org replies** — one tap flips your calendar event to
  confirmed; release the claim and the event is deleted.

It solves the "I meant to help but life happened" problem: finding,
deciding, scheduling, and following up collapse into a few phone taps.
It is built for a non-technical end user, but the setup wizard
(`./setup.sh`) lets any developer generate the same system for their own
city, personality, and tokens.

## How it works

OpenClaw is the always-on agent at the center. On an InstaBox VM, the
OpenClaw Gateway (loopback-only, exposed to my phone only via Tailscale
Serve) runs:

- A `toydrive` **skill** (`SKILL.md` + a Santa `SOUL.md`) that defines the
  whole interaction: cron fetch → structured alert with Claim buttons →
  claim/calendar → draft preview/approval → accepted/dropped-off/release.
- A **deterministic Python CLI** that owns every database write, fetch,
  calendar call, and email send. The model never touches SQLite, SMTP, or
  the Calendar API directly — it only invokes CLI subcommands, so behavior
  is testable (102 automated tests) and identical no matter which model
  is steering.
- **Structured feeds** (Idealist volunteer index, Eventbrite discovery)
  mapped to needs by code — no LLM guessing — plus agent extraction for
  seasonal nonprofit pages, with ScaleDown compressing/extracting to keep
  token use tiny. An on-demand `search-area` command geocodes any US city
  and fetches its feed live, so the bot is not limited to preconfigured
  regions.
- A **cheap model chain** with graceful fallbacks: Meta Muse Ember 1.1
  (direct, ~$0.001/turn) → OpenRouter free models → DeepSeek V4.1 Flash →
  Gemini (emergency). Free models rate-limit and fail in interesting
  ways; the chain absorbs it.
- A mobile **needs board** (FastAPI/HTMX/SQLite) published as a private
  token link, with volunteer shifts hidden by default so donation needs
  aren't drowned out.

**Try it:** the board link and PIN are below in Setup. To run your own:
clone the repo, create a venv, run `./setup.sh` (questionnaire: your
name, metro, personality, tokens), then `./try-local.sh` for a local
board — or follow the README for the full InstaBox/OpenClaw deployment.

## Demo

<!-- USER: replace with your recorded video link. Shot list: DEMO_SHOT_LIST.md -->
[Demo video — ~2 minutes, recorded on the live sandbox deployment]

The video walks the real workflow end-to-end on the deployed VM (live
data, no mock UI): a Telegram alert arriving with Claim buttons; claiming
a need and watching the tentative event appear in Google Calendar;
drafting an inquiry email, approving it, and finding it in the test
inbox; tapping "Org accepted" and seeing the calendar event flip to
confirmed; asking the OpenClaw Android app (over Tailscale) what's urgent
nearby; and the Security Log showing a poisoned test page being blocked.
Releasing a claim deletes the calendar event, which the video also shows.

## Track

**All I Want for Clawmas** — this is a holiday-wish project at its core:
one person's wish to give more and miss less, granted by a little
workshop of agents watching every toy drive, pantry, and volunteer board
in town. The Santa personality (`SOUL.md`: "Local Santa," warm, cheerful,
funny in short bursts) isn't a skin — the whole interaction model
(checking the list twice, claiming a slot, following up before the
deadline) is built around how a person experiences the giving season,
and it generalizes: the wizard lets anyone pick their metro and even a
non-Santa personality if they prefer. If Clawmas is about agents making
the holidays warmer and less chaotic, this is that, with receipts
(calendar events) to prove follow-through happened.

## North Pole Security: NVIDIA OpenShell Award

Yes — entering. All OpenClaw skill execution runs inside NVIDIA
OpenShell with a default-deny policy (`openshell/policy.yaml`): nonprofit
sources are read-only, and the only other reachable endpoints are the
named feeds (Idealist/Eventbrite), geocoding, Telegram, the model
providers, ScaleDown, Google Calendar, and the single test-SMTP host.
Credentials live on the gateway host, outside the sandbox; scraped
contacts are display-only in code, and the mailer physically cannot
address a real nonprofit (it accepts no recipient parameter).

The demo video shows OpenShell doing real work *and* blocking work: the
agent fetches live sources and creates calendar events from inside the
sandbox, while a poisoned fixture page carrying injected instructions is
blocked and surfaced on the board's Security Log as
`prompt_injection_detected` + `openshell_egress_blocked`. Two more
moments from development, both caught *because* the boundary existed:
an over-broad REST access level rejected calendar DELETE calls (403)
until the Google endpoints were set to `access: full`, and stale
pre-policy sandbox containers had to be identified and recreated before
a new policy took effect.

### OpenShell feedback

**What worked particularly well:**
Default-deny with a single readable policy file is the right default for
an agent that ingests untrusted web pages — the allowlist *is* the
security review, and Security Log evidence (what was blocked, when, for
which source) made the safety story demonstrable instead of aspirational.
Mirror mode (workspace synced in/out) kept the shared SQLite board
coherent between sandboxed agent and unsandboxed web service, and
sandbox recreation gave us a clean recovery lever.

**Where we hit friction / what we'd like improved:**
(1) REST `access: read-write` silently excludes DELETE, surfacing as a
generic 403 from the upstream API — the policy docs or `sandbox explain`
could name the method matrix per access level. (2) After rebuilding the
workload image or editing the policy, already-created session sandboxes
keep running the old image with no staleness signal; a "sandbox built
from image digest X / policy hash Y" indicator (or auto-recreate on
change) would have saved real debugging time. (3) Sandbox DNS resolving
allowlisted hosts to synthetic proxy IPs required an explicit trust flag
in our own SSRF guard — worth documenting as a pattern for anyone doing
DNS-based SSRF checks inside OpenShell. (4) The starter policy template
we began from used an older schema that v0.1.12 rejected; shipping the
current schema in the template would smooth first runs.

<!-- USER: required for North Pole Security entries — complete the survey and note it here -->
OpenShell feedback survey: https://dev.to/survey/openshell-feedback-survey-9c7dbf60 *(to be submitted with this entry)*

## Setup

Repository: <!-- USER: paste your public GitHub repo URL here -->
(full reproduction details in the repo README; summary below)

```bash
git clone <this repo> && cd toydrive-dispatch
uv venv .venv --python python3
uv pip install --python .venv/bin/python -e ".[dev]"
./setup.sh        # questionnaire: name, metro, personality, tokens -> config
./try-local.sh    # seeds DB, runs offline smoke test, serves board on :8080
.venv/bin/python -m pytest   # 102 tests, all external services mocked
```

The wizard generates `config/preferences.yaml`, `config/regions.yaml`,
`config/sources.yaml`, `SOUL.md`, `IDENTITY.md`, `.env`, and `keys/`
(chmod 600; secrets are never echoed or committed — the repo `.gitignore`
blocks credential files in any directory). Full deployment (InstaBox VM,
OpenClaw Gateway, Telegram channel, OpenShell sandbox image + policy,
Google Calendar service account, Tailscale Serve phone pairing,
automations) is documented step-by-step in `README.md` and
`PREFLIGHT_CHECKLIST.md`. Reference deployment's board (judges welcome):
<!-- USER: paste the private board token link here --> — Board PIN **1225**.

## Agent Session

<!-- USER: upload a curated transcript at https://dev.to/agent_sessions/new, hit Make Public, and embed/link it here -->
Agent session transcript: *(to be added)*

**Disclosures.** Models/providers: Meta Model API (Muse Ember 1.1,
primary), OpenRouter (Nemotron 3.5 Lightning and GLM-5.3 free tiers;
DeepSeek V4.1 Flash paid tier), Google Gemini (fallback), ScaleDown
(compression/extraction), NVIDIA Nemotron via the earlier chain
iterations. Third-party data: Idealist public volunteer index,
Eventbrite public discovery pages, OpenStreetMap Nominatim geocoding,
Brevo SMTP (test sink), Google Calendar API via a user-shared service
account, Telegram Bot API. Pre-existing work: the deterministic CLI,
fetcher, board, and safety design were built for this project during
the challenge window; the OpenClaw/OpenShell/InstaBox platforms and the
listed APIs are external services. Paid services used: InstaBox free
tier, Meta API credits (pennies), optional OpenRouter credits. No
private data, credentials, or keys are published in this post or the
repository; the reference deployment's calendar, inbox, and board link
are the author's own test resources.

<!-- Optional: share on X tagging @openclaw — encouraged, not required. -->
