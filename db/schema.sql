PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'html',        -- 'html' | 'rss' | 'fixture'
    region TEXT NOT NULL DEFAULT 'Bay Area',  -- 'San Francisco' | 'Peninsula' | 'South Bay' | 'East Bay' | 'North Bay'
    neighborhood TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked_at TEXT,
    last_content_hash TEXT,
    last_status TEXT,                         -- 'ok' | 'unchanged' | 'error'
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS needs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL UNIQUE,         -- sha256(source_id + normalized_title + deadline)
    title TEXT NOT NULL,
    category TEXT NOT NULL,                   -- 'toy' | 'volunteer_shift' | 'essentials' | 'food'
    age_group TEXT,                           -- e.g., '0-5', '6-12', 'teens', 'all'
    urgency TEXT NOT NULL DEFAULT 'medium',   -- 'high' | 'medium' | 'low'
    description TEXT NOT NULL,
    short_name TEXT,                          -- meaningful short name for calendar invites/filenames
    location_name TEXT,
    address TEXT,
    hours_text TEXT,
    deadline_iso TEXT,                        -- YYYY-MM-DD or YYYY-MM-DDTHH:MM
    contact_email TEXT,                       -- stored for display only; NEVER emailed
    contact_phone TEXT,
    action_url TEXT,                          -- e.g., wishlist or official signup URL
    quantity_needed INTEGER NOT NULL DEFAULT 1,
    quantity_claimed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',      -- 'open' | 'claimed' | 'completed' | 'expired'
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_needs_status_urgency ON needs(status, urgency);
CREATE INDEX IF NOT EXISTS idx_needs_deadline ON needs(deadline_iso);

CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    need_id INTEGER NOT NULL REFERENCES needs(id) ON DELETE CASCADE,
    claimer_name TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'claimed',   -- 'claimed' | 'accepted' | 'dropped_off' | 'released'
    ics_path TEXT,
    google_event_id TEXT,                     -- Google Calendar event id (calendar_sync; null if not synced)
    google_event_link TEXT,                   -- Google Calendar htmlLink for board/Telegram buttons
    followup_scheduled_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    need_id INTEGER REFERENCES needs(id) ON DELETE SET NULL,
    intended_org TEXT NOT NULL,
    intended_contact TEXT,                    -- display-only; never used as SMTP To
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval', -- 'pending_approval' | 'sent_to_test' | 'cancelled'
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    actual_recipient TEXT NOT NULL,           -- ALWAYS equals TEST_RECIPIENT_EMAIL
    intended_org TEXT NOT NULL,
    intended_contact TEXT,
    subject_sent TEXT NOT NULL,
    body_sent TEXT NOT NULL,
    smtp_message_id TEXT,
    sent_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type TEXT NOT NULL,                   -- 'cron_fetch' | 'manual_fetch' | 'followup'
    sources_checked INTEGER NOT NULL DEFAULT 0,
    changed_sources INTEGER NOT NULL DEFAULT 0,
    new_needs_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,                     -- 'ok' | 'partial' | 'error'
    summary TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS security_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT,
    event_type TEXT NOT NULL,                 -- 'openshell_egress_blocked' | 'prompt_injection_detected' | 'sink_enforced'
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
