from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot import repo, ui
from bot.db import Database
from bot.services.payments import PaymentService
from bot.telegram.admin import stats_text
from bot.telegram.handlers import main_menu


class FakeBot:
    def __init__(self, *, reject_custom_emoji: bool = False) -> None:
        self.reject_custom_emoji = reject_custom_emoji
        self.messages: list[tuple[int, str, InlineKeyboardMarkup | None]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        **_: object,
    ) -> None:
        if self.reject_custom_emoji and (
            "<tg-emoji" in text
            or (
                reply_markup is not None
                and any(
                    btn.icon_custom_emoji_id
                    for row in reply_markup.inline_keyboard
                    for btn in row
                )
            )
        ):
            raise TelegramBadRequest(
                method=SendMessage(chat_id=chat_id, text=text),
                message="Bad Request: DOCUMENT_INVALID",
            )
        self.messages.append((chat_id, text, reply_markup))


class FakeAccess:
    def __init__(self) -> None:
        self.kicks: list[int] = []

    async def is_in_chat(self, user_id: int) -> bool:
        return True

    async def send_invite(self, user_id: int, **_: object) -> bool:
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        self.kicks.append(user_id)
        return True


class FakeTribute:
    def __init__(self) -> None:
        self.canceled: list[str] = []

    async def cancel_order(self, order_uuid: str) -> dict:
        self.canceled.append(order_uuid)
        return {"ok": True}


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "features.db")
    await database.connect()
    yield database
    await database.close()


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")


def test_premium_emoji_packs_and_colored_buttons() -> None:
    assert len(ui.PACKS["1"]) >= 180
    assert len(ui.PACKS["2"]) >= 180

    text = "💎 <b>Тариф</b> <code>💎 внутри code не трогаем</code>"
    styled1 = ui.apply_premium_emoji(text, enabled=True, pack="1")
    styled2 = ui.apply_premium_emoji(text, enabled=True, pack="2")
    assert '<tg-emoji emoji-id="' in styled1
    assert styled1 != styled2
    assert "<code>💎 внутри code не трогаем</code>" in styled1
    assert ui.strip_premium_emoji(styled1) == text

    kb = main_menu(is_admin=True, has_access=False)
    themed = ui.apply_keyboard_theme(kb, enabled=True, pack="1")
    assert themed is not None
    buy_btn = themed.inline_keyboard[0][0]
    assert buy_btn.style == "success"
    assert buy_btn.icon_custom_emoji_id is not None
    assert buy_btn.text == "Купить доступ"

    admin_btn = themed.inline_keyboard[-1][0]
    assert admin_btn.style == "danger"
    assert admin_btn.icon_custom_emoji_id is not None


async def test_render_and_send_falls_back_when_bot_lacks_premium(db: Database) -> None:
    bot = FakeBot(reject_custom_emoji=True)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💳 Оплатить", url="https://pay.test", style="success")]
        ]
    )
    await ui.render_and_send(bot, 42, "💎 <b>Тест</b>", kb, db=db)
    assert len(bot.messages) == 1
    _, sent_text, sent_kb = bot.messages[0]
    assert "<tg-emoji" not in sent_text
    assert sent_kb is not None
    assert sent_kb.inline_keyboard[0][0].icon_custom_emoji_id is None
    assert sent_kb.inline_keyboard[0][0].style == "success"


async def test_cancel_and_resume_preserve_paid_period(db: Database) -> None:
    await repo.upsert_user(db, 42, "u", "User")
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
        uuid="order-cancel-1",
        payment_url="https://pay.example/1",
        webapp_url=None,
    )

    tribute = FakeTribute()
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        tribute=tribute,
    )

    end1 = 1_893_456_000
    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-01-01T00:00:01Z",
            "payload": {
                "uuid": "order-cancel-1",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(end1),
            },
        }
    )
    assert await repo.access_until(db, 42) == end1

    changed, state, until = await service.cancel_subscription(42)
    assert changed and state == "canceled" and until == end1
    assert tribute.canceled == ["order-cancel-1"]
    assert await repo.access_until(db, 42) == end1
    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["auto_renew"] == 0 and order["canceled_at"] is not None

    # Repeated cancel is a no-op and still keeps access_until.
    changed2, state2, until2 = await service.cancel_subscription(42)
    assert not changed2 and state2 == "already_canceled" and until2 == end1

    # Tribute cannot resume the canceled order. Keep the paid period and cancellation.
    canceled_at = order["canceled_at"]
    resumed, r_state, r_until = await service.resume_subscription(42)
    assert not resumed and r_state == "tribute_resume_unsupported" and r_until == end1
    assert await repo.access_until(db, 42) == end1
    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["auto_renew"] == 0 and order["canceled_at"] == canceled_at
    assert tribute.canceled == ["order-cancel-1"]


async def test_refund_ledger_revokes_only_one_period_and_is_idempotent(
    db: Database,
) -> None:
    await repo.upsert_user(db, 42, "u", "User")
    await repo.upsert_member_join(db, user_id=42, origin="bot", invite_link="link")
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
        uuid="order-ref-1",
        payment_url="https://pay.example/1",
        webapp_url=None,
    )

    access = FakeAccess()
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=access,
        tribute=FakeTribute(),
    )

    end1 = 1_893_456_000
    end2 = end1 + 30 * 86_400

    # Period 1 paid
    await service.handle_tribute_event(
        {
            "name": "shop_order",
            "created_at": "2030-01-01T00:00:01Z",
            "payload": {
                "uuid": "order-ref-1",
                "status": "paid",
                "customerId": "tg:42",
                "memberExpiresAt": iso(end1),
            },
        }
    )
    # Period 2 (renewal) paid
    await service.handle_tribute_event(
        {
            "name": "shop_order_charge_success",
            "created_at": "2030-01-31T00:00:01Z",
            "payload": {
                "uuid": "order-ref-1",
                "customerId": "tg:42",
                "memberExpiresAt": iso(end2),
            },
        }
    )
    assert await repo.access_until(db, 42) == end2

    # Refund the 2nd charge (tx 9002): only period 2 should be revoked; period 1 remains!
    refund_event = {
        "name": "shop_order_refunded",
        "created_at": "2030-02-01T00:00:01Z",
        "payload": {
            "uuid": "order-ref-1",
            "transactionId": 9002,
            "amount": 29900,
            "currency": "rub",
            "status": "completed",
        },
    }
    await service.handle_tribute_event(refund_event)
    assert await repo.access_until(db, 42) == end1
    assert access.kicks == []

    # Duplicate refund webhook for the same transactionId must NOT revoke period 1!
    await service.handle_tribute_event(refund_event)
    assert await repo.access_until(db, 42) == end1
    assert access.kicks == []

    # Stats should show 2 payments and 1 refund for Tribute.
    services = SimpleNamespace(db=db, payments=service)
    report = await stats_text(services)
    assert "<b>Tribute</b> (RUB): 2 шт. на <b>598.00 RUB</b>" in report
    assert "<b>Tribute</b> (RUB): 1 шт. на 299.00 RUB (-30 дн.)" in report
