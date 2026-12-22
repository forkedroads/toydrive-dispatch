# ToyDrive Dispatch — New-User Onboarding Demo Script

> **Generated recording:** `docs/toydrive-dispatch-demo-voiceover.mp4` (~164s, 1920×1080, AAC stereo; Google Gemini 3.8 Flash TTS, voice `achird`). Narration script + timestamps: `docs/toydrive-dispatch-demo-voiceover-script.md`. It combines the real isolated onboarding run (Part A, local board rendered in headless Chrome) with the stitched `demo_screenshots/` InstaBox flow (Part B); sensitive bits were removed (Telegram search/user-ID intro trimmed, personal email redacted, calendar service-account line blurred). Final slide notes that the same Telegram functions work in the OpenClaw Android app when Tailscale VPN is active. Published demo link is in `DEV_POST.md`.

**Goal:** show a brand-new person going from a clean copy of the repo to a personalized,
running local board with zero API keys, a chosen model config, a generated default-deny
OpenShell policy, and an optional OpenClaw workspace/plugin install.

**Target length:** 3–4 minutes (a 60–90 second short version is at the end).

**Intentionally not shown:** the InstaBox VM deploy. Step 7's menu is visible so viewers
know it exists (guided, check-first, reuses existing Tailscale/port), but we choose
**Local demo only** for this recording. Everything runs in a temp copy; the real repo,
live `.env`, `keys/`, database, `~/.openclaw`, and VPN are never touched.

---

## Before recording (2 minutes)

1. Use a large, clean terminal (~110×32, font 14–16 pt) with colour enabled:
   ```bash
   unset NO_COLOR
   export TERM=xterm-256color
   clear
   ```
2. Close anything showing secrets (`.env`, `keys/`, dashboards).
3. Prepare a clean copy of the repo (no `.venv`, `.env`, `keys/`, `.local/`):
   ```bash
   export DEMO="$HOME/toydrive-demo"
   rm -rf "$DEMO" && mkdir -p "$DEMO/repo"
   (cd /Users/forkedroads/development/workspace/local_santa/toydrive-dispatch \
     && git ls-files -z -co --exclude-standard | xargs -0 tar -cf -) \
     | (cd "$DEMO/repo" && tar -xf -)
   cd "$DEMO/repo"
   ls -la | grep -E '\.venv|\.env|\.local' || echo "clean: no .venv / .env / .local"
   ```
4. Have a browser window ready (it will open automatically at `http://127.0.0.1:8080`).
5. Optional: run once off-camera to warm the uv/Python cache; the on-camera run still shows
   the first-run bootstrap messages.

---

## Scene 1 — One-command bootstrap + 8-step wizard (0:00–1:45)

**Type:**
```bash
./setup.sh --answers-out "$DEMO/answers.json"
```

**What appears first:** `Setting up the Python environment (first run only)…`,
`.venv` creation + dependency install, then the 🎁 ToyDrive Dispatch banner and Step 1/8.

**Wizard answers to use on camera:**

| Step | Prompt | Type / press |
|---|---|---|
| 1/8 Identity | Your name | `Alex Rivera` |
| | Metro area | `Austin, TX` |
| | Home area / neighborhood | `East Austin, TX` |
| | Timezone | Enter (accept suggested `America/Chicago`) |
| 2/8 Personality | Personality preset | `2` (Neighborly Helper) |
| | Use preset name/emoji? | Enter |
| 3/8 Regions | Region name | Enter (`Austin`) |
| | Center city | Enter (`Austin`) |
| | *(geocode lookup)* | Enter to accept “Found: Austin, Travis County, Texas…” |
| | Search radius | Enter (`25000`) |
| | Add another region? | Enter (No) |
| 4/8 Sources | Eventbrite cities | Enter (`Austin`) |
| | Add a local nonprofit page? | `y` |
| | Organization / page name | `Austin Demo Toy Drive` |
| | Page URL | `https://example.org/austin-toy-drive` |
| | Add a local nonprofit page? | Enter (No) |
| 5/8 Models | Model setup | `2` (OpenRouter only) |
| | OpenRouter model ID | Enter (default `nvidia/nemotron-3.5-lightning:free`) |
| | OpenRouter API key | Enter (blank — skipped; no secrets on camera) |
| 6/8 Integrations | Configure optional integrations now? | Enter (No) |
| 7/8 Where should it run? | Deployment target | Enter (`1 Local demo only`) |
| 8/8 Review | *(pause ~3 seconds on the summary table)* | Enter to write |
| | Create local database + sample needs? | Enter (Yes) |

**Narration (voice-over):**
> “This is a clean copy of the repo — no virtualenv, no `.env`, no keys, no database.
> One command bootstraps the Python environment and starts an eight-step wizard.
> I’m setting it up for Austin, Texas, picking a personality, adding one local nonprofit
> page, and choosing OpenRouter as the model — with no API key, since the local board
> works without any accounts. Step 7 is where I could install into OpenClaw on this
> machine or deploy to InstaBox; for this demo I’m staying local. The review screen shows
> everything before anything is written.”

**Expected finish:** `✓ Wrote 8 file(s)…`, `✓ Database ready … seeded 2 sources, 8 sample
needs`, and the 🎁 *You’re all set!* panel with `Run: ./try-local.sh`.

---

## Scene 2 — Show what was personalized (1:45–2:15)

**Type:**
```bash
grep -E "metro:|state:|name:|city:" config/regions.yaml
cat openclaw.models.json
grep -E '^[[:space:]]+- host:' openshell/policy.yaml
stat -f '%Sp %N' .env            # Linux: stat -c '%A %n' .env
```

**Narration:**
> “Everything is generated from my answers. Regions and timezone are Austin and Chicago.
> The model choice became an OpenClaw config fragment. The OpenShell policy is generated
> default-deny: it allows only my Austin source, my chosen model host, and the feeds I
> actually use — the original Bay Area nonprofit hosts are gone. `.env` is chmod 600,
> and no secrets were written because I skipped keys.”

**Optional extra line to prove policy scoping:**
```bash
grep -c "cityteam\|glide\|shfb" openshell/policy.yaml || true   # prints 0
```

---

## Scene 3 — Local trial: smoke test + board (2:15–3:00)

**Type:**
```bash
./try-local.sh
```

**What appears:** `✓ Database ready (2 configured sources)` → offline smoke test checklist
(8 green checks) → live card with URL, PIN `1225`, Metro `Austin`. Browser opens the board.

**On the board (browser):**
1. Point out header: **ToyDrive Dispatch — Austin, TX holiday needs & volunteer shifts**.
2. Point out filter pills: **All Austin**, **Austin**, **Sample**; sample cards labeled
   `[DEMO SEED]` (volunteer shifts hidden by default; “Show volunteer shifts” reveals them).
3. Enter Board PIN `1225`, click **Claim** on the first need → show “Claimed 1 (claim #1)”.
4. Click **My Claims** tab → show the claim card with Done / Release / Add to Calendar.
5. Briefly show **Test Outbox** and **Security Log** tabs (explain test-only email sink and
   OpenShell blocked-egress logs).
6. Back in the terminal, press **Ctrl-C** → `Board stopped. 🎁`.

**Narration:**
> “The trial runner seeds sample needs so the board isn’t empty, runs an offline smoke
> test, picks a free port, and opens the board. This is the same mobile board — now
> showing Austin, not the Bay Area. I can claim a need with the PIN, and the claim shows
> up under My Claims with calendar and follow-up actions. Everything is local; no real
> nonprofit is ever contacted.”

---

## Scene 4 — OpenClaw workspace/plugin install (3:00–3:35)

**Type:**
```bash
export OPENCLAW_HOME="$DEMO/openclaw"
./setup.sh --answers "$DEMO/answers.json" --out "$DEMO/repo" --deploy workspace --plain
find "$OPENCLAW_HOME" -maxdepth 4 -type f | sort | head -20
cat "$OPENCLAW_HOME/openclaw.json"
```

**What appears:** `All generated files … already up to date`, then `• Copied 17 file(s)
into …/openclaw/workspace (skill/plugin, SOUL/IDENTITY, config, schema)`, `• Merged model
config into …/openclaw/openclaw.json`, and the final panel. `openclaw.json` shows the
OpenRouter model as primary.

**Narration:**
> “The same answers can install the ToyDrive skill/plugin into an OpenClaw workspace.
> It copies the skill, personality, config, and schema, backs up the existing
> `openclaw.json`, and merges the chosen model config. I’m using a temp `OPENCLAW_HOME`
> here so my real `~/.openclaw` stays untouched. On a machine with OpenClaw running, the
> next step is just restarting the gateway and asking the bot what’s urgent.”

**Cleanup after the take:**
```bash
unset OPENCLAW_HOME
cd ~
rm -rf "$DEMO"
```

---

## Closing narration (3:35–3:50)

> “From a clean copy to a personalized, running board in about a minute — no keys, no VPN,
> no cloud account. Location, personality, sources, models, and integrations are all
> answered once, then used to generate the config, the OpenClaw model fragment, and a
> default-deny OpenShell policy. The same answers can also install into OpenClaw or drive
> the guided InstaBox deploy, which reuses existing Tailscale and publishes only a private
> board link.”

---

## Part B — Existing InstaBox deployment (separate take)

Use this for the “always-on deployment” half of the submission video. It records the
**existing reference deployment** (`toydrive` on InstaBox, Bay Area config, existing policy/
model chain). It is not produced by the new wizard’s InstaBox deploy — say “the same system
running always-on on InstaBox” in narration, not “just deployed by the onboarding.”

### Prepare the session (run when you are ready to record)

```bash
cd toydrive-dispatch
bash scripts/instabox_demo_session.sh                  # 3h foreground; Ctrl-C stops keepalive
# options:
bash scripts/instabox_demo_session.sh --hours 4 --interval 600 --machine toydrive
bash scripts/instabox_demo_session.sh --detach --hours 4   # run in background
bash scripts/instabox_demo_session.sh --status
bash scripts/instabox_demo_session.sh --stop
```

What the script does (safe, read-only on the VM):
- Wakes/resumes the machine (`instabox resume`/`wake`, falling back to `start`).
- Checks `http://127.0.0.1:8080/health` inside the VM and reads the private board link + PIN from the VM `.env`.
- Runs `scripts/keepalive.sh --exec-only` every `--interval` seconds for `--hours` hours so the free-plan VM does not pause mid-recording.
- Prints a ready card with machine, health, board PIN, private link (don’t show the full token link on a public video), and log path.
- **Never deploys, edits config, restarts services, or publishes/unpublishes ports.** It only wakes, reads, and pings.

Requirements: InstaBox CLI signed in (`npx instabox@latest login`; or `keys/instabox` API key) and `npx`/`instabox` on your PATH. Keepalive log: `.local/instabox-demo-keepalive.log`; PID: `.local/instabox-demo-keepalive.pid`.

### Shot list + narration

**B0 — Session ready (0:00–0:15)**  
Show the ready card in the terminal (blur/hide the full private token URL if the video is public).
> “Now the same system running always-on on InstaBox. I’ve woken the VM and started a keepalive
> for the recording window. This is the existing reference deployment — Tailscale, OpenClaw,
> Telegram, Google Calendar, and OpenShell are all already wired.”

**B1 — Live board over the private link (0:15–0:40)**  
Open the private board URL (PIN `1225`). Show live Bay Area needs, region/category pills, volunteer
toggle, and claim a need (or open My Claims if a claim already exists). Point out the private
token link / no public gateway.
> “The board is published only as a private InstaBox token link. Claiming still needs the PIN;
> the gateway itself is never published.”

**B2 — Telegram → claim → Google Calendar (0:40–1:15)**  
Open Telegram, show the alert with Claim buttons, tap Claim. Show the confirmation and open the
Google Calendar tentative event link (optional: tap Org accepted to show it flip to confirmed).
> “The scheduled fetch alerts Telegram with Claim buttons. Claiming creates a tentative event on
> the dedicated calendar; accepting flips it to confirmed; releasing deletes it.”

**B3 — Approval-gated draft → test inbox only (1:15–1:50)**  
Ask the bot to draft an inquiry for a need; show the preview with Approve/Cancel; approve; open
the Test Outbox tab and the test inbox email showing `[TEST REDIRECT | Intended Org: …]`.
> “Drafts never send on their own. After explicit approval, the mailer can only send to the
> hard-coded test inbox — never to a real nonprofit.”

**B4 — OpenShell Security Log (1:50–2:20)**  
Open the Security Log tab; show `prompt_injection_detected` and `openshell_egress_blocked` from
the poisoned fixture run, and mention the default-deny policy (`openshell/policy.yaml`).
> “Every scrape runs inside the OpenShell sandbox with default-deny egress. A poisoned page
> trying to redirect the agent is blocked and logged here as evidence.”

**B5 — OpenClaw Android app over Tailscale (optional, 2:20–2:45)**  
With Tailscale on, open the OpenClaw Android app and ask “What’s urgent in South Bay?” — show the
tool call / reply. Mention the gateway is tailnet-only via Tailscale Serve (never Funnel).
> “On the phone, the OpenClaw app talks to the gateway only over my tailnet. Telegram and the
> board work with Tailscale off; the app needs it on.”

**Closing (2:45–3:00)**
> “Part A showed a new user personalizing and running everything locally with no keys. Part B
> shows the same architecture running always-on on InstaBox with Telegram, Calendar, OpenShell,
> and Tailscale.”

After the take: stop keepalive with `bash scripts/instabox_demo_session.sh --stop` (or Ctrl-C in
foreground). Do not run `./setup.sh --deploy instabox` against the live `toydrive` machine unless
you intend to modify it.

---

## Fallbacks if something surprises you on camera

- **Geocode fails/offline:** answer `y` to “Enter latitude/longitude manually?” → `30.2672`
  then `-97.7431`.
- **Port 8080 busy:** `./try-local.sh` automatically picks the next free port and prints it.
- **Browser doesn’t open:** copy the printed URL into the browser manually.
- **Rich colours not showing:** `unset NO_COLOR; export TERM=xterm-256color` before recording.
- **Wizard prompt timing:** wait for the prompt before typing; every prompt accepts Enter
  for its shown default.

---

## 60–90 second short version

If you need a tighter clip for the DEV submission, record only:

1. Clean copy check (`ls -la | grep -E '\.venv|\.env|\.local' || echo clean`) — 5s
2. `./setup.sh --answers-out "$DEMO/answers.json"` through the wizard, using the table above
   — 35s
3. `grep -E "metro:|state:" config/regions.yaml; grep -E '^[[:space:]]+- host:' openshell/policy.yaml`
   — 8s
4. `./try-local.sh` + claim one need on the board + Ctrl-C — 25s
5. `OPENCLAW_HOME="$DEMO/openclaw" ./setup.sh --answers "$DEMO/answers.json" --out "$DEMO/repo" --deploy workspace --plain`
   and `cat "$OPENCLAW_HOME/openclaw.json"` — 12s

**Suggested caption for the clip:** “ToyDrive Dispatch onboarding: clean repo → personalized
local board in ~1 minute (no keys), with generated model config, default-deny OpenShell
policy, and OpenClaw workspace/plugin install. InstaBox deploy is the same wizard’s Step 7
(not shown).”
