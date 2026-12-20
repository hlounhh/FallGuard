CREATE TABLE IF NOT EXISTS web_account_settings (
	account_id TEXT NOT NULL,
	kind TEXT NOT NULL CHECK (kind IN ('ai', 'ui')),
	ciphertext TEXT NOT NULL,
	PRIMARY KEY (account_id, kind)
);

CREATE TABLE IF NOT EXISTS web_rate_limits (
	bucket TEXT PRIMARY KEY,
	expires_at INTEGER NOT NULL,
	hits INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS web_rate_expiry ON web_rate_limits(expires_at);

CREATE TABLE IF NOT EXISTS web_incidents (
	account_id TEXT NOT NULL,
	id TEXT NOT NULL,
	created_at INTEGER NOT NULL,
	ciphertext TEXT NOT NULL,
	PRIMARY KEY (account_id, id)
);
CREATE INDEX IF NOT EXISTS web_incident_time ON web_incidents(account_id, created_at DESC);
