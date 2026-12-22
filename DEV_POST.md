

## What it does

I built ToyDrive Dispatch as my opportunity to try OpenClaw — and I wanted
to use it for something that felt right for the season. This makes it easy
for me to search for toy drives, food pantries, and volunteer opportunities
in my area for me and my daughter, without having to remember to check a
dozen websites or miss a deadline.

Every 3 hours it checks local toy drives, food pantries, and volunteer
shifts in our metro. When something new matches our areas, interests, and
availability, it pings me on Telegram (or in the OpenClaw phone app) with
a tidy summary and one-tap buttons. From that message I can:

- **Claim it** — and the slot is immediately blocked on my Google
  Calendar as a tentative event, so I can't double-book myself or my
  daughter.
- **Ask for a draft email** — written in *my* voice, previewed for my
  approval, and (for safety and privacy) delivered only to a dedicated
  test inbox, never to a real nonprofit.
- **Confirm when the org replies** — one tap flips my calendar event to
  confirmed; release the claim and the event is deleted.

It solves my "I meant to help but life happened" problem: finding,
deciding, scheduling, and following up collapse into a few phone taps.
It is built for a non-technical end user, but the setup wizard
(`./setup.sh`) lets any developer generate the same system for their own
city, personality, and tokens.

**Privacy and safety:** no actual emails are sent to nonprofits, and no
personal information is used for testing. The mailer has no recipient
parameter and can only deliver to a dedicated test inbox; the demo uses
clearly labeled sample needs and redacts personal details.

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
  is testable (132 automated tests) and identical no matter which model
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
  ways; the chain absorbs it. The setup wizard lets each user pick their
  own model preset (default chain, OpenRouter only, OpenAI-compatible,
  local model, or skip) and generates `openclaw.models.json`.
- A mobile **needs board** (FastAPI/HTMX/SQLite) published as a private
  token link, with volunteer shifts hidden by default so donation needs
  aren't drowned out. OpenClaw skill execution runs inside the NVIDIA
  OpenShell sandbox with a default-deny policy generated for the user's
  own metro, sources, model choice, and SMTP relay (`openshell/policy.yaml`).

**Try it:** clone the repo, run `./setup.sh` (it bootstraps its own venv,
then asks a few questions — all integrations are optional and skippable),
then `./try-local.sh` for a local board seeded with sample needs — no keys
or accounts needed. The live deployed workflow is shown in the demo video;
see the README for the full InstaBox/OpenClaw deployment.

## Demo

[Demo video — ToyDrive Dispatch onboarding + InstaBox flow](https://www.youtube.com/watch?v=aonBjNq8Hck)

The demo has two parts. **Part A (~43s)** starts from a clean copy of the
repo: `./setup.sh` bootstraps the environment, runs the 8-step wizard for
Austin, TX (identity, personality, geocoded region, a local nonprofit page,
OpenRouter model, optional integrations skipped, local demo target), writes
the generated config/model fragment/policy, then `./try-local.sh` seeds
sample needs, runs the offline smoke test, and opens the personalized mobile
board. It closes with the OpenClaw workspace/plugin install using the same
answers.

**Part B (~2 min)** shows the existing always-on InstaBox deployment: a
Telegram alert arrives; I ask the OpenClaw agent for kids-friendly
volunteering in the Bay Area; I reply `Yes pick #351` and it claims the need
and creates a tentative Google Calendar event; I approve a draft inquiry and
it is delivered **only to the test inbox** (personal email redacted); after
`Org accepted. Confirm event #351`, the same calendar event flips to
confirmed. The closing slide notes that the same Telegram functions work in
the **OpenClaw Android app when Tailscale VPN is active**.

OpenShell enforcement is visible on the live board's **Security Log** tab
(`prompt_injection_detected` + `openshell_egress_blocked` for the poisoned
fixture); the shot list for capturing that and the Android app live is in
`DEMO_SHOT_LIST.md`.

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

In the live deployment, OpenShell does real work *and* blocks work: the
agent fetches live sources and creates calendar events from inside the
sandbox, while a poisoned fixture page carrying injected instructions is
blocked and surfaced on the board's Security Log as
`prompt_injection_detected` + `openshell_egress_blocked`. (The stitched
demo video covers onboarding plus the Telegram/calendar/test-inbox flow;
the Security Log shot is listed in `DEMO_SHOT_LIST.md` for a live
walkthrough.) Two more moments from development, both caught *because*
the boundary existed:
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

OpenShell feedback survey: https://dev.to/survey/openshell-feedback-survey-9c7dbf60 *(submitted December 21, 2026)*

## Setup

Landing page / architecture overview: https://forkedroads.github.io/toydrive-dispatch/
(source repository is linked from the landing page; full reproduction details in the repo README; summary below)

```bash
git clone https://github.com/forkedroads/toydrive-dispatch.git && cd toydrive-dispatch
./setup.sh        # bootstraps .venv, 8-step wizard (no keys needed for local demo)
./try-local.sh    # seeds sample needs, runs offline smoke test, opens board on :8080
.venv/bin/python -m pytest   # 132 tests, all external services mocked
```

The wizard generates `config/preferences.yaml`, `config/regions.yaml`,
`config/sources.yaml`, `SOUL.md`, `IDENTITY.md`, a complete `.env`,
`openclaw.models.json` (your chosen model chain), a personalized default-deny
`openshell/policy.yaml`, and `keys/` (chmod 600; secrets are never echoed or
committed — the repo `.gitignore` blocks credential files in any directory,
and `keys/<name>` files are mapped to environment variables automatically).
In Step 7 you can stay local, install into an existing OpenClaw workspace on
your computer, or deploy to an InstaBox VM (guided, check-first, reuses an
existing machine/Tailscale/port). Full deployment (InstaBox VM,
OpenClaw Gateway, Telegram channel, OpenShell sandbox image + policy,
Google Calendar service account, Tailscale Serve phone pairing,
automations) is documented step-by-step in `README.md` and
`PREFLIGHT_CHECKLIST.md`. The live deployed workflow is shown in the demo
video; to run ToyDrive Dispatch locally with no keys or accounts, use
`./setup.sh` then `./try-local.sh` (see Quick Start above).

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
repository; the reference deployment's calendar and inbox are the
author's own test resources. No actual emails are sent to
nonprofits and no personal information is used for testing; the demo
redacts personal email/account details and uses clearly labeled sample
data. Demo video voice-over is AI-generated (Google Gemini TTS, voice
`achird`).

<!-- Optional: share on X tagging @openclaw — encouraged, not required. -->
