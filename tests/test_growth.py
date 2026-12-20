from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from bot import repo
from bot.db import Database
from bot.services.payments import PaymentService
from bot.services.teaser import TeaserService, sanitize


class FakeBot:
    id = 999

    def __init__(self) -> None:
        self.messages: list[tuple[int, str, object]] = []
        self.invoice_links: list[dict] = []
        self.pre_checkout: list[tuple[int, bool, str | None]] = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.messages.append((chat_id, text, reply_markup))

    async def create_invoice_link(self, **kwargs):
        self.invoice_links.append(kwargs)
        return "https://t.me/$invoice"

    async def answer_pre_checkout_query(self, query_id, ok, error_message=None):
        self.pre_checkout.append((query_id, ok, error_message))


class FakeAccess:
    async def is_in_chat(self, user_id: int) -> bool:
        return True

    async def send_invite(self, user_id: int, **_: object) -> bool:
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        return True


class FakeTribute:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def create_order(self, **kwargs):
        self.calls.append(kwargs)
        return {"uuid": "order-1", "paymentUrl": "https://pay.example/1"}


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "growth.db")
    await database.connect()
    yield database
    await database.close()


async def add_user_plan_order(
    db: Database, user_id: int = 42, *, price: int = 29900, days: int = 30
) -> tuple[int, int]:
    await repo.upsert_user(db, user_id, None, None)
    plan_id = await repo.add_plan(
        db,
        code=f"p{days}",
        title="Месяц",
        days=days,
        period="monthly",
        price=price,
        currency="rub",
    )
    order_id = await repo.create_order(
        db, user_id=user_id, plan_id=plan_id, amount=price, currency="rub", period="monthly"
    )
    await repo.set_order_tribute(
        db,
        order_id=order_id,
        uuid="order-1",
        payment_url="https://pay.example/1",
        webapp_url=None,
    )
    return plan_id, order_id


async def test_referral_rewards_ten_percent_days(db: Database) -> None:
    await repo.upsert_user(db, 42, None, None)
    await repo.upsert_user(db, 100, None, None)
    assert await repo.attach_referral(db, referrer_id=100, referred_id=42)

    await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="monthly",
        price=29900,
        currency="rub",
    )
    plan_id = (await repo.get_plan_by_code(db, "monthly"))["id"]
    order_id = await repo.create_order(
        db, user_id=42, plan_id=plan_id, amount=29900, currency="rub", period="monthly"
    )
    await repo.set_order_tribute(
        db,
        order_id=order_id,
        uuid="order-ref",
        payment_url="https://pay.example/1",
        webapp_url=None,
    )

    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
    )
    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-01-01T00:00:01Z",
            "payload": {
                "uuid": "order-ref",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(1_893_456_000),
            },
        }
    )

    stats = await repo.referral_stats(db, 100)
    assert stats["invited"] == 1
    assert stats["rewarded"] == 1
    assert stats["bonus_days"] == 3
    assert await repo.access_until(db, 100) > 0

    # A second payment by the referred user must not reward the referrer again.
    order2 = await repo.create_order(
        db, user_id=42, plan_id=plan_id, amount=29900, currency="rub", period="monthly"
    )
    await repo.set_order_tribute(
        db,
        order_id=order2,
        uuid="order-ref-2",
        payment_url="https://pay.example/2",
        webapp_url=None,
    )
    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-02-01T00:00:01Z",
            "payload": {
                "uuid": "order-ref-2",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(1_893_456_000 + 30 * 86_400),
            },
        }
    )
    assert (await repo.referral_stats(db, 100))["bonus_days"] == 3


async def test_discount_promo_is_applied_and_consumed(db: Database) -> None:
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
    plan = await repo.get_plan(db, plan_id)
    assert plan is not None
    await repo.add_promo(db, code="SALE20", kind="discount", value=20, max_uses=5)
    assert await repo.set_user_promo(db, user_id=42, code="SALE20")

    tribute = FakeTribute()
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0, stars_enabled=False),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        tribute=tribute,
    )
    price, discount, code = await service.effective_price(42, plan)
    assert (price, discount, code) == (23920, 20, "SALE20")

    checkout = await service.create_checkout(42, plan, "tribute")
    assert tribute.calls[-1]["amount"] == 23920
    order = await repo.get_order_by_id(db, checkout.order_id)
    assert order is not None and order["amount"] == 23920
    assert order["promo_code"] == "SALE20" and order["discount_percent"] == 20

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
    assert await repo.get_user_promo(db, 42) is None
    promo = await repo.get_promo(db, "SALE20")
    assert promo is not None and promo["uses"] == 1


async def test_gift_promo_redeems_once(db: Database) -> None:
    await repo.upsert_user(db, 42, None, None)
    await repo.add_promo(db, code="START7", kind="days", value=7)
    ok, kind, days = await repo.redeem_gift_promo(db, code="START7", user_id=42)
    assert ok and kind == "days" and days == 7
    ok2, reason, _ = await repo.redeem_gift_promo(db, code="START7", user_id=42)
    assert not ok2 and reason == "already_used"


@pytest.mark.parametrize(("markup", "expected_stars"), [(None, 2000), (0, 1600)])
async def test_stars_checkout_and_payment(
    db: Database, markup: int | None, expected_stars: int
) -> None:
    await repo.upsert_user(db, 42, None, None)
    plan_id = await repo.add_plan(
        db,
        code="monthly",
        title="Месяц",
        days=30,
        period="onetime",
        price=180000,
        currency="rub",
    )
    plan = await repo.get_plan(db, plan_id)
    assert plan is not None
    bot = FakeBot()
    config = SimpleNamespace(
        admin_ids=frozenset(),
        grace_seconds=0,
        stars_enabled=True,
        stars_per_usd=80.0,
        cryptopay_rub_per_usdt=90.0,
        cryptopay_asset="USDT",
    )
    # 1,800 RUB / 90 * 80 = 1,600 Stars before the default 25% markup.
    if markup is not None:
        config.stars_markup_percent = markup
    service = PaymentService(
        config=config,
        db=db,
        bot=bot,
        access=FakeAccess(),
    )
    checkout = await service.create_checkout(42, plan, "stars")
    assert checkout.charge_amount == str(expected_stars)
    assert checkout.charge_currency == "XTR"
    assert bot.invoice_links[-1]["currency"] == "XTR"
    assert bot.invoice_links[-1]["prices"][0].amount == expected_stars

    order = await repo.get_order_by_id(db, checkout.order_id)
    assert order is not None and order["provider"] == "stars"

    query = SimpleNamespace(
        id="q1",
        invoice_payload=f"stars:{checkout.order_id}",
        currency="XTR",
        total_amount=expected_stars,
    )
    await service.handle_pre_checkout(query)
    assert bot.pre_checkout[-1] == ("q1", True, None)

    message = SimpleNamespace(
        successful_payment=SimpleNamespace(
            invoice_payload=f"stars:{checkout.order_id}",
            currency="XTR",
            total_amount=expected_stars,
            telegram_payment_charge_id="charge-1",
        )
    )
    await service.handle_successful_payment(message)
    assert await repo.access_until(db, 42) > 0
    order = await repo.get_order_by_id(db, checkout.order_id)
    assert order is not None and order["status"] == "paid"


def test_teaser_sanitize_hides_data() -> None:
    text = (
        "Выдан ключ sk-live-abcdef1234567890 для user@example.com "
        "+7 999 123-45-67 https://secret.example/path @admin 10.0.0.1"
    )
    clean = sanitize(text)
    assert "sk-live" not in clean
    assert "user@example.com" not in clean
    assert "999" not in clean
    assert "secret.example" not in clean
    assert "@admin" not in clean
    assert "10.0.0.1" not in clean


async def test_teaser_forwards_masked_event_and_digest(db: Database) -> None:
    config = SimpleNamespace(
        teaser_channel_id=-1002,
        teaser_source_id=-1001,
        teaser_enabled=True,
        bot_username="test_bot",
    )
    bot = FakeBot()
    service = TeaserService(config=config, db=db, bot=bot)
    message = SimpleNamespace(
        chat=SimpleNamespace(id=-1001),
        text="Выдан новый ключ sk-live-abcdef1234567890 user@example.com",
        caption=None,
    )
    await service.handle_channel_post(message)
    assert bot.messages
    sent_text = bot.messages[-1][1]
    assert "sk-live" not in sent_text
    assert "user@example.com" not in sent_text
    assert "Выдан новый ключ" in sent_text

    await service.set_balance(1500)
    digest = await service.daily_digest()
    assert digest is not None and "Ключей выдано" in digest
    assert "1500" in digest
