CREATE TABLE IF NOT EXISTS twilio_webhook_tokens (
  token TEXT PRIMARY KEY,
  account_id TEXT NOT NULL,
  incident_id TEXT NOT NULL,
  recipient_id TEXT NOT NULL,
  message_ciphertext TEXT,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_twilio_webhook_expires ON twilio_webhook_tokens(expires_at);
