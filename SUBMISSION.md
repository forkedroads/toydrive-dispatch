# DEV Submission Draft — ToyDrive Dispatch

> Draft for the user to paste/edit into the DEV OpenClaw Challenge post.
> Replace [PRIVATE BOARD LINK] with the private token URL before posting.
> Demo video is recorded by the user (see DEMO_SHOT_LIST.md).

## Title
ToyDrive Dispatch — a Local Santa that finds Bay Area holiday needs, blocks your calendar, and never emails a real nonprofit

## Tracks
- All I Want for Clawmas
- North Pole Security: Best Implementation of NVIDIA OpenShell

## What I built
An always-on OpenClaw agent on an InstaBox VM that monitors SF Bay Area holiday
toy drives, food pantries, and volunteer shifts (14 local nonprofit pages,
5 Idealist live feeds, 4 Eventbrite discovery feeds), alerts me on Telegram
and in the OpenClaw Android app (paired over Tailscale Serve, tailnet-only),
and helps me follow through:

1. **Find** — every 3h a cron fetch checks all sources; structured feeds
   (Idealist/Eventbrite) are mapped deterministically by code, seasonal pages
   are extracted by the agent. New matching needs arrive as a structured
   Telegram alert with one-tap Claim buttons.
2. **Claim + calendar** — claiming creates a live Google Calendar event
   (tentative = slot blocked) on a dedicated calendar via a service account
   that can see only that calendar. When the org accepts, one tap flips the
   event to confirmed; releasing deletes it. A test-only .ics remains as a
   fallback — no downloading/importing in the normal flow.
3. **Draft email (test sink only)** — inquiry emails are drafted in my voice
   (config/email_style.md), previewed with Approve/Cancel buttons, and sent
   ONLY to my test inbox after approval. The mailer accepts no recipient
   parameter; the sink is hard-coded.
4. **Board** — a mobile needs board (volunteer shifts hidden by default,
   category/region filters) published as a private token link.

## Try it
- Board: [PRIVATE BOARD LINK] — Board PIN: 1225 (claim something!)
- The board is private-token protected; the link above is the judge link.
  It can be rotated after judging.

## Security story (OpenShell)
- OpenClaw skill execution runs in NVIDIA OpenShell with a default-deny
  egress policy (openshell/policy.yaml): nonprofit sources read-only,
  only Telegram, model endpoints (OpenRouter/Meta/Google), ScaleDown,
  the Idealist/Eventbrite feeds, Google Calendar, and the single Brevo
  test-SMTP host are allowlisted. A poisoned fixture page with injected
  instructions is blocked and logged to the board's Security Log tab.
- Zero real outreach: scraped contacts are display-only in code, not just
  in prompts. SSRF guards, explicit send confirmation, and a private
  (loopback + Tailscale Serve) gateway complete the posture.

## Cheap-claw model chain
ScaleDown handles compression/extraction; the agent model only steers
tools, so the chain is: Meta Muse Ember 1.1 direct (primary, ~$0.001/turn)
-> OpenRouter free Nemotron Lightning -> free GLM-5.3 -> DeepSeek V4.1
Flash (~$0.65/mo) -> Gemini (emergency). Free models proved unreliable
under load (429/502s), which is exactly why the fallback chain exists.

## Notes / honest limitations
- Eventbrite discovery pages are WAF-blocked from datacenter IPs, so on
  the VM those needs were harvested from a residential connection and
  seeded; the fetcher works wherever the IP is allowed.
- Google Calendar events live on a dedicated calendar shared with a
  service account ("Make changes to events") — intentionally minimal.

## Setup
See README.md (local quick start + InstaBox deployment). Tests: 102 passing.
