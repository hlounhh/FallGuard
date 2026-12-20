CREATE TABLE IF NOT EXISTS account_shared_incidents (
  account_id TEXT NOT NULL,
  id TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  resolved_at INTEGER,
  ciphertext TEXT NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (account_id, id)
);
CREATE INDEX IF NOT EXISTS shared_incident_time ON account_shared_incidents(account_id, resolved_at, created_at DESC);

INSERT OR IGNORE INTO account_shared_incidents(account_id, id, created_at, resolved_at, ciphertext, updated_at)
SELECT substr(account_id, 5), id, created_at, NULL, ciphertext, created_at
FROM web_incidents
WHERE account_id LIKE 'web:%';
