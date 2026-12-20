"""Verify a purchase or record channel membership at submission time."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from aiosqlite import Row

from .db import Database
from .domain import now_ts

MAX_BODY = 600

# Keep the receipt internal. A renewal or later plan edit must not change what
# the author agreed to display. Bitget deposits are recorded separately.
_PURCHASES = """
WITH purchases AS (
    SELECT p.user_id, 'p:' || p.id AS purchase, p.created_at AS bought_at, pl.days,
           CASE WHEN p.provider IN ('tribute','tribute_link') OR o.provider IN ('tribute','tribute_link')
                THEN 'tribute' ELSE 'bot' END AS checkout
    FROM payments p
    JOIN orders o ON o.id=p.order_id AND o.user_id=p.user_id
    JOIN plans pl ON pl.id=o.plan_id
    JOIN entitlements e ON e.payment_id=p.id AND e.user_id=p.user_id AND e.order_id=o.id
    WHERE p.status='succeeded' AND p.applied=1 AND CAST(p.amount AS REAL)>0
      AND e.status='active' AND substr(pl.code,1,4)!='key_'
      AND NOT EXISTS (SELECT 1 FROM refunds f WHERE f.payment_id=p.id OR f.entitlement_id=e.id)
    UNION ALL
    SELECT c.user_id, 'c:' || c.txid, c.created_at, pl.days, 'bot'
    FROM crypto_payments c JOIN plans pl ON pl.id=c.plan_id
    WHERE CAST(c.amount AS REAL)>0 AND substr(pl.code,1,4)!='key_'
)
"""
# Membership is a snapshot, not a live claim about payment or subscription.
MEMBER = "channel_member"
_VALID = f"""(reviews.purchase='{MEMBER}' OR EXISTS (SELECT 1 FROM purchases p
                    WHERE p.user_id=reviews.user_id AND p.purchase=reviews.purchase))"""


async def latest_purchase(db: Database, user_id: int) -> Row | None:
    return await db.fetchone(
        _PURCHASES
        + "SELECT * FROM purchases WHERE user_id=? ORDER BY bought_at DESC, purchase DESC LIMIT 1",
        (user_id,),
    )


async def mine(db: Database, user_id: int) -> Row | None:
    return await db.fetchone(
        _PURCHASES
        + f"SELECT id,status,{_VALID} AS verified FROM reviews WHERE user_id=? AND status!='removed'",
        (user_id,),
    )


async def submit(
    db: Database,
    user_id: int,
    draft: dict,
    *,
    check_member: Callable[[int], Awaitable[bool]] | None = None,
) -> int | None:
    if not 1 <= draft["rating"] <= 5 or len(draft["body"]) > MAX_BODY:
        raise ValueError("Invalid review")
    member_only = draft["purchase"] == MEMBER
    if member_only:
        # A draft is not proof: check Telegram again immediately before writing.
        if check_member is None or not await check_member(user_id):
            return None
        source = "SELECT ?, ?, 0, 0, ?"
        reported = draft.get("checkout") == "reported_tribute"
        args = (user_id, MEMBER, "reported_tribute" if reported else "unknown")
    else:
        source = """SELECT user_id, purchase, bought_at, days, checkout FROM purchases
                    WHERE user_id=? AND purchase=? AND bought_at=? AND days=? AND checkout=?"""
        args = (user_id, draft["purchase"], draft["bought_at"], draft["days"], draft["checkout"])
    stamp = now_ts()
    row = await db.execute_returning(
        _PURCHASES
        + f""", proof(uid,receipt,bought,term,method) AS ({source})
        INSERT INTO reviews(user_id,purchase,bought_at,days,checkout,rating,username,show_purchase,
                            show_status,body,photo,created_at)
        SELECT uid,receipt,bought,term,method,?,?,?,?,?,?,? FROM proof
        WHERE NOT EXISTS (SELECT 1 FROM reviews WHERE user_id=? AND created_at>?)
        ON CONFLICT DO NOTHING RETURNING id
        """,
        (
            *args,
            draft["rating"],
            draft["username"],
            not member_only and draft["show_purchase"],
            not member_only and draft["show_status"],
            draft["body"],
            draft["photo"],
            stamp,
            user_id,
            stamp - 60,
        ),
    )
    return row["id"] if row else None


async def page(db: Database, offset: int, *, pending: bool = False) -> Row | None:
    status = "pending" if pending else "approved"
    order = "id" if pending else "decided_at DESC, id DESC"
    return await db.fetchone(
        _PURCHASES
        + f"""
        SELECT *, COUNT(*) OVER () AS total, AVG(rating) OVER () AS average
        FROM reviews WHERE status=? AND {_VALID}
        ORDER BY {order} LIMIT 1 OFFSET ?
        """,
        (status, offset),
    )


async def approve(db: Database, review_id: int) -> Row | None:
    return await db.execute_returning(
        _PURCHASES
        + f"""UPDATE reviews SET status='approved', decided_at=?
        WHERE id=? AND status='pending' AND {_VALID} RETURNING user_id""",
        (now_ts(), review_id),
    )


async def remove(
    db: Database, review_id: int, *, owner: int | None = None, status: str = "pending"
) -> Row | None:
    """Withdraw one's own review or moderate a row in the expected state."""
    condition = "user_id=? AND status!='removed'" if owner is not None else "status=?"
    return await db.execute_returning(
        f"""UPDATE reviews SET status='removed', decided_at=?, body='', photo=NULL,
            username=NULL, purchase='', show_status=0, show_purchase=0
            WHERE id=? AND {condition} RETURNING user_id""",
        (now_ts(), review_id, owner if owner is not None else status),
    )
