from __future__ import annotations

import json

import aiosqlite

from .db import Database
from .domain import now_ts


async def upsert_user(
    db: Database,
    tg_id: int,
    username: str | None,
    first_name: str | None,
    language_code: str | None = None,
) -> None:
    await db.execute(
        """
        INSERT INTO users (tg_id, username, first_name, language_code, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(tg_id) DO UPDATE SET
            username = COALESCE(excluded.username, users.username),
            first_name = COALESCE(excluded.first_name, users.first_name),
            language_code = COALESCE(excluded.language_code, users.language_code)
        """,
        (tg_id, username, first_name, language_code, now_ts()),
    )


async def get_user(db: Database, tg_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM users WHERE tg_id = ?", (tg_id,))


async def set_user_lang(db: Database, tg_id: int, lang: str) -> None:
    await db.execute(
        "UPDATE users SET lang = ? WHERE tg_id = ?",
        ("en" if lang == "en" else "ru", tg_id),
    )


async def set_terms_accepted(db: Database, tg_id: int) -> None:
    await db.execute(
        "UPDATE users SET terms_accepted_at = ? WHERE tg_id = ?",
        (now_ts(), tg_id),
    )


async def terms_accepted(db: Database, tg_id: int) -> bool:
    row = await get_user(db, tg_id)
    return bool(row is not None and row["terms_accepted_at"])


async def list_plans(db: Database, *, active_only: bool = True) -> list[aiosqlite.Row]:
    where = "WHERE active = 1" if active_only else ""
    return await db.fetchall(
        f"SELECT * FROM plans {where} ORDER BY price ASC, id ASC"
    )


async def get_plan(db: Database, plan_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM plans WHERE id = ?", (plan_id,))


async def get_plan_by_code(db: Database, code: str) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM plans WHERE code = ?", (code,))


async def add_plan(
    db: Database,
    *,
    code: str,
    title: str,
    days: int,
    period: str,
    price: int,
    currency: str,
    stars_amount: int = 0,
    title_en: str = "",
) -> int:
    lastrowid, _ = await db.execute(
        """
        INSERT INTO plans
            (code, title, title_en, days, period, price, currency, stars_amount, active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(code) DO UPDATE SET
            title = excluded.title,
            title_en = excluded.title_en,
            days = excluded.days,
            period = excluded.period,
            price = excluded.price,
            currency = excluded.currency,
            stars_amount = excluded.stars_amount,
            active = 1
        """,
        (
            code,
            title,
            title_en,
            days,
            period,
            price,
            currency,
            stars_amount,
            now_ts(),
        ),
    )
    return int(lastrowid or 0)


async def list_key_offers(
    db: Database, *, active_only: bool = True
) -> list[aiosqlite.Row]:
    where = "WHERE active = 1" if active_only else ""
    return await db.fetchall(f"SELECT * FROM key_offers {where} ORDER BY id ASC")


async def get_key_offer(db: Database, offer_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM key_offers WHERE id = ?", (offer_id,))


async def add_key_offer(
    db: Database,
    *,
    title: str,
    price: str,
    currency: str = "USD",
    description: str = "",
    payments: str = "",
    secret: str = "",
    title_en: str = "",
    description_en: str = "",
) -> int:
    lastrowid, _ = await db.execute(
        """
        INSERT INTO key_offers
            (title, title_en, description, description_en, price, currency,
             payments, secret, active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            title,
            title_en,
            description,
            description_en,
            price,
            currency.upper(),
            payments,
            secret,
            now_ts(),
        ),
    )
    return int(lastrowid or 0)


async def deactivate_key_offer(db: Database, offer_id: int) -> bool:
    _, changes = await db.execute(
        "UPDATE key_offers SET active = 0 WHERE id = ?", (offer_id,)
    )
    return changes > 0


async def activate_key_offer(db: Database, offer_id: int) -> bool:
    _, changes = await db.execute(
        "UPDATE key_offers SET active = 1 WHERE id = ?", (offer_id,)
    )
    return changes > 0


async def mark_key_offer_sold(db: Database, offer_id: int) -> bool:
    """Mark a single-stock key as sold (atomic: only once)."""
    _, changes = await db.execute(
        "UPDATE key_offers SET active = 0 WHERE id = ? AND active = 1",
        (offer_id,),
    )
    return changes > 0


async def update_key_offer(
    db: Database,
    offer_id: int,
    *,
    title: str,
    description: str,
    price: str,
    currency: str,
    payments: str | None = None,
    secret: str | None = None,
    title_en: str | None = None,
    description_en: str | None = None,
) -> bool:
    _, changes = await db.execute(
        """
        UPDATE key_offers
        SET title = ?, description = ?, price = ?, currency = ?,
            payments = COALESCE(?, payments),
            secret = COALESCE(?, secret),
            title_en = COALESCE(?, title_en),
            description_en = COALESCE(?, description_en)
        WHERE id = ?
        """,
        (
            title,
            description,
            price,
            currency.upper(),
            payments,
            secret,
            title_en,
            description_en,
            offer_id,
        ),
    )
    return changes > 0


async def count_key_offers(db: Database, *, active_only: bool = True) -> int:
    where = "WHERE active = 1" if active_only else ""
    row = await db.fetchone(f"SELECT COUNT(*) AS n FROM key_offers {where}")
    return int(row["n"]) if row is not None else 0


async def set_plan_stars(db: Database, code: str, stars_amount: int) -> bool:
    _, rowcount = await db.execute(
        "UPDATE plans SET stars_amount = ? WHERE code = ?", (stars_amount, code)
    )
    return rowcount > 0


async def deactivate_plan(db: Database, code: str) -> bool:
    _, rowcount = await db.execute("UPDATE plans SET active = 0 WHERE code = ?", (code,))
    return rowcount > 0


async def create_order(
    db: Database,
    *,
    user_id: int,
    plan_id: int,
    amount: int,
    currency: str,
    period: str,
    provider: str = "tribute",
    promo_code: str | None = None,
    discount_percent: int = 0,
    auto_renew: bool = True,
) -> int:
    lastrowid, _ = await db.execute(
        """
        INSERT INTO orders
            (user_id, plan_id, provider, amount, currency, period, promo_code,
             discount_percent, auto_renew, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """,
        (
            user_id,
            plan_id,
            provider,
            amount,
            currency,
            period,
            promo_code,
            discount_percent,
            1 if auto_renew else 0,
            now_ts(),
        ),
    )
    if lastrowid is None:
        raise RuntimeError("failed to create order")
    return int(lastrowid)


async def set_order_tribute(
    db: Database,
    *,
    order_id: int,
    uuid: str,
    payment_url: str | None,
    webapp_url: str | None,
) -> None:
    await db.execute(
        "UPDATE orders SET uuid = ?, payment_url = ?, webapp_url = ? WHERE id = ?",
        (uuid, payment_url, webapp_url, order_id),
    )


async def set_order_uuid(db: Database, *, order_id: int, uuid: str) -> None:
    await db.execute("UPDATE orders SET uuid = ? WHERE id = ?", (uuid, order_id))


async def set_order_external(
    db: Database,
    *,
    order_id: int,
    provider: str,
    external_id: str,
    payment_url: str | None,
    webapp_url: str | None = None,
    charge_amount: str,
    charge_currency: str,
) -> None:
    await db.execute(
        """
        UPDATE orders
        SET provider = ?, external_id = ?, payment_url = ?, webapp_url = ?,
            charge_amount = ?, charge_currency = ?
        WHERE id = ?
        """,
        (
            provider,
            external_id,
            payment_url,
            webapp_url,
            charge_amount,
            charge_currency,
            order_id,
        ),
    )


async def get_order_by_external(
    db: Database, *, provider: str, external_id: str
) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM orders WHERE provider = ? AND external_id = ? ORDER BY id DESC LIMIT 1",
        (provider, external_id),
    )


async def get_order_by_uuid(db: Database, uuid: str) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM orders WHERE uuid = ?", (uuid,))


async def get_order_by_id(db: Database, order_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM orders WHERE id = ?", (order_id,))


async def get_latest_pending_order(db: Database, user_id: int) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM orders WHERE user_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
        (user_id,),
    )


async def list_pending_orders(
    db: Database, *, created_after: int, limit: int = 50
) -> list[aiosqlite.Row]:
    return await db.fetchall(
        """
        SELECT * FROM orders
        WHERE status = 'pending' AND external_id IS NOT NULL AND created_at >= ?
        ORDER BY created_at ASC
        LIMIT ?
        """,
        (created_after, limit),
    )


async def set_order_status(db: Database, order_id: int, status: str) -> None:
    paid_at = now_ts() if status == "paid" else None
    if paid_at is None:
        await db.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))
    else:
        await db.execute(
            "UPDATE orders SET status = ?, paid_at = COALESCE(paid_at, ?) WHERE id = ?",
            (status, paid_at, order_id),
        )


async def set_order_auto_renew(db: Database, order_id: int, enabled: bool) -> None:
    canceled_at = None if enabled else now_ts()
    await db.execute(
        "UPDATE orders SET auto_renew = ?, canceled_at = ? WHERE id = ?",
        (1 if enabled else 0, canceled_at, order_id),
    )


async def get_latest_paid_order(db: Database, user_id: int) -> aiosqlite.Row | None:
    return await db.fetchone(
        """
        SELECT o.*, p.title AS plan_title, p.days AS plan_days, p.code AS plan_code
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE o.user_id = ? AND o.status = 'paid'
        ORDER BY o.id DESC
        LIMIT 1
        """,
        (user_id,),
    )


async def has_paid_subscription(db: Database, user_id: int) -> bool:
    """True if the user has ever paid for private-channel access (not a key)."""
    row = await db.fetchone(
        """
        SELECT 1
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE o.user_id = ? AND o.status = 'paid'
          AND COALESCE(p.period, '') != 'onetime'
          AND COALESCE(p.code, '') NOT LIKE 'key_%'
        LIMIT 1
        """,
        (user_id,),
    )
    return row is not None


async def get_latest_tribute_subscription(
    db: Database, user_id: int
) -> aiosqlite.Row | None:
    return await db.fetchone(
        """
        SELECT o.*, p.title AS plan_title, p.days AS plan_days, p.code AS plan_code
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE o.user_id = ? AND o.status = 'paid'
          AND o.provider = 'tribute' AND o.period != 'onetime'
          AND o.uuid IS NOT NULL
        ORDER BY o.id DESC
        LIMIT 1
        """,
        (user_id,),
    )


async def upsert_entitlement(
    db: Database,
    *,
    user_id: int,
    order_id: int,
    source: str,
    ends_at: int,
) -> aiosqlite.Row:
    existing = await db.fetchone(
        "SELECT * FROM entitlements WHERE order_id = ? AND source = ? ORDER BY id DESC LIMIT 1",
        (order_id, source),
    )
    now = now_ts()
    if existing is None:
        lastrowid, _ = await db.execute(
            """
            INSERT INTO entitlements
                (user_id, order_id, source, starts_at, ends_at, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?)
            """,
            (user_id, order_id, source, now, ends_at, now),
        )
        row = await db.fetchone("SELECT * FROM entitlements WHERE id = ?", (lastrowid,))
    else:
        new_end = max(int(existing["ends_at"]), ends_at)
        await db.execute(
            """
            UPDATE entitlements
            SET ends_at = ?, status = 'active',
                reminder_3d_sent = CASE WHEN ? > ends_at THEN 0 ELSE reminder_3d_sent END,
                reminder_1d_sent = CASE WHEN ? > ends_at THEN 0 ELSE reminder_1d_sent END
            WHERE id = ?
            """,
            (new_end, new_end, new_end, existing["id"]),
        )
        row = await db.fetchone("SELECT * FROM entitlements WHERE id = ?", (existing["id"],))
    if row is None:
        raise RuntimeError("failed to upsert entitlement")
    return row


async def create_manual_entitlement(
    db: Database, *, user_id: int, days: int, admin_id: int
) -> aiosqlite.Row:
    now = now_ts()
    current = await access_until(db, user_id)
    ends_at = max(now, current) + days * 86_400
    lastrowid, _ = await db.execute(
        """
        INSERT INTO entitlements
            (user_id, order_id, payment_id, source, starts_at, ends_at, status, created_at)
        VALUES (?, NULL, NULL, 'manual', ?, ?, 'active', ?)
        """,
        (user_id, now, ends_at, now),
    )
    row = await db.fetchone("SELECT * FROM entitlements WHERE id = ?", (lastrowid,))
    if row is None:
        raise RuntimeError("failed to create manual entitlement")
    return row


async def record_payment(
    db: Database,
    *,
    provider: str,
    provider_payment_id: str,
    order_id: int,
    user_id: int,
    amount: str,
    currency: str,
) -> tuple[aiosqlite.Row, bool]:
    """Insert a payment exactly once; return (row, inserted)."""
    _, rowcount = await db.execute(
        """
        INSERT OR IGNORE INTO payments
            (provider, provider_payment_id, order_id, user_id, amount, currency,
             status, applied, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'succeeded', 0, ?)
        """,
        (
            provider,
            provider_payment_id,
            order_id,
            user_id,
            amount,
            currency,
            now_ts(),
        ),
    )
    row = await db.fetchone(
        "SELECT * FROM payments WHERE provider = ? AND provider_payment_id = ?",
        (provider, provider_payment_id),
    )
    if row is None:
        raise RuntimeError("failed to record payment")
    return row, rowcount == 1


async def entitlement_by_payment(db: Database, payment_id: int) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM entitlements WHERE payment_id = ? ORDER BY id DESC LIMIT 1",
        (payment_id,),
    )


async def create_entitlement_for_payment(
    db: Database,
    *,
    user_id: int,
    order_id: int,
    payment_id: int,
    source: str,
    ends_at: int,
    starts_at: int | None = None,
) -> aiosqlite.Row:
    now = now_ts()
    period_start = starts_at if starts_at is not None else now
    lastrowid, _ = await db.execute(
        """
        INSERT INTO entitlements
            (user_id, order_id, payment_id, source, starts_at, ends_at, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
        """,
        (user_id, order_id, payment_id, source, period_start, ends_at, now),
    )
    row = await db.fetchone("SELECT * FROM entitlements WHERE id = ?", (lastrowid,))
    if row is None:
        raise RuntimeError("failed to create entitlement")
    return row


async def mark_payment_applied(
    db: Database, payment_id: int, outcome: str = "applied"
) -> None:
    await db.execute(
        "UPDATE payments SET applied = 1, outcome = ? WHERE id = ?",
        (outcome, payment_id),
    )


async def mark_access_revoked(db: Database, *, user_id: int) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, access_revoked_at, kicked_by_bot, updated_at)
        VALUES (?, 'unknown', ?, 1, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            access_revoked_at = excluded.access_revoked_at,
            in_chat = 0,
            kicked_by_bot = 1,
            updated_at = excluded.updated_at
        """,
        (user_id, now, now),
    )


async def clear_bot_kick(db: Database, *, user_id: int) -> None:
    await db.execute(
        "UPDATE members SET kicked_by_bot = 0 WHERE user_id = ?", (user_id,)
    )


async def clear_access_revoked(db: Database, *, user_id: int) -> None:
    await db.execute(
        "UPDATE members SET access_revoked_at = NULL WHERE user_id = ?", (user_id,)
    )


async def access_until(db: Database, user_id: int) -> int:
    value = await db.scalar(
        """
        SELECT COALESCE(MAX(ends_at), 0)
        FROM entitlements
        WHERE user_id = ? AND status = 'active'
        """,
        (user_id,),
    )
    return int(value or 0)


async def revoke_order_entitlement(db: Database, order_id: int) -> int:
    _, rowcount = await db.execute(
        "UPDATE entitlements SET status = 'revoked' WHERE order_id = ? AND status = 'active'",
        (order_id,),
    )
    return rowcount


async def record_refund(
    db: Database,
    *,
    provider: str,
    refund_id: str,
    order_id: int,
    payment_id: int | None,
    entitlement_id: int | None,
    user_id: int,
    amount: str,
    currency: str,
    days_revoked: int,
) -> tuple[aiosqlite.Row, bool]:
    """Insert a refund in the ledger once; return (row, inserted)."""
    _, rowcount = await db.execute(
        """
        INSERT OR IGNORE INTO refunds
            (provider, refund_id, order_id, payment_id, entitlement_id, user_id,
             amount, currency, days_revoked, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            provider,
            refund_id,
            order_id,
            payment_id,
            entitlement_id,
            user_id,
            amount,
            currency,
            days_revoked,
            now_ts(),
        ),
    )
    row = await db.fetchone(
        "SELECT * FROM refunds WHERE provider = ? AND refund_id = ?",
        (provider, refund_id),
    )
    if row is None:
        raise RuntimeError("failed to record refund")
    return row, rowcount == 1


async def get_refund(db: Database, *, provider: str, refund_id: str) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM refunds WHERE provider = ? AND refund_id = ?",
        (provider, refund_id),
    )


async def update_refund_details(
    db: Database,
    *,
    refund_row_id: int,
    payment_id: int | None,
    entitlement_id: int | None,
    days_revoked: int,
) -> None:
    await db.execute(
        """
        UPDATE refunds
        SET payment_id = ?, entitlement_id = ?, days_revoked = ?
        WHERE id = ?
        """,
        (payment_id, entitlement_id, days_revoked, refund_row_id),
    )


async def claim_crypto_payment(
    db: Database,
    *,
    txid: str,
    user_id: int,
    plan_id: int,
    coin: str,
    chain: str,
    amount: str,
) -> bool:
    _, rowcount = await db.execute(
        "INSERT OR IGNORE INTO crypto_payments "
        "(txid, user_id, plan_id, coin, chain, amount, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (txid, user_id, plan_id, coin, chain, amount, now_ts()),
    )
    return rowcount > 0


async def save_crypto_request(
    db: Database,
    *,
    user_id: int,
    plan_id: int,
    coin: str,
    chain: str,
    amount: str,
) -> None:
    await db.execute(
        """
        INSERT INTO crypto_requests
            (user_id, plan_id, coin, chain, amount, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'pending', ?)
        ON CONFLICT(user_id, plan_id) DO UPDATE SET
            coin = excluded.coin,
            chain = excluded.chain,
            amount = excluded.amount,
            status = 'pending',
            notified_at = NULL,
            created_at = excluded.created_at
        """,
        (user_id, plan_id, coin.upper(), chain.upper(), amount, now_ts()),
    )


async def get_crypto_request(
    db: Database, *, user_id: int, plan_id: int
) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM crypto_requests WHERE user_id = ? AND plan_id = ?",
        (user_id, plan_id),
    )


async def list_pending_crypto_requests(
    db: Database, *, max_age_seconds: int = 86_400, limit: int = 100
) -> list[aiosqlite.Row]:
    return await db.fetchall(
        """
        SELECT * FROM crypto_requests
        WHERE status = 'pending' AND created_at >= ?
        ORDER BY created_at
        LIMIT ?
        """,
        (now_ts() - max_age_seconds, limit),
    )


async def mark_crypto_request_paid(
    db: Database, *, user_id: int, plan_id: int
) -> None:
    await db.execute(
        "UPDATE crypto_requests SET status = 'paid' "
        "WHERE user_id = ? AND plan_id = ?",
        (user_id, plan_id),
    )


async def mark_crypto_request_notified(
    db: Database, *, user_id: int, plan_id: int
) -> None:
    await db.execute(
        "UPDATE crypto_requests SET notified_at = ? "
        "WHERE user_id = ? AND plan_id = ? AND notified_at IS NULL",
        (now_ts(), user_id, plan_id),
    )


async def expire_crypto_requests(db: Database, *, ttl_seconds: int) -> int:
    _, rowcount = await db.execute(
        "UPDATE crypto_requests SET status = 'expired' "
        "WHERE status = 'pending' AND created_at < ?",
        (now_ts() - ttl_seconds,),
    )
    return rowcount


async def revoke_single_paid_period(
    db: Database, *, order_id: int, payment_id: int | None = None
) -> tuple[int | None, int | None, int, int]:
    """Revoke only one paid period (entitlement) for an order.

    Returns (entitlement_id, payment_id, days_revoked, remaining_active_on_order).
    If a later active entitlement was stacked on top of the revoked one, shifts it
    down by the revoked period's duration so other paid periods remain intact.
    """
    target: aiosqlite.Row | None = None
    if payment_id is not None:
        target = await db.fetchone(
            "SELECT * FROM entitlements WHERE payment_id = ? AND status = 'active' LIMIT 1",
            (payment_id,),
        )
    if target is None:
        target = await db.fetchone(
            """
            SELECT * FROM entitlements
            WHERE order_id = ? AND status = 'active'
            ORDER BY ends_at DESC, id DESC
            LIMIT 1
            """,
            (order_id,),
        )
    if target is None:
        return None, None, 0, 0

    ent_id = int(target["id"])
    ent_payment_id = int(target["payment_id"]) if target["payment_id"] is not None else None
    user_id = int(target["user_id"])
    starts_at = int(target["starts_at"])
    ends_at = int(target["ends_at"])
    duration = max(0, ends_at - starts_at)
    days_revoked = max(1, round(duration / 86_400)) if duration > 0 else 0

    await db.execute(
        "UPDATE entitlements SET status = 'revoked' WHERE id = ?",
        (ent_id,),
    )
    if duration > 0:
        await db.execute(
            """
            UPDATE entitlements
            SET starts_at = MAX(0, starts_at - ?),
                ends_at = MAX(0, ends_at - ?)
            WHERE user_id = ? AND status = 'active' AND id != ? AND ends_at > ?
            """,
            (duration, duration, user_id, ent_id, ends_at),
        )

    remaining = int(
        await db.scalar(
            "SELECT COUNT(*) FROM entitlements WHERE order_id = ? AND status = 'active'",
            (order_id,),
        )
        or 0
    )
    return ent_id, ent_payment_id, days_revoked, remaining


async def revoke_user_entitlements(db: Database, user_id: int) -> int:
    _, rowcount = await db.execute(
        "UPDATE entitlements SET status = 'revoked' WHERE user_id = ? AND status = 'active'",
        (user_id,),
    )
    return rowcount


async def list_active_access(db: Database) -> list[aiosqlite.Row]:
    return await db.fetchall(
        """
        SELECT e.user_id,
               MAX(e.ends_at) AS access_until,
               COALESCE(m.origin, 'unknown') AS origin,
               COALESCE(m.in_chat, 0) AS in_chat,
               m.last_invite_sent_at,
               m.access_revoked_at
        FROM entitlements e
        LEFT JOIN members m ON m.user_id = e.user_id
        WHERE e.status = 'active'
        GROUP BY e.user_id
        HAVING MAX(e.ends_at) > 0
        ORDER BY access_until ASC
        """
    )


async def list_members_without_access(db: Database) -> list[aiosqlite.Row]:
    """Known members in the chat whose tracked access has expired or never existed."""
    return await db.fetchall(
        """
        SELECT m.user_id, m.origin, m.joined_at, m.access_revoked_at,
               u.username, u.first_name,
               (SELECT MAX(e.ends_at) FROM entitlements e
                WHERE e.user_id = m.user_id) AS last_end
        FROM members m
        LEFT JOIN users u ON u.tg_id = m.user_id
        WHERE m.in_chat = 1
          AND NOT EXISTS (
              SELECT 1 FROM entitlements e
              WHERE e.user_id = m.user_id
                AND e.status = 'active'
                AND e.ends_at > ?
          )
        ORDER BY m.joined_at ASC, m.user_id ASC
        """,
        (now_ts(),),
    )


async def list_buyers(
    db: Database, *, limit: int = 10, offset: int = 0
) -> list[aiosqlite.Row]:
    """All users with at least one non-revoked entitlement, active first."""
    now = now_ts()
    return await db.fetchall(
        """
        SELECT e.user_id,
               MAX(e.ends_at) AS access_until,
               u.username,
               u.first_name,
               COALESCE(m.origin, 'unknown') AS origin,
               COALESCE(m.in_chat, 0) AS in_chat,
               COUNT(e.id) AS periods
        FROM entitlements e
        LEFT JOIN users u ON u.tg_id = e.user_id
        LEFT JOIN members m ON m.user_id = e.user_id
        WHERE e.status = 'active'
        GROUP BY e.user_id
        HAVING MAX(e.ends_at) > 0
        ORDER BY (MAX(e.ends_at) > ?) DESC, MAX(e.ends_at) DESC
        LIMIT ? OFFSET ?
        """,
        (now, limit, offset),
    )


async def count_buyers(db: Database) -> int:
    value = await db.scalar(
        "SELECT COUNT(DISTINCT user_id) FROM entitlements WHERE status = 'active'"
    )
    return int(value or 0)


async def get_member(db: Database, user_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM members WHERE user_id = ?", (user_id,))


async def upsert_member_join(
    db: Database, *, user_id: int, origin: str, invite_link: str | None
) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, invite_link, in_chat, joined_at, kicked_by_bot, updated_at)
        VALUES (?, ?, ?, 1, ?, 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            origin = excluded.origin,
            invite_link = excluded.invite_link,
            in_chat = 1,
            joined_at = excluded.joined_at,
            kicked_by_bot = 0,
            updated_at = excluded.updated_at
        """,
        (user_id, origin, invite_link, now, now),
    )


async def set_member_presence(db: Database, *, user_id: int, in_chat: bool) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, in_chat, updated_at)
        VALUES (?, 'unknown', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            in_chat = excluded.in_chat,
            updated_at = excluded.updated_at
        """,
        (user_id, 1 if in_chat else 0, now),
    )


async def set_member_origin(db: Database, *, user_id: int, origin: str) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            origin = excluded.origin,
            updated_at = excluded.updated_at
        """,
        (user_id, origin, now),
    )


async def mark_join_notified(db: Database, *, user_id: int) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, last_join_notice_at, updated_at)
        VALUES (?, 'unknown', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            last_join_notice_at = excluded.last_join_notice_at,
            updated_at = excluded.updated_at
        """,
        (user_id, now, now),
    )


async def mark_welcomed(db: Database, *, user_id: int) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, welcomed_at, updated_at)
        VALUES (?, 'unknown', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            welcomed_at = excluded.welcomed_at,
            updated_at = excluded.updated_at
        """,
        (user_id, now, now),
    )


async def get_setting(db: Database, key: str) -> str | None:
    value = await db.scalar("SELECT value FROM bot_settings WHERE key = ?", (key,))
    return str(value) if value is not None else None


async def set_setting(db: Database, key: str, value: str) -> None:
    await db.execute(
        """
        INSERT INTO bot_settings (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (key, value, now_ts()),
    )


async def schedule_plan_prices(
    db: Database, prices: dict[str, int], *, effective_at: int
) -> None:
    """Store a one-off plan price update applied by the reconcile loop."""
    clean = {
        str(code): int(price)
        for code, price in prices.items()
        if int(price) > 0
    }
    await set_setting(db, "scheduled_plan_prices", json.dumps(clean, sort_keys=True))
    await set_setting(db, "scheduled_plan_prices_at", str(int(effective_at)))


async def apply_scheduled_plan_prices(db: Database) -> dict[str, int] | None:
    """Apply the scheduled prices once their timestamp has passed."""
    raw = await get_setting(db, "scheduled_plan_prices")
    raw_at = await get_setting(db, "scheduled_plan_prices_at")
    if not raw or not raw_at:
        return None
    try:
        effective_at = int(raw_at)
    except (TypeError, ValueError):
        return None
    if now_ts() < effective_at:
        return None
    try:
        prices = json.loads(raw)
    except (TypeError, ValueError):
        await db.execute(
            "DELETE FROM bot_settings WHERE key IN "
            "('scheduled_plan_prices', 'scheduled_plan_prices_at')"
        )
        return None
    applied: dict[str, int] = {}
    for code, price in prices.items():
        try:
            value = int(price)
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        await db.execute(
            "UPDATE plans SET price = ? WHERE code = ?", (value, str(code))
        )
        applied[str(code)] = value
    await db.execute(
        "DELETE FROM bot_settings WHERE key IN "
        "('scheduled_plan_prices', 'scheduled_plan_prices_at')"
    )
    return applied


async def mark_invite_sent(db: Database, *, user_id: int) -> None:
    now = now_ts()
    await db.execute(
        """
        INSERT INTO members (user_id, origin, last_invite_sent_at, updated_at)
        VALUES (?, 'unknown', ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            last_invite_sent_at = excluded.last_invite_sent_at,
            updated_at = excluded.updated_at
        """,
        (user_id, now, now),
    )


async def add_invite_link(db: Database, *, link: str, user_id: int) -> None:
    await db.execute(
        "INSERT OR REPLACE INTO invite_links (link, user_id, created_at, used_at) VALUES (?, ?, ?, NULL)",
        (link, user_id, now_ts()),
    )


async def get_invite_owner(db: Database, link: str) -> int | None:
    value = await db.scalar("SELECT user_id FROM invite_links WHERE link = ?", (link,))
    return int(value) if value is not None else None


async def mark_link_used(db: Database, link: str) -> None:
    await db.execute(
        "UPDATE invite_links SET used_at = ? WHERE link = ? AND used_at IS NULL",
        (now_ts(), link),
    )


async def claim_event(
    db: Database, *, provider: str, event_id: str, event_type: str
) -> bool:
    _, rowcount = await db.execute(
        """
        INSERT OR IGNORE INTO processed_events (provider, event_id, event_type, received_at)
        VALUES (?, ?, ?, ?)
        """,
        (provider, event_id, event_type, now_ts()),
    )
    return rowcount == 1


async def stats(db: Database) -> dict[str, object]:
    users = int(await db.scalar("SELECT COUNT(*) FROM users") or 0)
    members = int(await db.scalar("SELECT COUNT(*) FROM members WHERE in_chat = 1") or 0)
    active = int(
        await db.scalar(
            """
            SELECT COUNT(DISTINCT user_id) FROM entitlements
            WHERE status = 'active' AND ends_at > ?
            """,
            (now_ts(),),
        )
        or 0
    )
    paid_orders = int(await db.scalar("SELECT COUNT(*) FROM orders WHERE status = 'paid'") or 0)
    auto_renew_orders = int(
        await db.scalar(
            "SELECT COUNT(*) FROM orders WHERE status = 'paid' AND auto_renew = 1 AND period != 'onetime'"
        )
        or 0
    )
    canceled_orders = int(
        await db.scalar(
            "SELECT COUNT(*) FROM orders WHERE status = 'paid' AND auto_renew = 0"
        )
        or 0
    )
    revenue = int(
        await db.scalar(
            "SELECT COALESCE(SUM(amount), 0) FROM orders WHERE status = 'paid' AND currency = 'rub'"
        )
        or 0
    )
    pending = int(await db.scalar("SELECT COUNT(*) FROM orders WHERE status = 'pending'") or 0)
    payments_total = int(
        await db.scalar("SELECT COUNT(*) FROM payments WHERE applied = 1") or 0
    )
    refunds_total = int(await db.scalar("SELECT COUNT(*) FROM refunds") or 0)

    provider_rows = await db.fetchall(
        """
        SELECT pm.provider,
               UPPER(pm.currency) AS currency,
               COUNT(*) AS count,
               COALESCE(SUM(CAST(pm.amount AS REAL)), 0) AS total_amount
        FROM payments pm
        LEFT JOIN orders o ON o.id = pm.order_id
        LEFT JOIN plans pl ON pl.id = o.plan_id
        WHERE pm.applied = 1
          AND COALESCE(pl.period, '') != 'onetime'
          AND COALESCE(pl.code, '') NOT LIKE 'key_%'
        GROUP BY pm.provider, UPPER(pm.currency)
        ORDER BY pm.provider ASC, currency ASC
        """
    )
    key_provider_rows = await db.fetchall(
        """
        SELECT pm.provider,
               UPPER(pm.currency) AS currency,
               COUNT(*) AS count,
               COALESCE(SUM(CAST(pm.amount AS REAL)), 0) AS total_amount
        FROM payments pm
        LEFT JOIN orders o ON o.id = pm.order_id
        LEFT JOIN plans pl ON pl.id = o.plan_id
        WHERE pm.applied = 1
          AND (
              COALESCE(pl.period, '') = 'onetime'
              OR COALESCE(pl.code, '') LIKE 'key_%'
          )
        GROUP BY pm.provider, UPPER(pm.currency)
        ORDER BY pm.provider ASC, currency ASC
        """
    )
    refund_rows = await db.fetchall(
        """
        SELECT provider,
               UPPER(currency) AS currency,
               COUNT(*) AS count,
               COALESCE(SUM(CAST(amount AS REAL)), 0) AS total_amount,
               COALESCE(SUM(days_revoked), 0) AS days_revoked
        FROM refunds
        GROUP BY provider, UPPER(currency)
        ORDER BY provider ASC, currency ASC
        """
    )
    return {
        "users": users,
        "members": members,
        "active": active,
        "paid_orders": paid_orders,
        "auto_renew_orders": auto_renew_orders,
        "canceled_orders": canceled_orders,
        "revenue_rub_minor": revenue,
        "pending_orders": pending,
        "payments_total": payments_total,
        "refunds_total": refunds_total,
        "by_provider": [dict(r) for r in provider_rows],
        "keys_by_provider": [dict(r) for r in key_provider_rows],
        "refunds_by_provider": [dict(r) for r in refund_rows],
    }


async def revenue_report(db: Database, since: int | None = None) -> dict[str, object]:
    """Private-channel revenue, optionally limited by a paid_at/created_at cutoff."""
    private = """
        o.status = 'paid'
        AND COALESCE(p.period, '') != 'onetime'
        AND COALESCE(p.code, '') NOT LIKE 'key_%'
    """
    since_sql = ""
    params: list[object] = []
    if since is not None:
        since_sql = " AND COALESCE(o.paid_at, o.created_at) >= ?"
        params.append(since)

    totals = await db.fetchone(
        f"""
        SELECT COUNT(*) AS count,
               COUNT(DISTINCT o.user_id) AS buyers,
               COALESCE(SUM(CASE WHEN LOWER(o.currency) = 'rub'
                                 THEN o.amount ELSE 0 END), 0) AS rub_minor
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE {private}{since_sql}
        """,
        tuple(params),
    )
    by_provider = await db.fetchall(
        f"""
        SELECT o.provider,
               UPPER(COALESCE(o.charge_currency, o.currency)) AS charge_currency,
               COUNT(*) AS count,
               COALESCE(SUM(CASE WHEN LOWER(o.currency) = 'rub'
                                 THEN o.amount ELSE 0 END), 0) AS rub_minor,
               COALESCE(SUM(CAST(o.charge_amount AS REAL)), 0) AS charge_total
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE {private}{since_sql}
        GROUP BY o.provider, charge_currency
        ORDER BY rub_minor DESC
        """,
        tuple(params),
    )
    all_time = await db.fetchone(
        f"""
        SELECT COUNT(*) AS count,
               COALESCE(SUM(CASE WHEN LOWER(o.currency) = 'rub'
                                 THEN o.amount ELSE 0 END), 0) AS rub_minor
        FROM orders o
        LEFT JOIN plans p ON p.id = o.plan_id
        WHERE {private}
        """
    )
    refund_sql = ""
    refund_params: list[object] = []
    if since is not None:
        refund_sql = " WHERE created_at >= ?"
        refund_params.append(since)
    refunds = await db.fetchall(
        f"""
        SELECT provider, UPPER(currency) AS currency, COUNT(*) AS count,
               COALESCE(SUM(CAST(amount AS REAL)), 0) AS total
        FROM refunds{refund_sql}
        GROUP BY provider, UPPER(currency)
        ORDER BY provider ASC
        """,
        tuple(refund_params),
    )

    crypto_since_sql = ""
    crypto_params: list[object] = []
    if since is not None:
        crypto_since_sql = " AND cp.created_at >= ?"
        crypto_params.append(since)
    crypto_filter = """
        COALESCE(p.period, '') != 'onetime'
        AND COALESCE(p.code, '') NOT LIKE 'key_%'
    """
    crypto_totals = await db.fetchone(
        f"""
        SELECT COUNT(*) AS count, COUNT(DISTINCT cp.user_id) AS buyers
        FROM crypto_payments cp
        LEFT JOIN plans p ON p.id = cp.plan_id
        WHERE {crypto_filter}{crypto_since_sql}
        """,
        tuple(crypto_params),
    )
    crypto_by_coin = await db.fetchall(
        f"""
        SELECT UPPER(cp.coin) AS coin, COUNT(*) AS count,
               COALESCE(SUM(CAST(cp.amount AS REAL)), 0) AS total
        FROM crypto_payments cp
        LEFT JOIN plans p ON p.id = cp.plan_id
        WHERE {crypto_filter}{crypto_since_sql}
        GROUP BY UPPER(cp.coin)
        ORDER BY total DESC
        """,
        tuple(crypto_params),
    )
    crypto_all = await db.fetchall(
        f"""
        SELECT UPPER(cp.coin) AS coin,
               COALESCE(SUM(CAST(cp.amount AS REAL)), 0) AS total
        FROM crypto_payments cp
        LEFT JOIN plans p ON p.id = cp.plan_id
        WHERE {crypto_filter}
        GROUP BY UPPER(cp.coin)
        """
    )
    return {
        "count": int(totals["count"]) if totals else 0,
        "buyers": int(totals["buyers"]) if totals else 0,
        "rub_minor": int(totals["rub_minor"]) if totals else 0,
        "all_time_count": int(all_time["count"]) if all_time else 0,
        "all_time_rub_minor": int(all_time["rub_minor"]) if all_time else 0,
        "by_provider": [dict(row) for row in by_provider],
        "refunds": [dict(row) for row in refunds],
        "crypto_count": int(crypto_totals["count"]) if crypto_totals else 0,
        "crypto_buyers": int(crypto_totals["buyers"]) if crypto_totals else 0,
        "crypto_by_coin": [dict(row) for row in crypto_by_coin],
        "crypto_all_by_coin": [dict(row) for row in crypto_all],
    }


async def entitlements_for_user(db: Database, user_id: int) -> list[aiosqlite.Row]:
    return await db.fetchall(
        "SELECT * FROM entitlements WHERE user_id = ? ORDER BY ends_at DESC",
        (user_id,),
    )


# ── referrals ────────────────────────────────────────────────────────────────


async def attach_referral(db: Database, *, referrer_id: int, referred_id: int) -> bool:
    if referrer_id == referred_id:
        return False
    user = await db.fetchone(
        "SELECT referred_by FROM users WHERE tg_id = ?", (referred_id,)
    )
    if user is None or user["referred_by"] is not None:
        return False
    await db.execute(
        "UPDATE users SET referred_by = ? WHERE tg_id = ? AND referred_by IS NULL",
        (referrer_id, referred_id),
    )
    await db.execute(
        """
        INSERT OR IGNORE INTO referrals (referred_id, referrer_id, created_at)
        VALUES (?, ?, ?)
        """,
        (referred_id, referrer_id, now_ts()),
    )
    return True


async def referral_stats(db: Database, referrer_id: int) -> dict[str, int]:
    invited = int(
        await db.scalar("SELECT COUNT(*) FROM referrals WHERE referrer_id = ?", (referrer_id,))
        or 0
    )
    rewarded = int(
        await db.scalar(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ? AND rewarded_at IS NOT NULL",
            (referrer_id,),
        )
        or 0
    )
    bonus = int(
        await db.scalar(
            "SELECT COALESCE(SUM(bonus_days), 0) FROM referrals WHERE referrer_id = ?",
            (referrer_id,),
        )
        or 0
    )
    return {"invited": invited, "rewarded": rewarded, "bonus_days": bonus}


async def reward_referral(db: Database, *, referred_id: int) -> tuple[int, int] | None:
    """Mark the first payment of a referred user and return (referrer_id, bonus_days)."""
    row = await db.fetchone(
        "SELECT * FROM referrals WHERE referred_id = ? AND rewarded_at IS NULL",
        (referred_id,),
    )
    if row is None:
        return None
    if row["referrer_id"] == referred_id:
        return None
    user = await db.fetchone(
        "SELECT referral_rewarded FROM users WHERE tg_id = ?", (referred_id,)
    )
    if user is not None and user["referral_rewarded"]:
        return None
    return int(row["referrer_id"]), 0


async def mark_referral_rewarded(
    db: Database, *, referred_id: int, bonus_days: int
) -> None:
    await db.execute(
        """
        UPDATE referrals SET rewarded_at = ?, bonus_days = ?
        WHERE referred_id = ? AND rewarded_at IS NULL
        """,
        (now_ts(), bonus_days, referred_id),
    )
    await db.execute(
        "UPDATE users SET referral_rewarded = 1 WHERE tg_id = ?", (referred_id,)
    )


# ── promo codes ──────────────────────────────────────────────────────────────


async def add_promo(
    db: Database,
    *,
    code: str,
    kind: str,
    value: int,
    max_uses: int = 0,
    expires_at: int | None = None,
) -> None:
    await db.execute(
        """
        INSERT INTO promo_codes (code, kind, value, max_uses, uses, active, expires_at, created_at)
        VALUES (?, ?, ?, ?, 0, 1, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            kind = excluded.kind,
            value = excluded.value,
            max_uses = excluded.max_uses,
            active = 1,
            expires_at = excluded.expires_at
        """,
        (code.upper(), kind, value, max_uses, expires_at, now_ts()),
    )


async def deactivate_promo(db: Database, code: str) -> bool:
    _, rowcount = await db.execute(
        "UPDATE promo_codes SET active = 0 WHERE code = ?", (code.upper(),)
    )
    return rowcount > 0


async def list_promos(db: Database) -> list[aiosqlite.Row]:
    return await db.fetchall(
        "SELECT * FROM promo_codes ORDER BY active DESC, created_at DESC"
    )


async def get_promo(db: Database, code: str) -> aiosqlite.Row | None:
    return await db.fetchone(
        "SELECT * FROM promo_codes WHERE code = ?", (code.upper(),)
    )


async def promo_used_by_user(db: Database, *, code: str, user_id: int) -> bool:
    row = await db.fetchone(
        "SELECT 1 FROM promo_redemptions WHERE code = ? AND user_id = ?",
        (code.upper(), user_id),
    )
    return row is not None


async def redeem_gift_promo(
    db: Database, *, code: str, user_id: int
) -> tuple[bool, str, int]:
    promo = await get_promo(db, code)
    if promo is None or not promo["active"]:
        return False, "not_found", 0
    if promo["kind"] != "days":
        return False, "not_gift", 0
    now = now_ts()
    if promo["expires_at"] and int(promo["expires_at"]) < now:
        return False, "expired", 0
    if promo["max_uses"] and int(promo["uses"]) >= int(promo["max_uses"]):
        return False, "used_up", 0
    if await promo_used_by_user(db, code=code, user_id=user_id):
        return False, "already_used", 0
    _, rowcount = await db.execute(
        """
        INSERT OR IGNORE INTO promo_redemptions (code, user_id, kind, value, created_at)
        VALUES (?, ?, 'days', ?, ?)
        """,
        (promo["code"], user_id, int(promo["value"]), now),
    )
    if rowcount == 0:
        return False, "already_used", 0
    await db.execute(
        "UPDATE promo_codes SET uses = uses + 1 WHERE code = ?", (promo["code"],)
    )
    return True, "days", int(promo["value"])


async def set_user_promo(db: Database, *, user_id: int, code: str) -> bool:
    promo = await get_promo(db, code)
    if promo is None or not promo["active"] or promo["kind"] not in {
        "discount",
        "fixed",
    }:
        return False
    if promo["expires_at"] and int(promo["expires_at"]) < now_ts():
        return False
    if promo["max_uses"] and int(promo["uses"]) >= int(promo["max_uses"]):
        return False
    if await promo_used_by_user(db, code=code, user_id=user_id):
        return False
    await db.execute(
        """
        INSERT INTO user_promo (user_id, code, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            code = excluded.code,
            created_at = excluded.created_at
        """,
        (user_id, promo["code"], now_ts()),
    )
    return True


async def get_user_promo(db: Database, user_id: int) -> aiosqlite.Row | None:
    return await db.fetchone(
        """
        SELECT p.* FROM user_promo up
        JOIN promo_codes p ON p.code = up.code
        WHERE up.user_id = ? AND p.active = 1
        """,
        (user_id,),
    )


async def consume_user_promo(db: Database, user_id: int) -> aiosqlite.Row | None:
    promo = await get_user_promo(db, user_id)
    if promo is None:
        return None
    await db.execute("DELETE FROM user_promo WHERE user_id = ?", (user_id,))
    await db.execute(
        """
        INSERT OR IGNORE INTO promo_redemptions (code, user_id, kind, value, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (promo["code"], user_id, promo["kind"], int(promo["value"]), now_ts()),
    )
    await db.execute(
        "UPDATE promo_codes SET uses = uses + 1 WHERE code = ?", (promo["code"],)
    )
    return promo


async def consume_order_promo(
    db: Database, *, user_id: int, code: str
) -> aiosqlite.Row | None:
    """Consume the promo recorded on a paid order, not the currently selected one."""
    promo = await get_promo(db, code)
    if promo is None or promo["kind"] not in {"discount", "fixed"}:
        return None
    _, inserted = await db.execute(
        """
        INSERT OR IGNORE INTO promo_redemptions (code, user_id, kind, value, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (promo["code"], user_id, promo["kind"], int(promo["value"]), now_ts()),
    )
    if inserted:
        await db.execute(
            "UPDATE promo_codes SET uses = uses + 1 WHERE code = ?",
            (promo["code"],),
        )
    await db.execute(
        "DELETE FROM user_promo WHERE user_id = ? AND code = ?",
        (user_id, promo["code"]),
    )
    return promo


async def reserve_promo(db: Database, *, user_id: int, code: str) -> bool:
    """Atomically reserve a one-time discount before creating a checkout.

    Reserving at order creation prevents a user from opening many pending
    discounted orders with the same code before the first payment.
    """
    promo = await get_promo(db, code)
    if promo is None or not promo["active"] or promo["kind"] not in {
        "discount",
        "fixed",
    }:
        return False
    now = now_ts()
    if promo["expires_at"] and int(promo["expires_at"]) < now:
        return False
    if promo["max_uses"] and int(promo["uses"]) >= int(promo["max_uses"]):
        return False
    if await promo_used_by_user(db, code=str(promo["code"]), user_id=user_id):
        return False
    _, inserted = await db.execute(
        """
        INSERT OR IGNORE INTO promo_redemptions (code, user_id, kind, value, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (promo["code"], user_id, promo["kind"], int(promo["value"]), now),
    )
    if not inserted:
        return False
    await db.execute(
        "UPDATE promo_codes SET uses = uses + 1 WHERE code = ?",
        (promo["code"],),
    )
    await db.execute(
        "DELETE FROM user_promo WHERE user_id = ? AND code = ?",
        (user_id, promo["code"]),
    )
    return True


# ── teaser channel ───────────────────────────────────────────────────────────


async def add_teaser_event(
    db: Database,
    *,
    kind: str,
    preview: str,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> bool:
    _, rowcount = await db.execute(
        "INSERT OR IGNORE INTO teaser_events "
        "(kind, preview, created_at, source_chat_id, source_message_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (kind, preview, now_ts(), source_chat_id, source_message_id),
    )
    return rowcount > 0


async def teaser_counts_since(db: Database, since: int) -> dict[str, int]:
    rows = await db.fetchall(
        """
        SELECT kind, COUNT(*) AS count FROM teaser_events
        WHERE created_at >= ? GROUP BY kind
        """,
        (since,),
    )
    return {str(row["kind"]): int(row["count"]) for row in rows}


async def add_teaser_draft(
    db: Database,
    *,
    kind: str,
    text: str,
    source_text: str,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> int | None:
    last_id, rowcount = await db.execute(
        "INSERT OR IGNORE INTO teaser_drafts "
        "(kind, text, source_text, source_chat_id, source_message_id, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?)",
        (kind, text, source_text, source_chat_id, source_message_id, now_ts()),
    )
    return int(last_id) if rowcount and last_id else None


async def get_teaser_draft(db: Database, draft_id: int) -> aiosqlite.Row | None:
    return await db.fetchone("SELECT * FROM teaser_drafts WHERE id = ?", (draft_id,))


async def update_teaser_draft_text(db: Database, draft_id: int, text: str) -> None:
    await db.execute(
        "UPDATE teaser_drafts SET text = ? WHERE id = ? AND status = 'pending'",
        (text, draft_id),
    )


async def set_teaser_draft_status(
    db: Database, draft_id: int, status: str, *, approved_by: int | None = None
) -> None:
    await db.execute(
        "UPDATE teaser_drafts SET status = ?, approved_by = ?, approved_at = ? "
        "WHERE id = ? AND status = 'pending'",
        (status, approved_by, now_ts(), draft_id),
    )


async def delete_teaser_draft_by_source(
    db: Database, *, source_chat_id: int, source_message_id: int
) -> None:
    await db.execute(
        "DELETE FROM teaser_drafts WHERE source_chat_id = ? AND source_message_id = ?",
        (source_chat_id, source_message_id),
    )


async def delete_teaser_event_by_source(
    db: Database, *, source_chat_id: int, source_message_id: int
) -> None:
    await db.execute(
        "DELETE FROM teaser_events WHERE source_chat_id = ? AND source_message_id = ?",
        (source_chat_id, source_message_id),
    )


async def orders_for_user(db: Database, user_id: int, limit: int = 5) -> list[aiosqlite.Row]:
    return await db.fetchall(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )


async def reminder_candidates(db: Database, *, horizon_seconds: int) -> list[aiosqlite.Row]:
    now = now_ts()
    return await db.fetchall(
        """
        SELECT e.*, COALESCE(m.origin, 'unknown') AS origin
        FROM entitlements e
        LEFT JOIN members m ON m.user_id = e.user_id
        WHERE e.status = 'active'
          AND e.ends_at > ?
          AND e.ends_at <= ?
        ORDER BY e.ends_at ASC
        """,
        (now, now + horizon_seconds),
    )


async def mark_reminder_sent(db: Database, entitlement_id: int, field: str) -> None:
    if field not in {"reminder_3d_sent", "reminder_1d_sent"}:
        raise ValueError("invalid reminder field")
    await db.execute(
        f"UPDATE entitlements SET {field} = 1 WHERE id = ?",
        (entitlement_id,),
    )
