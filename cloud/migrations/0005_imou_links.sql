CREATE TABLE imou_links (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL,
 state_hash TEXT NOT NULL,
 device_id TEXT,
 state TEXT NOT NULL DEFAULT 'pending',
 error TEXT NOT NULL DEFAULT '',
 expires_at INTEGER NOT NULL
);
CREATE INDEX imou_links_account ON imou_links(account_id, expires_at);
