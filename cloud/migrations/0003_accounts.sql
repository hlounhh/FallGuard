CREATE TABLE account_imou_session (
 id TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, expires_at INTEGER NOT NULL,
 refresh_lock TEXT, refresh_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE account_provider_config(id TEXT PRIMARY KEY,ciphertext TEXT NOT NULL,updated_at INTEGER NOT NULL);
CREATE TABLE account_zalo_recipients (
 account_id TEXT NOT NULL, id TEXT NOT NULL, ciphertext TEXT NOT NULL, linked_at INTEGER NOT NULL,
 PRIMARY KEY(account_id,id)
);
CREATE TABLE account_zalo_deliveries (
 account_id TEXT NOT NULL, incident_id TEXT NOT NULL, recipient_id TEXT NOT NULL,
 state TEXT NOT NULL, created_at INTEGER NOT NULL,
 PRIMARY KEY(account_id,incident_id,recipient_id)
);
ALTER TABLE zalo_pairings ADD COLUMN account_id TEXT NOT NULL DEFAULT 'owner';
ALTER TABLE webhook_events ADD COLUMN account_id TEXT NOT NULL DEFAULT 'owner';
CREATE INDEX webhook_events_account_cursor ON webhook_events(account_id,seq);
CREATE TABLE account_adoptions(account_id TEXT PRIMARY KEY, adopted_at INTEGER NOT NULL);

INSERT INTO account_imou_session SELECT * FROM imou_session;
INSERT INTO account_zalo_recipients SELECT 'owner',id,ciphertext,linked_at FROM zalo_recipients;
INSERT INTO account_zalo_deliveries SELECT 'owner',incident_id,recipient_id,state,created_at FROM zalo_deliveries;
