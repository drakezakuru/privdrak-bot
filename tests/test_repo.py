from __future__ import annotations

import pytest

from bot import repo
from bot.db import Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


async def test_entitlement_extends_and_never_shrinks(db) -> None:
    await repo.upsert_user(db, 42, "user", "User")
    plan_id = await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="monthly",
        price=29900,
        currency="rub",
    )
    order_id = await repo.create_order(
        db, user_id=42, plan_id=plan_id, amount=29900, currency="rub", period="monthly"
    )

    first = await repo.upsert_entitlement(
        db, user_id=42, order_id=order_id, source="tribute", ends_at=2_000_000
    )
    assert first["ends_at"] == 2_000_000

    second = await repo.upsert_entitlement(
        db, user_id=42, order_id=order_id, source="tribute", ends_at=1_500_000
    )
    assert second["ends_at"] == 2_000_000

    third = await repo.upsert_entitlement(
        db, user_id=42, order_id=order_id, source="tribute", ends_at=2_500_000
    )
    assert third["ends_at"] == 2_500_000
    assert await repo.access_until(db, 42) == 2_500_000


async def test_revoke_drops_access(db) -> None:
    await repo.upsert_user(db, 42, None, None)
    plan_id = await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="monthly",
        price=29900,
        currency="rub",
    )
    order_id = await repo.create_order(
        db, user_id=42, plan_id=plan_id, amount=29900, currency="rub", period="monthly"
    )
    await repo.upsert_entitlement(
        db, user_id=42, order_id=order_id, source="tribute", ends_at=2_000_000
    )
    assert await repo.access_until(db, 42) == 2_000_000

    await repo.revoke_order_entitlement(db, order_id)
    assert await repo.access_until(db, 42) == 0


async def test_events_are_claimed_once(db) -> None:
    assert await repo.claim_event(
        db, provider="tribute", event_id="e1", event_type="shop_order"
    )
    assert not await repo.claim_event(
        db, provider="tribute", event_id="e1", event_type="shop_order"
    )


async def test_manual_grant_extends_from_current_end(db) -> None:
    await repo.upsert_user(db, 42, None, None)
    first = await repo.create_manual_entitlement(db, user_id=42, days=10, admin_id=1)
    second = await repo.create_manual_entitlement(db, user_id=42, days=10, admin_id=1)
    assert second["ends_at"] - first["ends_at"] == 10 * 86_400
