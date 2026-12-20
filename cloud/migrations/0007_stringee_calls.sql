CREATE TABLE IF NOT EXISTS account_call_deliveries (
  account_id TEXT NOT NULL,
  incident_id TEXT NOT NULL,
  recipient_id TEXT NOT NULL,
  phone_ciphertext TEXT NOT NULL,
  contact_name TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 3,
  next_retry_at INTEGER,
  last_call_id TEXT,
  last_call_status TEXT,
  end_cause TEXT,
  answer_duration INTEGER NOT NULL DEFAULT 0,
  duration INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (account_id, incident_id, recipient_id)
);
CREATE INDEX IF NOT EXISTS idx_call_retries ON account_call_deliveries(state, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_call_id ON account_call_deliveries(last_call_id);
