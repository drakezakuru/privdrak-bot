from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from bot import repo
from bot.db import Database
from bot.services.payments import PaymentService


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: object) -> None:
        self.messages.append((chat_id, text))


class FakeAccess:
    def __init__(self, *, in_chat: bool = True) -> None:
        self.in_chat = in_chat
        self.invites: list[int] = []
        self.kicks: list[int] = []

    async def is_in_chat(self, user_id: int) -> bool:
        return self.in_chat

    async def send_invite(self, user_id: int, **_: object) -> bool:
        self.invites.append(user_id)
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        self.kicks.append(user_id)
        return True


class FakeTribute:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}

    async def create_order(self, **kwargs: object) -> dict[str, str]:
        self.kwargs = kwargs
        return {"uuid": "order-1", "paymentUrl": "https://pay.example/1"}


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")


async def make_order(db: Database) -> int:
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
    await repo.set_order_tribute(
        db,
        order_id=order_id,
        uuid="order-1",
        payment_url="https://pay.example/1",
        webapp_url=None,
    )
    return order_id


async def test_paid_renewal_duplicate_and_refund(db: Database) -> None:
    await make_order(db)
    config = SimpleNamespace(admin_ids=frozenset(), grace_seconds=0)
    bot = FakeBot()
    access = FakeAccess()
    service = PaymentService(
        config=config, db=db, bot=bot, tribute=None, access=access
    )

    end1 = 1_893_456_000  # 2030-01-01
    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-01-01T00:00:01Z",
            "payload": {
                "uuid": "order-1",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(end1),
            },
        }
    )
    assert await repo.access_until(db, 42) == end1
    order = await repo.get_order_by_uuid(db, "order-1")
    assert order is not None and order["status"] == "paid"

    end2 = end1 + 30 * 86_400
    renewal = {
        "name": "shop_order_charge_success",
        "created_at": "2030-01-31T00:00:01Z",
        "payload": {
            "uuid": "order-1",
            "customerId": "tg:42",
            "memberExpiresAt": iso(end2),
        },
    }
    await service.handle_tribute_event(renewal)
    assert await repo.access_until(db, 42) == end2

    await service.handle_tribute_event(renewal)
    assert await repo.access_until(db, 42) == end2

    await service.handle_tribute_event(
        {
            "name": "shop_order_refunded",
            "created_at": "2030-02-01T00:00:01Z",
            "payload": {"uuid": "order-1", "transactionId": 1002, "status": "completed"},
        }
    )
    # Only the renewal period is revoked; the initial paid period remains intact.
    assert await repo.access_until(db, 42) == end1
    order = await repo.get_order_by_uuid(db, "order-1")
    assert order is not None and order["status"] == "paid"

    # Refunding the initial period as well drops access to 0 and marks the order refunded.
    await service.handle_tribute_event(
        {
            "name": "shop_order_refunded",
            "created_at": "2030-02-02T00:00:01Z",
            "payload": {"uuid": "order-1", "transactionId": 1001, "status": "completed"},
        }
    )
    assert await repo.access_until(db, 42) == 0
    order = await repo.get_order_by_uuid(db, "order-1")
    assert order is not None and order["status"] == "refunded"


async def test_refund_kicks_only_owned_member(db: Database) -> None:
    await make_order(db)
    await repo.upsert_member_join(db, user_id=42, origin="bot", invite_link="link")
    config = SimpleNamespace(admin_ids=frozenset(), grace_seconds=0)
    bot = FakeBot()
    access = FakeAccess()
    service = PaymentService(
        config=config, db=db, bot=bot, tribute=None, access=access
    )

    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-01-01T00:00:01Z",
            "payload": {
                "uuid": "order-1",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(1_893_456_000),
            },
        }
    )
    await service.handle_tribute_event(
        {
            "name": "shop_order_refunded",
            "created_at": "2030-02-01T00:00:01Z",
            "payload": {"uuid": "order-1", "status": "completed"},
        }
    )
    assert access.kicks == [42]


async def test_checkout_passes_stars_amount(db: Database) -> None:
    await repo.upsert_user(db, 42, None, None)
    plan_id = await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="monthly",
        price=29900,
        currency="rub",
        stars_amount=150,
    )
    plan = await repo.get_plan(db, plan_id)
    assert plan is not None

    config = SimpleNamespace(admin_ids=frozenset(), grace_seconds=0)
    tribute = FakeTribute()
    service = PaymentService(
        config=config,
        db=db,
        bot=FakeBot(),
        tribute=tribute,
        access=FakeAccess(),
    )
    checkout = await service.create_checkout(42, plan)
    assert checkout.url == "https://pay.example/1"
    assert tribute.kwargs["stars_amount"] == 150
    assert tribute.kwargs["customer_id"] == "tg:42"
    assert tribute.kwargs["amount"] == 29900
