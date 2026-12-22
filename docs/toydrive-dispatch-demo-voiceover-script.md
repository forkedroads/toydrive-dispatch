# ToyDrive Dispatch — Demo Voice-Over Script

**File:** `docs/toydrive-dispatch-demo-voiceover.mp4` (Part A + Part B, ~164s, 1920×1080, AAC stereo)
**Voice:** Google Gemini TTS `gemini-3.8-flash-tts`, voice **`achird`** (warm, friendly, casual walkthrough)
**Style prompt:** *“Warm, conversational, measured, like a developer explaining a project to a friend. Natural pauses, not salesy.”*
Short segments were gently tempo-fitted (~1.10–1.22×) to stay inside their scene slots; the long Part B clips play at 1.0×.

| Time | Scene | Narration |
|---|---|---|
| 0:00–0:13 | Part A — bootstrap + wizard | ToyDrive Dispatch takes a clean repository to a personalized local board in one command. The setup script bootstraps Python, then runs an eight-step wizard: my name, Austin Texas, personality, and region. |
| 0:13–0:22 | Sources, model, deploy target, review | I add a local nonprofit page, choose OpenRouter, skip optional keys, and keep the local demo target. Review shows everything before writing. |
| 0:22–0:29 | Generated config + policy | It generates preferences, regions, sources, personality, a model fragment, and a personalized default-deny OpenShell policy. |
| 0:29–0:33 | `try-local.sh` smoke test + live card | The trial seeds sample needs, smoke-tests offline, and starts the board. |
| 0:33–0:43 | Board slides + workspace install | The board is personalized for Austin: claim with the PIN, reveal volunteer shifts, and install the same answers into an OpenClaw workspace. |
| 0:43–0:47 | Part B intro | Part B: the same system running always-on on InstaBox. |
| 0:47–0:50 | Telegram alert | Scheduled fetches alert Telegram when new matching needs appear. |
| 0:50–1:14 | Ask the agent in Telegram | In Telegram, I ask the OpenClaw agent for kids-friendly volunteering opportunities in the Bay Area for December. It turns my question into ToyDrive CLI tool calls. The clip is sped up. This is the same thread for alerts, claims, and follow-ups. |
| 1:14–1:39 | Claim #351 → tentative calendar | I reply, Yes, pick number 351. The bot claims it atomically and creates a tentative event on the dedicated Google Calendar. Buttons let me draft an inquiry, mark the org accepted, release the claim, or open the calendar event. |
| 1:39–2:09 | Draft → approve → test inbox only | Next I approve the draft inquiry. Nothing sends until I tap Approve and send. It goes only to the hard-coded test inbox, with the subject prefixed TEST REDIRECT and the intended organization in brackets. Personal email is redacted, and no real nonprofit is contacted. |
| 2:09–2:31 | Org accepted → calendar confirmed | When the organization accepts, I reply, Org accepted, confirm event 351. The same calendar event moves from tentative to confirmed, and the claim shows accepted. The screenshots show the event before and after confirmation. |
| 2:31–2:35 | Calendar — tentative | The tentative event blocks the slot while waiting for the organization. |
| 2:35–2:38 | Calendar — confirmed | After acceptance, the event is confirmed. |
| 2:38–2:44 | Final slide — Android app + VPN | These functions also work in the OpenClaw Android app with VPN on. OpenShell blocks and logs everything else. |

## Final slide text

**Title:** Part B complete — Telegram or OpenClaw Android app
**Subtitle:** Same functions in the OpenClaw Android app when Tailscale VPN is active

- What just happened:
- Telegram alert → claim → calendar → test inbox → confirmed
- With VPN active, the same Telegram functions work in the OpenClaw Android app
- OpenShell default-deny policy guards every scrape
- Part A: new-user onboarding · Part B: always-on deployment
