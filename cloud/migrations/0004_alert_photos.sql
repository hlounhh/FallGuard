CREATE TABLE account_alert_photos (
 account_id TEXT NOT NULL,
 incident_id TEXT NOT NULL,
 token_hash TEXT PRIMARY KEY,
 ciphertext TEXT NOT NULL,
 expires_at INTEGER NOT NULL,
 UNIQUE(account_id,incident_id)
);
CREATE INDEX account_alert_photos_expiry ON account_alert_photos(expires_at);
