from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Offer:
    id: str
    buyer_id: int
    seller_id: int               # 0 = recipient is not yet bound
    gift_url: str
    gift_name: str
    gift_number: int
    price_stars: int            # legacy compatibility; meaningful for STARS only
    created_at: int
    expires_at: int
    status: str
    decided_at: int | None
    currency: str = 'STARS'
    amount: str = ''
    item_title: str = ''
    secret_hash: str = ''
    buyer_username: str = ''
    buyer_first_name: str = ''
    language: str = 'RU'


class Store:
    def __init__(self, database_path: Path):
        self.path = database_path
        self.lock = asyncio.Lock()
        self.inline_draft_lock = asyncio.Lock()
        self.conn: sqlite3.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('PRAGMA busy_timeout=5000')
        self.conn.executescript('''
            CREATE TABLE IF NOT EXISTS offers (
                id TEXT PRIMARY KEY,
                buyer_id INTEGER NOT NULL,
                seller_id INTEGER NOT NULL,
                gift_url TEXT NOT NULL,
                gift_name TEXT NOT NULL,
                gift_number INTEGER NOT NULL,
                price_stars INTEGER NOT NULL CHECK(price_stars > 0),
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                decided_at INTEGER,
                currency TEXT NOT NULL DEFAULT 'STARS',
                amount TEXT NOT NULL DEFAULT '',
                item_title TEXT NOT NULL DEFAULT '',
                secret_hash TEXT NOT NULL DEFAULT '',
                buyer_username TEXT NOT NULL DEFAULT '',
                buyer_first_name TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT 'RU'
            );
            CREATE INDEX IF NOT EXISTS idx_offers_buyer ON offers(buyer_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS offer_team (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS offer_bans (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS known_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS user_languages (
                user_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL CHECK(language IN ('ru','en'))
            );
            CREATE TABLE IF NOT EXISTS custom_emojis (
                role TEXT PRIMARY KEY,
                emoji_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inline_offer_drafts (
                buyer_id INTEGER NOT NULL,
                query_hash TEXT NOT NULL,
                offer_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (buyer_id, query_hash)
            );
            CREATE TABLE IF NOT EXISTS inline_messages (
                inline_message_id TEXT PRIMARY KEY,
                offer_id TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_inline_messages_offer ON inline_messages(offer_id);
        ''')
        # Migrate the previous forwarding bot's SQLite database without deleting offers.
        existing = {r[1] for r in self.conn.execute('PRAGMA table_info(offers)')}
        for column, ddl in {
            'currency': "TEXT NOT NULL DEFAULT 'STARS'",
            'amount': "TEXT NOT NULL DEFAULT ''",
            'item_title': "TEXT NOT NULL DEFAULT ''",
            'secret_hash': "TEXT NOT NULL DEFAULT ''",
            'buyer_username': "TEXT NOT NULL DEFAULT ''",
            'buyer_first_name': "TEXT NOT NULL DEFAULT ''",
            'language': "TEXT NOT NULL DEFAULT 'RU'",
        }.items():
            if column not in existing:
                self.conn.execute(f'ALTER TABLE offers ADD COLUMN {column} {ddl}')
        self.conn.commit()

    async def set_user_language(self, user_id: int, language: str) -> None:
        language = language.lower()
        if language not in ('ru', 'en'):
            raise ValueError('language must be ru or en')
        async with self.lock:
            assert self.conn is not None
            self.conn.execute(
                'INSERT INTO user_languages(user_id, language) VALUES (?, ?) '
                'ON CONFLICT(user_id) DO UPDATE SET language=excluded.language',
                (user_id, language))
            self.conn.commit()

    async def get_user_language(self, user_id: int) -> str | None:
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute(
                'SELECT language FROM user_languages WHERE user_id=?', (user_id,)).fetchone()
            return str(row['language']) if row else None

    async def is_team_member(self, user_id: int) -> bool:
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT 1 FROM offer_team WHERE user_id=?', (user_id,)).fetchone()
            return bool(row)

    async def add_team_member(self, user_id: int, username: str = '') -> None:
        username = (username or '').lstrip('@')[:32]
        async with self.lock:
            assert self.conn is not None
            self.conn.execute('INSERT INTO offer_team(user_id,username) VALUES (?,?) '
                              'ON CONFLICT(user_id) DO UPDATE SET username=excluded.username',
                              (user_id, username))
            self.conn.commit()

    async def remove_team_member(self, user_id: int) -> None:
        async with self.lock:
            assert self.conn is not None
            self.conn.execute('DELETE FROM offer_team WHERE user_id=?', (user_id,))
            self.conn.commit()

    async def list_team_members(self) -> list[sqlite3.Row]:
        async with self.lock:
            assert self.conn is not None
            return self.conn.execute('SELECT user_id,username FROM offer_team ORDER BY user_id').fetchall()

    async def find_team_user(self, username: str) -> int | None:
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT user_id FROM offer_team WHERE username=? COLLATE NOCASE',
                                    (username,)).fetchone()
            return int(row['user_id']) if row else None

    async def remember_user(self, user_id: int, username: str = '') -> None:
        username = (username or '').lstrip('@')[:32]
        async with self.lock:
            assert self.conn is not None
            self.conn.execute(
                'INSERT INTO known_users(user_id,username) VALUES (?,?) '
                'ON CONFLICT(user_id) DO UPDATE SET username=excluded.username',
                (user_id, username))
            self.conn.execute('UPDATE offer_team SET username=? WHERE user_id=?',
                              (username, user_id))
            self.conn.execute('UPDATE offer_bans SET username=? WHERE user_id=?',
                              (username, user_id))
            self.conn.commit()

    async def find_known_user(self, username: str) -> int | None:
        username = username.lstrip('@')
        async with self.lock:
            assert self.conn is not None
            for table in ('known_users', 'offer_team', 'offer_bans'):
                row = self.conn.execute(
                    f'SELECT user_id FROM {table} WHERE username=? COLLATE NOCASE',
                    (username,)).fetchone()
                if row:
                    return int(row['user_id'])
            return None

    async def is_offer_banned(self, user_id: int) -> bool:
        async with self.lock:
            assert self.conn is not None
            return self.conn.execute('SELECT 1 FROM offer_bans WHERE user_id=?',
                                     (user_id,)).fetchone() is not None

    async def ban_offers(self, user_id: int) -> None:
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT username FROM known_users WHERE user_id=?',
                                    (user_id,)).fetchone()
            username = row['username'] if row else ''
            self.conn.execute('INSERT INTO offer_bans(user_id,username) VALUES (?,?) '
                              'ON CONFLICT(user_id) DO UPDATE SET username=excluded.username',
                              (user_id, username))
            self.conn.execute('DELETE FROM offer_team WHERE user_id=?', (user_id,))
            self.conn.commit()

    async def unban_offers(self, user_id: int) -> None:
        async with self.lock:
            assert self.conn is not None
            self.conn.execute('DELETE FROM offer_bans WHERE user_id=?', (user_id,))
            self.conn.commit()

    async def clear_offer_team(self) -> list[int]:
        async with self.lock:
            assert self.conn is not None
            rows = self.conn.execute('SELECT user_id FROM offer_team').fetchall()
            ids = [int(r['user_id']) for r in rows]
            self.conn.execute('DELETE FROM offer_team')
            self.conn.commit()
            return ids

    async def close(self) -> None:
        async with self.lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None

    async def expire(self) -> int:
        async with self.lock:
            assert self.conn is not None
            now = int(time.time())
            cur = self.conn.execute('''UPDATE offers SET status='EXPIRED', decided_at=?
                WHERE status='ACTIVE' AND expires_at<=?''', (now, now))
            self.conn.commit()
            return cur.rowcount

    async def create(self, *, buyer_id: int, item_title: str, gift_url: str,
                     amount: str, currency: str, duration_hours: int,
                     gift_name: str = '', gift_number: int = 0,
                     buyer_username: str = '', buyer_first_name: str = '',
                     language: str = 'RU') -> tuple[Offer, str]:
        currency = str(currency).upper()
        if currency not in ('STARS', 'GRAM', 'TON'):
            raise ValueError('unsupported currency')
        # TON is a legacy display label for this project's GRAM offers.
        if currency == 'TON':
            currency = 'GRAM'
        language = str(language).upper()
        if language not in ('RU', 'EN', 'UA', 'KI', 'AR'):
            raise ValueError('unsupported language')
        now = int(time.time())
        secret = secrets.token_urlsafe(32)
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        legacy_stars = int(amount) if currency == 'STARS' else 1
        offer = Offer(
            id=secrets.token_urlsafe(14), buyer_id=buyer_id, seller_id=0,
            gift_url=gift_url, gift_name=gift_name, gift_number=gift_number,
            price_stars=legacy_stars, created_at=now,
            expires_at=now + duration_hours * 3600, status='ACTIVE',
            decided_at=None, currency=currency, amount=amount,
            item_title=item_title, secret_hash=secret_hash,
            buyer_username=(buyer_username or '').lstrip('@')[:32],
            buyer_first_name=(buyer_first_name or '')[:128],
            language=language,
        )
        async with self.lock:
            assert self.conn is not None
            self.conn.execute('''INSERT INTO offers
                (id,buyer_id,seller_id,gift_url,gift_name,gift_number,price_stars,
                 created_at,expires_at,status,decided_at,currency,amount,item_title,secret_hash,
                 buyer_username,buyer_first_name,language)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (offer.id, offer.buyer_id, offer.seller_id, offer.gift_url,
                 offer.gift_name, offer.gift_number, offer.price_stars,
                 offer.created_at, offer.expires_at, offer.status, None,
                 offer.currency, offer.amount, offer.item_title, offer.secret_hash,
                 offer.buyer_username, offer.buyer_first_name, offer.language))
            self.conn.commit()
        return offer, secret

    async def get_or_create_inline_offer(self, *, buyer_id: int, item_title: str,
                                         gift_url: str, gift_name: str, amount: str,
                                         currency: str, language: str,
                                         duration_hours: int, buyer_username: str = '',
                                         buyer_first_name: str = '') -> Offer:
        """Stable offer for one inline query; no duplicate on repeated Telegram updates."""
        signature = '\n'.join((gift_url or gift_name, amount, currency, language))
        query_hash = hashlib.sha256(signature.encode('utf-8')).hexdigest()
        # Distinct lock avoids deadlock in create(), which already uses self.lock.
        async with self.inline_draft_lock:
            async with self.lock:
                assert self.conn is not None
                row = self.conn.execute('''SELECT o.* FROM inline_offer_drafts d
                      JOIN offers o ON o.id=d.offer_id
                      WHERE d.buyer_id=? AND d.query_hash=?''',
                      (buyer_id, query_hash)).fetchone()
                if row and row['status'] == 'ACTIVE' and row['expires_at'] > time.time():
                    return self._to_offer(row)
            offer, secret = await self.create(
                buyer_id=buyer_id, item_title=item_title, gift_url=gift_url,
                gift_name=gift_name, amount=amount, currency=currency,
                language=language, duration_hours=duration_hours,
                buyer_username=buyer_username, buyer_first_name=buyer_first_name,
            )
            del secret
            async with self.lock:
                assert self.conn is not None
                self.conn.execute('''INSERT INTO inline_offer_drafts
                    (buyer_id, query_hash, offer_id, created_at) VALUES (?, ?, ?, ?)
                    ON CONFLICT(buyer_id, query_hash) DO UPDATE SET
                    offer_id=excluded.offer_id, created_at=excluded.created_at''',
                    (buyer_id, query_hash, offer.id, int(time.time())))
                self.conn.execute('DELETE FROM inline_offer_drafts WHERE created_at < ?',
                                  (int(time.time()) - 86400,))
                self.conn.commit()
            return offer

    async def save_buyer_profile(self, offer_id: str, buyer_id: int, *,
                                 username: str = '', first_name: str = '') -> bool:
        """Update only the original buyer's identity, never recipient identity."""
        username = (username or '').lstrip('@')[:32]
        first_name = (first_name or '')[:128]
        async with self.lock:
            assert self.conn is not None
            cur = self.conn.execute(
                "UPDATE offers SET buyer_username=CASE WHEN ? != '' THEN ? ELSE buyer_username END, "
                "buyer_first_name=CASE WHEN ? != '' THEN ? ELSE buyer_first_name END "
                "WHERE id=? AND buyer_id=?",
                (username, username, first_name, first_name, offer_id, buyer_id),
            )
            self.conn.commit()
            return bool(cur.rowcount)

    def _to_offer(self, row: sqlite3.Row | None) -> Offer | None:
        return Offer(**dict(row)) if row is not None else None

    async def add_inline_message(self, offer_id: str, inline_message_id: str) -> bool:
        # Telegram inline message ID, not chat message ID.
        if not inline_message_id or len(inline_message_id) > 512:
            return False
        async with self.lock:
            assert self.conn is not None
            exists = self.conn.execute('SELECT 1 FROM offers WHERE id=?', (offer_id,)).fetchone()
            if not exists:
                return False
            self.conn.execute('''INSERT OR IGNORE INTO inline_messages
                (inline_message_id, offer_id, created_at) VALUES (?, ?, ?)''',
                (inline_message_id, offer_id, int(time.time())))
            self.conn.commit()
            return True

    async def list_inline_messages(self, offer_id: str) -> list[str]:
        async with self.lock:
            assert self.conn is not None
            rows = self.conn.execute(
                'SELECT inline_message_id FROM inline_messages WHERE offer_id=?',
                (offer_id,)).fetchall()
            return [r['inline_message_id'] for r in rows]

    async def get(self, offer_id: str) -> Offer | None:
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT * FROM offers WHERE id=?', (offer_id,)).fetchone()
            return self._to_offer(row)

    async def get_by_secret(self, key: str) -> Offer | None:
        if not key or len(key) > 200:
            return None
        digest = hashlib.sha256(key.encode()).hexdigest()
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT * FROM offers WHERE secret_hash=?', (digest,)).fetchone()
            return self._to_offer(row)

    async def list_buyer(self, buyer_id: int, limit: int = 10) -> list[Offer]:
        async with self.lock:
            assert self.conn is not None
            rows = self.conn.execute('''SELECT * FROM offers WHERE buyer_id=?
                ORDER BY created_at DESC LIMIT ?''', (buyer_id, limit)).fetchall()
            return [self._to_offer(r) for r in rows]

    async def get_emojis(self) -> dict[str, str]:
        async with self.lock:
            assert self.conn is not None
            return {row['role']: row['emoji_id'] for row in self.conn.execute(
                'SELECT role,emoji_id FROM custom_emojis')}

    async def save_emojis(self, values: dict[str, str]) -> None:
        async with self.lock:
            assert self.conn is not None
            for role, eid in values.items():
                if role not in ('gift', 'price', 'clock') or not eid.isdigit() or len(eid) > 30:
                    raise ValueError('Invalid custom emoji')
                self.conn.execute('INSERT INTO custom_emojis(role,emoji_id) VALUES(?,?) '
                                  'ON CONFLICT(role) DO UPDATE SET emoji_id=excluded.emoji_id',
                                  (role, eid))
            self.conn.commit()

    async def act(self, offer_id: str, actor_id: int, action: str) -> tuple[str, Offer | None]:
        if action not in ('ACCEPTED', 'DECLINED', 'CANCELLED'):
            raise ValueError('invalid action')
        await self.expire()
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT * FROM offers WHERE id=?', (offer_id,)).fetchone()
            if not row:
                return 'NOT_FOUND', None
            offer = self._to_offer(row)
            if offer.status != 'ACTIVE':
                return 'ALREADY_DONE', offer
            if action == 'CANCELLED':
                if actor_id != offer.buyer_id:
                    return 'FORBIDDEN', offer
                new_seller_id = offer.seller_id
            else:
                if actor_id == offer.buyer_id or (offer.seller_id not in (0, actor_id)):
                    return 'FORBIDDEN', offer
                # The first recipient to confirm becomes the recipient of this offer.
                new_seller_id = actor_id if offer.seller_id == 0 else offer.seller_id
            now = int(time.time())
            cur = self.conn.execute('''UPDATE offers SET status=?, seller_id=?, decided_at=?
                WHERE id=? AND status='ACTIVE' AND expires_at>?''',
                (action, new_seller_id, now, offer.id, now))
            self.conn.commit()
            if not cur.rowcount:
                return 'ALREADY_DONE', offer
            row = self.conn.execute('SELECT * FROM offers WHERE id=?', (offer_id,)).fetchone()
            return 'OK', self._to_offer(row)

    async def confirm_transfer(self, offer_id: str, actor_id: int) -> tuple[str, Offer | None]:
        """Finalize only after independent, positive NFT ownership verification."""
        async with self.lock:
            assert self.conn is not None
            row = self.conn.execute('SELECT * FROM offers WHERE id=?', (offer_id,)).fetchone()
            if not row:
                return 'NOT_FOUND', None
            offer = self._to_offer(row)
            if offer.seller_id != actor_id or offer.status != 'ACCEPTED':
                return 'FORBIDDEN', offer
            now = int(time.time())
            cur = self.conn.execute(
                "UPDATE offers SET status='TRANSFER_CONFIRMED', decided_at=? "
                "WHERE id=? AND status='ACCEPTED' AND seller_id=?",
                (now, offer_id, actor_id),
            )
            self.conn.commit()
            if not cur.rowcount:
                return 'ALREADY_DONE', offer
            return 'OK', self._to_offer(self.conn.execute('SELECT * FROM offers WHERE id=?', (offer_id,)).fetchone())
