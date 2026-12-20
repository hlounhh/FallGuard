CREATE TABLE IF NOT EXISTS account_sms_deliveries (
  account_id TEXT NOT NULL,
  incident_id TEXT NOT NULL,
  recipient_id TEXT NOT NULL,
  phone_ciphertext TEXT NOT NULL,
  contact_name TEXT NOT NULL DEFAULT '',
  message_id TEXT,
  state TEXT NOT NULL DEFAULT 'pending',
  delivery_status TEXT,
  delivery_message TEXT,
  confirmed INTEGER NOT NULL DEFAULT 0,
  checks INTEGER NOT NULL DEFAULT 0,
  next_check_at INTEGER,
  last_error TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  delivered_at INTEGER,
  PRIMARY KEY (account_id, incident_id, recipient_id)
);
CREATE INDEX IF NOT EXISTS idx_sms_message_id ON account_sms_deliveries(message_id);
CREATE INDEX IF NOT EXISTS idx_sms_checks ON account_sms_deliveries(state, next_check_at);
