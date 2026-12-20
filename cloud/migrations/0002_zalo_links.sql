CREATE TABLE IF NOT EXISTS zalo_pairings (
  code_hash TEXT PRIMARY KEY,
  expires_at INTEGER NOT NULL,
  claimed_at INTEGER,
  recipient_hash TEXT
);
CREATE TABLE IF NOT EXISTS zalo_recipients (
  id TEXT PRIMARY KEY,
  ciphertext TEXT NOT NULL,
  linked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS zalo_deliveries (
  incident_id TEXT NOT NULL,
  recipient_id TEXT NOT NULL,
  state TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (incident_id,recipient_id)
);
