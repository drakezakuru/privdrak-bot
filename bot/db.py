from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id       INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    language_code TEXT,
    lang        TEXT,
    terms_accepted_at INTEGER,
    referred_by INTEGER,
    referral_rewarded INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    title_en    TEXT NOT NULL DEFAULT '',
    days        INTEGER NOT NULL,
    period      TEXT NOT NULL DEFAULT 'onetime',
    price       INTEGER NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'rub',
    stars_amount INTEGER NOT NULL DEFAULT 0,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid         TEXT UNIQUE,
    external_id  TEXT,
    user_id      INTEGER NOT NULL,
    plan_id      INTEGER NOT NULL,
    provider     TEXT NOT NULL DEFAULT 'tribute',
    status       TEXT NOT NULL DEFAULT 'pending',
    amount       INTEGER NOT NULL,
    currency     TEXT NOT NULL,
    charge_amount TEXT,
    charge_currency TEXT,
    period       TEXT NOT NULL DEFAULT 'onetime',
    payment_url  TEXT,
    webapp_url   TEXT,
    auto_renew   INTEGER NOT NULL DEFAULT 1,
    canceled_at  INTEGER,
    promo_code   TEXT,
    discount_percent INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL,
    paid_at      INTEGER,
    FOREIGN KEY (user_id) REFERENCES users(tg_id),
    FOREIGN KEY (plan_id) REFERENCES plans(id)
);

CREATE TABLE IF NOT EXISTS entitlements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    order_id        INTEGER,
    payment_id      INTEGER,
    source          TEXT NOT NULL,
    starts_at       INTEGER NOT NULL,
    ends_at         INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
    reminder_3d_sent INTEGER NOT NULL DEFAULT 0,
    reminder_1d_sent INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(tg_id),
    FOREIGN KEY (order_id) REFERENCES orders(id),
    FOREIGN KEY (payment_id) REFERENCES payments(id)
);

CREATE TABLE IF NOT EXISTS payments (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    provider_payment_id TEXT NOT NULL,
    order_id            INTEGER,
    user_id             INTEGER NOT NULL,
    amount              TEXT NOT NULL,
    currency            TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'succeeded',
    applied             INTEGER NOT NULL DEFAULT 0,
    outcome             TEXT,
    created_at          INTEGER NOT NULL,
    UNIQUE (provider, provider_payment_id)
);

CREATE TABLE IF NOT EXISTS refunds (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    provider      TEXT NOT NULL,
    refund_id     TEXT NOT NULL,
    order_id      INTEGER,
    payment_id    INTEGER,
    entitlement_id INTEGER,
    user_id       INTEGER NOT NULL,
    amount        TEXT NOT NULL,
    currency      TEXT NOT NULL,
    days_revoked  INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    UNIQUE (provider, refund_id)
);

CREATE TABLE IF NOT EXISTS crypto_payments (
    txid       TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    plan_id    INTEGER NOT NULL,
    coin       TEXT NOT NULL,
    chain      TEXT NOT NULL,
    amount     TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS crypto_requests (
    user_id    INTEGER NOT NULL,
    plan_id    INTEGER NOT NULL,
    coin       TEXT NOT NULL,
    chain      TEXT NOT NULL,
    amount     TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, plan_id)
);

CREATE TABLE IF NOT EXISTS members (
    user_id             INTEGER PRIMARY KEY,
    origin              TEXT NOT NULL DEFAULT 'unknown',
    invite_link         TEXT,
    in_chat             INTEGER NOT NULL DEFAULT 0,
    joined_at           INTEGER,
    last_invite_sent_at INTEGER,
    access_revoked_at   INTEGER,
    kicked_by_bot       INTEGER NOT NULL DEFAULT 0,
    updated_at          INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS invite_links (
    link       TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    used_at    INTEGER
);

CREATE TABLE IF NOT EXISTS processed_events (
    provider    TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    PRIMARY KEY (provider, event_id)
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS referrals (
    referred_id INTEGER PRIMARY KEY,
    referrer_id INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    rewarded_at INTEGER,
    bonus_days  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS promo_codes (
    code       TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    value      INTEGER NOT NULL,
    max_uses   INTEGER NOT NULL DEFAULT 0,
    uses       INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1,
    expires_at INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS promo_redemptions (
    code       TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    value      INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (code, user_id)
);

CREATE TABLE IF NOT EXISTS user_promo (
    user_id    INTEGER PRIMARY KEY,
    code       TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS teaser_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL,
    preview           TEXT NOT NULL,
    created_at        INTEGER NOT NULL,
    source_chat_id    INTEGER,
    source_message_id INTEGER
);

CREATE TABLE IF NOT EXISTS teaser_drafts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL,
    text              TEXT NOT NULL,
    source_text       TEXT NOT NULL DEFAULT '',
    source_chat_id    INTEGER,
    source_message_id INTEGER,
    status            TEXT NOT NULL DEFAULT 'pending',
    created_at        INTEGER NOT NULL,
    approved_by       INTEGER,
    approved_at       INTEGER
);

CREATE TABLE IF NOT EXISTS key_offers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    title_en    TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    description_en TEXT NOT NULL DEFAULT '',
    price       TEXT NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    payments    TEXT NOT NULL DEFAULT '',
    secret      TEXT NOT NULL DEFAULT '',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(tg_id),
    purchase     TEXT NOT NULL,
    checkout     TEXT NOT NULL CHECK(checkout IN ('bot','tribute','reported_tribute','unknown')),
    bought_at    INTEGER NOT NULL,
    days         INTEGER NOT NULL,
    rating       INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
    username     TEXT,
    show_purchase INTEGER NOT NULL DEFAULT 0,
    show_status  INTEGER NOT NULL DEFAULT 0,
    body         TEXT NOT NULL DEFAULT '',
    photo        TEXT,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK(status IN ('pending','approved','removed')),
    created_at   INTEGER NOT NULL,
    decided_at   INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_review_author ON reviews(user_id)
    WHERE status != 'removed';
CREATE INDEX IF NOT EXISTS idx_reviews_feed ON reviews(status, decided_at, id);

CREATE INDEX IF NOT EXISTS idx_entitlements_user
    ON entitlements (user_id, status, ends_at);
CREATE INDEX IF NOT EXISTS idx_entitlements_order
    ON entitlements (order_id, source);
CREATE INDEX IF NOT EXISTS idx_payments_order
    ON payments (order_id);
CREATE INDEX IF NOT EXISTS idx_orders_user
    ON orders (user_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_uuid
    ON orders (uuid);
CREATE INDEX IF NOT EXISTS idx_members_origin
    ON members (origin, in_chat);
CREATE INDEX IF NOT EXISTS idx_key_offers_active
    ON key_offers (active, id);
"""


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("database is not connected")
        return self._conn

    async def connect(self) -> None:
        if self.path != ":memory:":
            parent = Path(self.path).parent
            parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(parent, 0o700)
        self._conn = await aiosqlite.connect(self.path)
        if self.path != ":memory:":
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.executescript(SCHEMA)
        await self._migrate()
        await self._conn.commit()

    async def _migrate(self) -> None:
        cursor = await self.conn.execute("PRAGMA table_info(plans)")
        plan_columns = {row[1] for row in await cursor.fetchall()}
        if "stars_amount" not in plan_columns:
            await self.conn.execute(
                "ALTER TABLE plans ADD COLUMN stars_amount INTEGER NOT NULL DEFAULT 0"
            )
        if "title_en" not in plan_columns:
            await self.conn.execute(
                "ALTER TABLE plans ADD COLUMN title_en TEXT NOT NULL DEFAULT ''"
            )

        cursor = await self.conn.execute("PRAGMA table_info(key_offers)")
        key_offer_columns = {row[1] for row in await cursor.fetchall()}
        if "title_en" not in key_offer_columns:
            await self.conn.execute(
                "ALTER TABLE key_offers ADD COLUMN title_en TEXT NOT NULL DEFAULT ''"
            )
        if "description_en" not in key_offer_columns:
            await self.conn.execute(
                "ALTER TABLE key_offers "
                "ADD COLUMN description_en TEXT NOT NULL DEFAULT ''"
            )

        cursor = await self.conn.execute("PRAGMA table_info(orders)")
        order_columns = {row[1] for row in await cursor.fetchall()}
        for column, ddl in (
            ("external_id", "ALTER TABLE orders ADD COLUMN external_id TEXT"),
            ("charge_amount", "ALTER TABLE orders ADD COLUMN charge_amount TEXT"),
            ("charge_currency", "ALTER TABLE orders ADD COLUMN charge_currency TEXT"),
            ("canceled_at", "ALTER TABLE orders ADD COLUMN canceled_at INTEGER"),
            ("promo_code", "ALTER TABLE orders ADD COLUMN promo_code TEXT"),
            (
                "discount_percent",
                "ALTER TABLE orders ADD COLUMN discount_percent INTEGER NOT NULL DEFAULT 0",
            ),
        ):
            if column not in order_columns:
                await self.conn.execute(ddl)

        cursor = await self.conn.execute("PRAGMA table_info(users)")
        user_columns = {row[1] for row in await cursor.fetchall()}
        if "language_code" not in user_columns:
            await self.conn.execute("ALTER TABLE users ADD COLUMN language_code TEXT")
        if "lang" not in user_columns:
            await self.conn.execute("ALTER TABLE users ADD COLUMN lang TEXT")
        if "terms_accepted_at" not in user_columns:
            await self.conn.execute(
                "ALTER TABLE users ADD COLUMN terms_accepted_at INTEGER"
            )
        for column, ddl in (
            ("referred_by", "ALTER TABLE users ADD COLUMN referred_by INTEGER"),
            (
                "referral_rewarded",
                "ALTER TABLE users ADD COLUMN referral_rewarded INTEGER NOT NULL DEFAULT 0",
            ),
        ):
            if column not in user_columns:
                await self.conn.execute(ddl)

        cursor = await self.conn.execute("PRAGMA table_info(entitlements)")
        entitlement_columns = {row[1] for row in await cursor.fetchall()}
        if "payment_id" not in entitlement_columns:
            await self.conn.execute(
                "ALTER TABLE entitlements ADD COLUMN payment_id INTEGER"
            )

        cursor = await self.conn.execute("PRAGMA table_info(members)")
        member_columns = {row[1] for row in await cursor.fetchall()}
        if "access_revoked_at" not in member_columns:
            await self.conn.execute(
                "ALTER TABLE members ADD COLUMN access_revoked_at INTEGER"
            )
        if "kicked_by_bot" not in member_columns:
            await self.conn.execute(
                "ALTER TABLE members ADD COLUMN kicked_by_bot INTEGER NOT NULL DEFAULT 0"
            )
        if "last_join_notice_at" not in member_columns:
            await self.conn.execute(
                "ALTER TABLE members ADD COLUMN last_join_notice_at INTEGER"
            )
        if "welcomed_at" not in member_columns:
            await self.conn.execute(
                "ALTER TABLE members ADD COLUMN welcomed_at INTEGER"
            )

        cursor = await self.conn.execute("PRAGMA table_info(crypto_requests)")
        crypto_request_columns = {row[1] for row in await cursor.fetchall()}
        if "notified_at" not in crypto_request_columns:
            await self.conn.execute(
                "ALTER TABLE crypto_requests ADD COLUMN notified_at INTEGER"
            )

        cursor = await self.conn.execute("PRAGMA table_info(teaser_events)")
        teaser_columns = {row[1] for row in await cursor.fetchall()}
        if "source_chat_id" not in teaser_columns:
            await self.conn.execute(
                "ALTER TABLE teaser_events ADD COLUMN source_chat_id INTEGER"
            )
        if "source_message_id" not in teaser_columns:
            await self.conn.execute(
                "ALTER TABLE teaser_events ADD COLUMN source_message_id INTEGER"
            )

        cursor = await self.conn.execute("PRAGMA table_info(key_offers)")
        key_offer_columns = {row[1] for row in await cursor.fetchall()}
        if "secret" not in key_offer_columns:
            await self.conn.execute(
                "ALTER TABLE key_offers ADD COLUMN secret TEXT NOT NULL DEFAULT ''"
            )

        await self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_entitlements_payment "
            "ON entitlements (payment_id) WHERE payment_id IS NOT NULL"
        )
        await self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orders_external ON orders (provider, external_id)"
        )
        await self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_teaser_source "
            "ON teaser_events (source_chat_id, source_message_id) "
            "WHERE source_message_id IS NOT NULL"
        )
        await self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_teaser_draft_source "
            "ON teaser_drafts (source_chat_id, source_message_id) "
            "WHERE source_message_id IS NOT NULL"
        )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def execute(self, sql: str, params: tuple | list = ()) -> tuple[int | None, int]:
        """Execute one statement and return (lastrowid, rowcount)."""
        async with self._lock:
            cursor = await self.conn.execute(sql, params)
            await self.conn.commit()
            return cursor.lastrowid, cursor.rowcount

    async def execute_returning(self, sql: str, params: tuple) -> aiosqlite.Row | None:
        """Commit a conditional write and return the one row it changed, if any."""
        async with self._lock:
            async with self.conn.execute(sql, params) as cursor:
                row = await cursor.fetchone()
            await self.conn.commit()
            return row

    async def executemany(self, sql: str, rows: list[tuple]) -> int:
        async with self._lock:
            cursor = await self.conn.executemany(sql, rows)
            await self.conn.commit()
            return cursor.rowcount

    async def fetchone(self, sql: str, params: tuple | list = ()) -> aiosqlite.Row | None:
        async with self._lock:
            cursor = await self.conn.execute(sql, params)
            return await cursor.fetchone()

    async def fetchall(self, sql: str, params: tuple | list = ()) -> list[aiosqlite.Row]:
        async with self._lock:
            cursor = await self.conn.execute(sql, params)
            return list(await cursor.fetchall())

    async def scalar(self, sql: str, params: tuple | list = ()):
        row = await self.fetchone(sql, params)
        return None if row is None else row[0]
