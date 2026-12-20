from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot import repo
from bot.db import Database
from bot.services.payments import PaymentService


class FakeBot:
    async def send_message(self, *_: object, **__: object) -> None:
        return None


class FakeAccess:
    async def is_in_chat(self, user_id: int) -> bool:
        return True

    async def send_invite(self, user_id: int, **_: object) -> bool:
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        return True


class FakeTribute:
    def __init__(self, status: str = "paid") -> None:
        self.status = status

    async def get_order(self, order_uuid: str) -> dict:
        return {
            "uuid": order_uuid,
            "status": self.status,
            "memberExpiresAt": "2030-01-01T00:00:00Z",
        }


class FakeCryptoBot:
    def __init__(self, status: str = "paid") -> None:
        self.status = status

    async def get_invoice(self, invoice_id: str) -> dict:
        return {
            "invoice_id": int(invoice_id),
            "status": self.status,
            "amount": "3.32",
            "asset": "USDT",
            "payload": "1",
        }


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "recovery.db")
    await database.connect()
    yield database
    await database.close()


async def make_pending_order(db: Database, provider: str) -> int:
    await repo.upsert_user(db, 42, None, None)
    plan_id = await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="onetime",
        price=29900,
        currency="rub",
    )
    order_id = await repo.create_order(
        db,
        user_id=42,
        plan_id=plan_id,
        amount=29900,
        currency="rub",
        period="onetime",
        provider=provider,
    )
    if provider == "tribute":
        await repo.set_order_tribute(
            db,
            order_id=order_id,
            uuid="order-1",
            payment_url="https://pay.example/1",
            webapp_url=None,
        )
        await repo.set_order_external(
            db,
            order_id=order_id,
            provider="tribute",
            external_id="order-1",
            payment_url="https://pay.example/1",
            charge_amount="299.00",
            charge_currency="RUB",
        )
    else:
        await repo.set_order_external(
            db,
            order_id=order_id,
            provider="cryptobot",
            external_id="42",
            payment_url="https://pay.example/1",
            charge_amount="3.32",
            charge_currency="USDT",
        )
    return order_id


async def test_recovery_grants_tribute_order(db: Database) -> None:
    order_id = await make_pending_order(db, "tribute")
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        tribute=FakeTribute("paid"),
    )

    await service.reconcile_pending_orders()

    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["status"] == "paid"
    assert await repo.access_until(db, 42) > 0


async def test_recovery_grants_cryptobot_order(db: Database) -> None:
    order_id = await make_pending_order(db, "cryptobot")
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        cryptobot=FakeCryptoBot("paid"),
    )

    await service.reconcile_pending_orders()

    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["status"] == "paid"
    assert await repo.access_until(db, 42) > 0


async def test_recovery_keeps_unpaid_order_pending(db: Database) -> None:
    order_id = await make_pending_order(db, "cryptobot")
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        cryptobot=FakeCryptoBot("active"),
    )

    await service.reconcile_pending_orders()

    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["status"] == "pending"
    assert await repo.access_until(db, 42) == 0
