"""SQLite registry for constructor users, mirrors and admin audit events."""
from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path


class Registry:
    """Small synchronous registry; all calls are short and run on one event loop."""

    def __init__(self, database_path: Path) -> None:
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA foreign_keys=ON")

        self._create_schema()

    def _create_schema(self) -> None:
        """Create the platform tables and indexes if this is a first launch."""
        self.db.executescript(
            """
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
                PRIMARY KEY (mirror_id, update_id)
            );

            CREATE INDEX IF NOT EXISTS idx_mirrors_owner
                ON mirrors(owner_telegram_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mirrors_status
                ON mirrors(is_active, is_suspended);
            CREATE INDEX IF NOT EXISTS idx_admin_logs_target
                ON admin_logs(target_id, created_at DESC);
            """
        )
        self.db.commit()

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------
    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------
    def upsert_user(self, telegram_user) -> None:
        now = int(time.time())
        self.db.execute(
            """
            INSERT INTO users (telegram_id, username, first_name, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name
            """,
            (
                telegram_user.id,
                telegram_user.username or "",
                telegram_user.first_name or "",
                now,
            ),
        )
        self.db.commit()

    def user(self, telegram_id: int):
        return self.db.execute(
            "SELECT * FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()

    def all_users(self):
        return self.db.execute(
            """
            SELECT users.*,
                (SELECT COUNT(*) FROM mirrors
                 WHERE mirrors.owner_telegram_id = users.telegram_id) AS mirror_count
            FROM users
            ORDER BY created_at DESC
            """
        ).fetchall()

    # ------------------------------------------------------------------
    # Mirror registrations
    # ------------------------------------------------------------------
    def add_mirror(
        self,
        owner_telegram_id: int,
        bot,
        encrypted_token: str,
        webhook_secret: str,
        webhook_path: str,
    ) -> str:
        mirror_id = secrets.token_urlsafe(12)
        now = int(time.time())
        self.db.execute(
            """
            INSERT INTO mirrors (
                id, owner_telegram_id, bot_id, bot_username, bot_name,
                encrypted_token, webhook_secret, created_at, webhook_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mirror_id,
                owner_telegram_id,
                bot.id,
                bot.username or "",
                bot.first_name or "",
                encrypted_token,
                webhook_secret,
                now,
                webhook_path,
            ),
        )
        self.db.commit()
        return mirror_id

    def mirror(self, mirror_id: str):
        return self.db.execute(
            "SELECT * FROM mirrors WHERE id = ?",
            (mirror_id,),
        ).fetchone()

    def by_path(self, webhook_path: str):
        return self.db.execute(
            "SELECT * FROM mirrors WHERE webhook_path = ?",
            (webhook_path,),
        ).fetchone()

    def list_owner(self, owner_telegram_id: int):
        return self.db.execute(
            """
            SELECT * FROM mirrors
            WHERE owner_telegram_id = ?
            ORDER BY created_at DESC
            """,
            (owner_telegram_id,),
        ).fetchall()

    def all_mirrors(self):
        return self.db.execute(
            """
            SELECT mirrors.*, users.username AS owner_username
            FROM mirrors
            LEFT JOIN users ON users.telegram_id = mirrors.owner_telegram_id
            ORDER BY mirrors.created_at DESC
            """
        ).fetchall()

    def update_status(
        self,
        mirror_id: str,
        *,
        active: bool | None = None,
        suspended: bool | None = None,
        admin: bool = False,
    ) -> None:
        row = self.mirror(mirror_id)
        if row is None:
            return

        new_active = row["is_active"] if active is None else int(active)
        new_suspended = row["is_suspended"] if suspended is None else int(suspended)
        suspended_by_admin = (
            int(admin) if suspended is not None else row["suspended_by_admin"]
        )

        self.db.execute(
            """
            UPDATE mirrors
            SET is_active = ?, is_suspended = ?, suspended_by_admin = ?
            WHERE id = ?
            """,
            (new_active, new_suspended, suspended_by_admin, mirror_id),
        )
        self.db.commit()

    def delete_mirror(self, mirror_id: str) -> None:
        self.db.execute("DELETE FROM mirrors WHERE id = ?", (mirror_id,))
        self.db.commit()

    # ------------------------------------------------------------------
    # Webhook update de-duplication and counters
    # ------------------------------------------------------------------
    def is_processed(self, mirror_id: str, update_id: int) -> bool:
        row = self.db.execute(
            """
            SELECT 1 FROM processed_updates
            WHERE mirror_id = ? AND update_id = ?
            """,
            (mirror_id, update_id),
        ).fetchone()
        return row is not None

    def mark_update(self, mirror_id: str, update_id: int) -> bool:
        now = int(time.time())
        try:
            self.db.execute(
                "INSERT INTO processed_updates (mirror_id, update_id) VALUES (?, ?)",
                (mirror_id, update_id),
            )
        except sqlite3.IntegrityError:
            return False

        self.db.execute(
            """
            UPDATE mirrors
            SET total_updates = total_updates + 1,
                last_activity = ?,
                last_update_id = MAX(last_update_id, ?)
            WHERE id = ?
            """,
            (now, update_id, mirror_id),
        )

        # Keep only the latest 10,000 update IDs per mirror to bound DB growth.
        self.db.execute(
            """
            DELETE FROM processed_updates
            WHERE mirror_id = ? AND update_id NOT IN (
                SELECT update_id FROM processed_updates
                WHERE mirror_id = ?
                ORDER BY update_id DESC LIMIT 10000
            )
            """,
            (mirror_id, mirror_id),
        )
        self.db.commit()
        return True

    # ------------------------------------------------------------------
    # Admin audit log and statistics
    # ------------------------------------------------------------------
    def log(self, admin_id: int, action: str, target_id, description: str) -> None:
        self.db.execute(
            """
            INSERT INTO admin_logs (admin_id, action, target_id, description, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (admin_id, action, str(target_id), description, int(time.time())),
        )
        self.db.commit()

    def stats(self) -> dict[str, int]:
        now = int(time.time())

        def count(query: str, args: tuple = ()) -> int:
            return int(self.db.execute(query, args).fetchone()[0])

        return {
            "users": count("SELECT COUNT(*) FROM users"),
            "mirrors": count("SELECT COUNT(*) FROM mirrors"),
            "active": count(
                "SELECT COUNT(*) FROM mirrors WHERE is_active = 1 AND is_suspended = 0"
            ),
            "suspended": count(
                "SELECT COUNT(*) FROM mirrors WHERE is_suspended = 1"
            ),
            "blocked": count("SELECT COUNT(*) FROM users WHERE is_blocked = 1"),
            "24h": count(
                "SELECT COUNT(*) FROM users WHERE created_at >= ?", (now - 86400,)
            ),
            "7d": count(
                "SELECT COUNT(*) FROM users WHERE created_at >= ?", (now - 604800,)
            ),
            "30d": count(
                "SELECT COUNT(*) FROM users WHERE created_at >= ?", (now - 2592000,)
            ),
        }

    # ------------------------------------------------------------------
    # User and mirror moderation
    # ------------------------------------------------------------------
    def block(self, telegram_id: int, reason: str) -> None:
        self.db.execute(
            "UPDATE users SET is_blocked = 1, block_reason = ? WHERE telegram_id = ?",
            (reason, telegram_id),
        )
        self.db.execute(
            """
            UPDATE mirrors
            SET is_suspended = 1, is_active = 0
            WHERE owner_telegram_id = ?
            """,
            (telegram_id,),
        )
        self.db.commit()

    def unblock(self, telegram_id: int) -> None:
        self.db.execute(
            "UPDATE users SET is_blocked = 0, block_reason = '' WHERE telegram_id = ?",
            (telegram_id,),
        )
        # Mirrors suspended separately by the platform admin remain suspended.
        self.db.execute(
            """
            UPDATE mirrors SET is_suspended = 0
            WHERE owner_telegram_id = ? AND suspended_by_admin = 0
            """,
            (telegram_id,),
        )
        self.db.commit()
