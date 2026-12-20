CREATE TABLE IF NOT EXISTS account_shared_cameras (
  account_id TEXT PRIMARY KEY,
  ciphertext TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
