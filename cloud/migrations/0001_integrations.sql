CREATE TABLE IF NOT EXISTS provider_config (
  id TEXT PRIMARY KEY CHECK (id = 'owner'),
  ciphertext TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS imou_session (
  id TEXT PRIMARY KEY CHECK (id = 'owner'),
  ciphertext TEXT NOT NULL,
  expires_at INTEGER NOT NULL,
  refresh_lock TEXT,
  refresh_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS oauth_handoffs (
  id TEXT PRIMARY KEY,
  claim_hash TEXT NOT NULL,
  ciphertext TEXT NOT NULL,
  token_expires INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  consumed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS webhook_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  event_name TEXT NOT NULL,
  ciphertext TEXT NOT NULL,
  received_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS webhook_events_received ON webhook_events(received_at);
CREATE TABLE IF NOT EXISTS callback_limits (
  id TEXT PRIMARY KEY,
  count INTEGER NOT NULL DEFAULT 0,
  expires_at INTEGER NOT NULL
);
