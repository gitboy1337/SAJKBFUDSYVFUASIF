CREATE TABLE IF NOT EXISTS users (
  telegram_id INTEGER PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  first_name TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  is_blocked INTEGER NOT NULL DEFAULT 0,
  block_reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS mirrors (
  id TEXT PRIMARY KEY,
  owner_telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
  bot_id INTEGER NOT NULL UNIQUE,
  bot_username TEXT NOT NULL,
  bot_name TEXT NOT NULL,
  encrypted_token TEXT NOT NULL,
  webhook_secret TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 0,
  is_suspended INTEGER NOT NULL DEFAULT 0,
  suspended_by_admin INTEGER NOT NULL DEFAULT 0,
  total_updates INTEGER NOT NULL DEFAULT 0,
  last_activity INTEGER,
  last_update_id INTEGER NOT NULL DEFAULT 0,
  webhook_path TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_mirrors_owner ON mirrors(owner_telegram_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_mirrors_status ON mirrors(is_active, is_suspended);
CREATE TABLE IF NOT EXISTS admin_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  admin_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  target_id TEXT NOT NULL,
  description TEXT NOT NULL,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_updates (
  mirror_id TEXT NOT NULL REFERENCES mirrors(id) ON DELETE CASCADE,
  update_id INTEGER NOT NULL,
  PRIMARY KEY(mirror_id, update_id)
);
