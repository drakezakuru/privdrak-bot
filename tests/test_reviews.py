from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import Update

from bot import repo, reviews
from bot.db import Database
from bot.domain import now_ts
from bot.telegram import handlers
from bot.telegram import reviews as ui


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    await database.executemany(
        "INSERT INTO users(tg_id,created_at) VALUES (?,1)", [(1,), (2,), (3,)]
    )
    await database.executemany(
        "INSERT INTO plans(id,code,title,days,price,created_at) VALUES (?,?,?,30,100,1)",
        [(1, "month", "Month"), (2, "key_test", "Key")],
    )
    try:
        yield database
    finally:
        await database.close()


async def paid(db, uid=1, plan=1):
    await db.execute(
        "INSERT INTO orders(id,user_id,plan_id,status,amount,currency,created_at) VALUES (?,?,?,'paid',100,'rub',10)",
        (uid, uid, plan),
    )
    await db.execute(
        """INSERT INTO payments(id,provider,provider_payment_id,order_id,user_id,amount,currency,applied,created_at,outcome)
        VALUES (?,'tribute',?,?,?,'1.00','rub',1,1700000000,'duplicate')""",
        (uid, str(uid), uid, uid),
    )
    await db.execute(
        """INSERT INTO entitlements(user_id,order_id,payment_id,source,starts_at,ends_at,created_at)
        VALUES (?,?,?,'tribute',1700000001,1702592001,1700000000)""",
        (uid, uid, uid),
    )


async def draft(db, uid=1):
    return dict(
        await reviews.latest_purchase(db, uid),
        rating=4,
        username=None,
        show_purchase=False,
        show_status=False,
        body="",
        photo=None,
    )


async def test_paid_but_expired_can_review_anonymously(db):
    await paid(db)
    data = await draft(db)
    services = SimpleNamespace(db=db)
    assert data["bought_at"] == 1700000000 and data["days"] == 30
    assert (
        await ui.card(services, data, "ru")
        == "⭐⭐⭐⭐  <b>Аноним</b>\n✓ Покупка подтверждена\n💳 Оформление: через Tribute"
    )
    data.update(show_status=True, show_purchase=True, username="buyer", body="<b>&</b>")
    text = await ui.card(services, data, "ru")
    assert "14.11.2023 · 30 дн." in text and "@buyer" in text
    assert "неактивна" in text and "&lt;b&gt;&amp;&lt;/b&gt;" in text
    await db.execute("UPDATE entitlements SET ends_at=?", (now_ts() + 3600,))
    assert "Active subscription" in await ui.card(services, data, "en")


async def test_in_bot_checkout_is_verified_from_db(db):
    await paid(db)
    await db.execute("UPDATE payments SET provider='stars'")
    await db.execute("UPDATE orders SET provider='stars'")
    data = await draft(db)
    assert data["checkout"] == "bot"
    assert not await reviews.submit(db, 1, dict(data, checkout="tribute"))
    rid = await reviews.submit(db, 1, data)
    assert await reviews.approve(db, rid)
    text = await ui.card(SimpleNamespace(db=db), await reviews.page(db, 0), "ru")
    assert "Оформление: в боте" in text and "Tribute" not in text


async def test_premium_review_fallback(db):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendPhoto

    message = AsyncMock()
    message.answer_photo.side_effect = [
        TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="CUSTOM_EMOJI_INVALID"),
        None,
    ]
    await ui.display(
        SimpleNamespace(db=db), message, "💬 ⭐", [[ui.button("💬 Отзывы", "list:0")]], "x"
    )
    styled, plain = message.answer_photo.await_args_list
    assert "<tg-emoji" in styled.kwargs["caption"]
    assert styled.kwargs["reply_markup"].inline_keyboard[0][0].icon_custom_emoji_id
    assert plain.kwargs["caption"] == "💬 ⭐"
    assert plain.kwargs["reply_markup"].inline_keyboard[0][0].text == "💬 Отзывы"
    message.answer.assert_not_called()


async def test_gift_not_purchase_and_bitget_excludes_keys(db):
    await repo.create_manual_entitlement(db, user_id=1, days=14, admin_id=0)
    assert await reviews.latest_purchase(db, 1) is None
    await db.execute(
        "INSERT INTO crypto_payments VALUES ('receipt',1,2,'usdt','network','2.2',100)"
    )
    assert await reviews.latest_purchase(db, 1) is None
    await db.execute("UPDATE crypto_payments SET plan_id=1")
    assert (await reviews.latest_purchase(db, 1))["bought_at"] == 100
    assert await reviews.submit(db, 1, await draft(db))


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE payments SET status='failed'",
        "UPDATE payments SET applied=0",
        "UPDATE entitlements SET status='revoked'",
        "UPDATE payments SET amount=0",
        "UPDATE orders SET plan_id=2",
        "INSERT INTO refunds(provider,refund_id,payment_id,user_id,amount,currency,created_at) VALUES ('tribute','refund',1,1,'1','rub',10)",
    ],
)
async def test_unverified_or_refunded_cannot_submit(db, change):
    await paid(db)
    data = await draft(db)
    assert await reviews.submit(db, 2, data) is None
    await db.execute(change)
    assert not await reviews.latest_purchase(db, 1)
    assert not await reviews.submit(db, 1, data)


async def test_one_submission_single_decision_and_withdrawal(db):
    await paid(db)
    data = await draft(db)
    data.update(photo="file-id", body="text")
    results = await asyncio.gather(*(reviews.submit(db, 1, data) for _ in range(3)))
    assert results.count(None) == 2
    pending = await reviews.page(db, 0, pending=True)
    rid = pending["id"]
    assert not await reviews.page(db, 0)
    assert await reviews.approve(db, rid)
    assert not await reviews.approve(db, rid)
    assert not await reviews.remove(db, rid)
    assert not await reviews.remove(db, rid, owner=2)
    assert (await reviews.page(db, 0))["photo"] == "file-id"
    assert await reviews.remove(db, rid, owner=1)
    assert not await reviews.page(db, 0)
    assert not await reviews.mine(db, 1)
    assert not await reviews.submit(db, 1, data)
    assert not await db.scalar("SELECT photo FROM reviews")
    await db.execute("UPDATE reviews SET created_at=1")
    rid2 = await reviews.submit(db, 1, data)
    assert rid2 > rid and await reviews.remove(db, rid2)
    assert not await reviews.approve(db, rid2)


async def test_refund_before_or_after_moderation(db):
    for uid in (1, 2):
        await paid(db, uid)
        rid = await reviews.submit(db, uid, await draft(db, uid))
        if uid == 1:
            assert await reviews.approve(db, rid)
    await db.execute("UPDATE entitlements SET status='revoked'")
    assert not await reviews.approve(db, rid)
    assert not await reviews.page(db, 0)
    assert not await reviews.page(db, 0, pending=True)
    assert not (await reviews.mine(db, 1))["verified"]


async def test_pages_and_rating(db):
    for uid in (1, 2):
        await paid(db, uid)
        data = await draft(db, uid)
        data["rating"] = uid
        assert await reviews.approve(db, await reviews.submit(db, uid, data))
    first = await reviews.page(db, 0)
    assert first["total"] == 2 and first["average"] == 1.5 and first["rating"] == 2
    assert (await reviews.page(db, 1))["rating"] == 1
    assert not await reviews.page(db, 2)


async def test_photo_menu_uses_new_message(db):
    from aiogram.types import CallbackQuery

    from bot import ui as common_ui

    await common_ui.set_edit_pref(db, True)
    bot = Bot("100:test")
    bot.session = AsyncMock()
    user = {"id": 1, "is_bot": False, "first_name": "Test"}
    callback = CallbackQuery.model_validate(
        {
            "id": "cb",
            "chat_instance": "1",
            "from": user,
            "data": "menu",
            "message": {
                "message_id": 2,
                "date": 1700000000,
                "chat": {"id": 1, "type": "private"},
                "photo": [{"file_id": "p", "file_unique_id": "u", "width": 1, "height": 1}],
            },
        },
        context={"bot": bot},
    )
    await common_ui.reply_ui(callback, "Menu", db=db, edit=True)
    assert bot.session.await_args.args[1].__api_method__ == "sendMessage"


async def test_telegram_flow(db):
    await paid(db)
    bot = Bot("100:test")
    bot.session = AsyncMock()
    member = AsyncMock(return_value=False)
    services = SimpleNamespace(
        db=db,
        bot=bot,
        config=SimpleNamespace(admin_ids={3}),
        access=SimpleNamespace(is_in_chat=member),
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(ui.router)
    calls = bot.session.await_args_list

    async def feed(uid, data=None, **payload):
        user = {"id": uid, "first_name": "Tester", "is_bot": False, "username": "private_buyer"}
        msg = {
            "message_id": 1,
            "date": 1700000000,
            "chat": {"id": uid, "type": "private"},
            "from": user,
            **payload,
        }
        obj = (
            {"message": msg}
            if not data
            else {
                "callback_query": {
                    "id": "1",
                    "chat_instance": "1",
                    "from": user,
                    "message": msg,
                    "data": data,
                }
            }
        )
        await dispatcher.feed_update(
            bot, Update.model_validate({"update_id": 1, **obj}), services=services
        )
        return calls[-1].args[1]

    def find(msg, suffix):
        return next(
            b.callback_data
            for row in msg.reply_markup.inline_keyboard
            for b in row
            if b.callback_data.endswith(suffix)
        )

    assert find(SimpleNamespace(reply_markup=handlers.main_menu()), "list:0") == "rv:list:0"
    assert (await feed(2, "rv:rate:4")).show_alert
    assert (await feed(2, "rv:queue:0")).show_alert
    page = await feed(1, "rv:list:0")
    stars = await feed(1, find(page, "new:0"))
    preview = await feed(1, find(stars, "rate:5"))
    assert "Аноним" in preview.text and "private_buyer" not in preview.text
    stale = find(preview, ":send")
    preview = await feed(1, find(preview, ":username"))
    assert "@private_buyer" in preview.text
    assert (await feed(1, stale)).show_alert
    preview = await feed(1, find(preview, ":username"))
    await feed(1, find(preview, ":content"))
    preview = await feed(
        1,
        photo=[{"file_id": "photo1", "file_unique_id": "unique", "width": 1, "height": 1}],
        caption="Nice <3",
    )
    assert "Nice &lt;3" in preview.caption and preview.photo == "photo1"
    await feed(1, find(preview, ":send"))
    assert not await reviews.page(db, 0)
    queue = await feed(3, "rv:queue:0")
    approve = find(queue, "approve:1")
    assert (await feed(2, approve)).show_alert
    assert not await reviews.page(db, 0)
    await feed(3, approve)
    public = await feed(2, "rv:list:0")
    assert "Аноним" in public.caption and "private_buyer" not in public.caption
    assert "5.0/5" in public.caption and public.photo == "photo1"
    assert (await feed(2, "rv:confirm:1")).show_alert
    await feed(1, "rv:confirm:1")
    assert not await reviews.page(db, 0)

    # An external subscriber with no local account can use /reviews directly.
    member.return_value = True
    page = await feed(4, text="/reviews")
    stars = await feed(4, find(page, "new:0"))
    preview = await feed(4, find(stars, "rate:4"))
    assert "Участие в приватке" in preview.text and "Покупка" not in preview.text
    assert "show_purchase" not in str(preview.reply_markup) and "show_status" not in str(
        preview.reply_markup
    )
    assert "Tribute" not in preview.text
    preview = await feed(4, find(preview, ":tribute"))
    assert "Tribute (со слов автора)" in preview.text
    send = find(preview, ":send")
    member.return_value = False
    assert (await feed(4, send)).show_alert
    assert not await reviews.mine(db, 4)
    member.side_effect = TimeoutError
    assert "Telegram" in (await feed(4, send)).text
    assert not await reviews.mine(db, 4)
    member.side_effect = None
    member.return_value = True
    await feed(4, send)
    member.assert_awaited_with(4)
    queue = await feed(3, "rv:queue:0")
    assert "Участие в приватке" in queue.text
    await feed(3, find(queue, "approve:2"))
    member.return_value = False
    public = await feed(2, "rv:list:0")
    assert "на момент отзыва" in public.text and "Подписка неактивна" not in public.text
    assert "private_buyer" not in public.text
