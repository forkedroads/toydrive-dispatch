# ToyDrive Dispatch — Pre-Flight Setup Checklist

The setup wizard (`./setup.sh`) covers most of this interactively and
validates keys live. This checklist is the manual reference (~20 minutes).

## 1. Accounts, Keys & Credentials
- [ ] **InstaBox Linux VM:** Sign up at `https://instabox.sh/`, provision a Linux VM (4 vCPU / 8 GiB free tier). Note: free-plan idle auto-pause (30 min) cannot be disabled — use `scripts/keepalive.sh` while demoing and suspend the VM when done.
- [ ] **Cheap model chain keys (in `keys/`, one line each):**
  - `openrouter` — OpenRouter API key (`sk-or-...`) for the free rungs + DeepSeek paid rung. Adding $10 of credits lifts free models to 1,000 req/day and funds DeepSeek (otherwise that rung returns HTTP 402).
  - `meta_model` — Meta Model API key from `https://dev.meta.ai` (dashboard -> API keys). Primary model `muse-ember-1.1` burns these Meta credits (~$0.001/turn).
  - `gemini_key` — Google AI Studio key; emergency fallback only (`google/gemini-3.8-flash`).
  - `scaledown` — ScaleDown key if `ENABLE_SCALEDOWN=true` (compression/extract; falls back gracefully).
- [ ] **Telegram Bot Token + User ID:**
  - Message `@BotFather` -> `/newbot` -> save the token (`keys/telegram`).
  - Get your numeric Telegram User ID (e.g. via `@userinfobot`); it goes in `.env` (`TELEGRAM_ALLOWED_USER_ID`) and `config/preferences.yaml` (`user.telegram_user_id` — the agent reads it there for message-tool targets; never a placeholder string).
- [ ] **Dedicated Test Email + SMTP (Brevo, as deployed):**
  - `TEST_RECIPIENT_EMAIL` = your test inbox (the only address the mailer can ever send to).
  - Brevo: verify a sender, create an SMTP key (`keys/smtp`); `SMTP_HOST=smtp-relay.brevo.com`, `SMTP_PORT=2525` (587 is refused from the VM), `SMTP_FROM_EMAIL` = verified sender. Gmail App Passwords also work with the matching policy host/port.
- [ ] **Google Calendar (service-account route):**
  - Google Cloud project -> enable **Google Calendar API** -> create service account (no project roles) -> JSON key -> save as `keys/google_calendar.json`.
  - Create/pick one dedicated calendar and **share it with the service-account email** ("Make changes to events"). Copy its **Calendar ID** (Calendar Settings -> Integrate calendar) into `.env` as `GOOGLE_CALENDAR_ID`.
  - The sandbox also needs the key as `GOOGLE_CALENDAR_CREDENTIALS_JSON` in the OpenClaw sandbox docker env (same pattern as SMTP creds), and `www.googleapis.com` + `oauth2.googleapis.com` in `openshell/policy.yaml` with `access: full` (DELETE is blocked at `read-write`).
- [ ] **Board PIN + private link:** `BOARD_PIN` (reference: `1225`) is printed in the DEV post so judges can test claiming. The board itself is published `--private`; the token link goes in `PUBLIC_BOARD_URL` (`.env` only, never in tracked docs).

## 2. Phone & Networking Setup
- [ ] **Tailscale (Free Personal Plan):** Install on the **InstaBox VM** and your **Android phone**, same account. On the VM: `tailscale up --hostname=toydrive` and authorize via the printed link. In the tailnet admin (DNS page) **enable HTTPS certificates** (required for Serve) and optionally disable key expiry for the VM node.
  - On your phone, Tailscale only needs to be ON when using the **OpenClaw Android app** (Telegram and the board work with it OFF).
- [ ] **OpenClaw gateway Serve:** set `gateway.tailscale.mode=serve` and restart the gateway. It stays on loopback; Serve exposes `https://<host>.<tailnet>.ts.net` (WSS) to the tailnet only. **Never enable Funnel** (that is public).
- [ ] **OpenClaw Android App:** Install from Google Play. Pair via Control UI (**Devices -> Pair device**) or `openclaw qr` on the VM; in the app use **Settings -> Gateway** with proxy auth **None**, then approve/confirm the device (`openclaw devices list`). Verify with "What's urgent in <your region>?" (should run the toydrive CLI).
- [ ] **InstaBox Published Port:** Publish **only port `8080`** with `instabox port publish toydrive 8080 --private`; put the printed token URL in `PUBLIC_BOARD_URL`. Never publish the OpenClaw Gateway port.

## 3. NVIDIA OpenShell & DEV Contest Checklist (Target: Dec 21, 2026)
- [ ] Install `openshell` (or `nemoclaw`) on the InstaBox VM (Docker pre-installed), build the sandbox image (`openshell/Dockerfile.sandbox`, includes `cryptography`), and apply `openshell/policy.yaml`.
- [ ] Confirm `chmod 600 .env`, `keys/*` git-ignored, and never commit `.env`, key files, or the board token link to GitHub.
- [ ] Record a ~2-minute demo video (see `DEMO_SHOT_LIST.md`): live scrape + Telegram alert with Claim buttons, claim -> Google Calendar tentative event, draft preview -> approve -> test inbox, Org accepted -> event confirmed, board volunteer filter, OpenClaw Android app query over Tailscale, and `poisoned_drive.html` blocked by NVIDIA OpenShell (Security Log).
- [ ] Complete the optional **NVIDIA OpenShell feedback survey** in the DEV submission template to remain eligible for the **NVIDIA DGX Spark** Sponsor Track prize.
