from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal
from types import SimpleNamespace

import pytest

from bot import repo
from bot.db import Database
from bot.providers import CryptoBotProvider, LolzProvider
from bot.services.payments import PaymentService, WebhookRejected


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: object) -> None:
        self.messages.append((chat_id, text))


class FakeAccess:
    async def is_in_chat(self, user_id: int) -> bool:
        return True

    async def send_invite(self, user_id: int, **_: object) -> bool:
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        return True


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


async def test_cryptobot_signature() -> None:
    token = "123:ABC"
    provider = CryptoBotProvider(token)
    body = b'{"update_type":"invoice_paid"}'
    signature = hmac.new(
        hashlib.sha256(token.encode()).digest(), body, hashlib.sha256
    ).hexdigest()
    assert provider.verify_webhook(body, signature)
    assert not provider.verify_webhook(body, signature + "0")
    assert not provider.verify_webhook(body, None)


async def test_cryptobot_create_invoice() -> None:
    calls: list[tuple[str, dict, dict]] = []

    async def fake_post(url, data, headers):
        calls.append((url, data, headers))
        return {
            "ok": True,
            "result": {
                "invoice_id": 42,
                "bot_invoice_url": "https://t.me/CryptoBot?start=IV42",
            },
        }

    provider = CryptoBotProvider("123:ABC", http_post=fake_post)
    external_id, url = await provider.create_invoice(
        order_id=5, amount=Decimal("3.32"), description="test"
    )
    assert external_id == "42"
    assert url == "https://t.me/CryptoBot?start=IV42"
    _, body, headers = calls[0]
    assert body["amount"] == "3.32"
    assert body["asset"] == "USDT"
    assert body["payload"] == "5"
    assert headers["Crypto-Pay-API-Token"] == "123:ABC"


async def test_lolz_create_invoice_and_webhook_secret() -> None:
    calls: list[tuple[str, dict, dict]] = []

    async def fake_post(url, data, headers):
        calls.append((url, data, headers))
        return {"invoice": {"url": "https://lzt/pay/1", "invoice_id": 777}}

    provider = LolzProvider(
        "token", "12345", "merchant-secret", http_post=fake_post
    )
    external_id, url = await provider.create_invoice(
        order_id=5,
        amount=Decimal("299.00"),
        currency="RUB",
        description="test",
        success_url="https://bot/success",
        callback_url="https://bot/lolz/webhook",
    )
    assert external_id == "777"
    assert url == "https://lzt/pay/1"
    _, body, headers = calls[0]
    assert body["payment_id"] == "5"
    assert body["merchant_id"] == 12345
    assert body["currency"] == "rub"
    assert body["url_callback"] == "https://bot/lolz/webhook"
    assert headers["Authorization"] == "Bearer token"

    assert provider.verify_webhook(b"", "merchant-secret")
    assert not provider.verify_webhook(b"", "wrong")
    assert not provider.verify_webhook(b"", None)


async def test_cryptobot_webhook_grants_access(db: Database) -> None:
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
        provider="cryptobot",
    )
    await repo.set_order_external(
        db,
        order_id=order_id,
        provider="cryptobot",
        external_id="42",
        payment_url="https://t.me/CryptoBot?start=IV42",
        charge_amount="3.32",
        charge_currency="USDT",
    )

    config = SimpleNamespace(admin_ids=frozenset(), grace_seconds=0)
    service = PaymentService(
        config=config,
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        cryptobot=CryptoBotProvider("123:ABC"),
    )
    body = {
        "update_type": "invoice_paid",
        "payload": {
            "invoice_id": 42,
            "payload": str(order_id),
            "amount": "3.32",
            "asset": "USDT",
            "status": "paid",
        },
    }
    await service.handle_cryptobot_event(body)
    order = await repo.get_order_by_id(db, order_id)
    assert order is not None and order["status"] == "paid"
    first_until = await repo.access_until(db, 42)
    assert first_until > 0

    # A repeated webhook must not extend the same invoice twice.
    await service.handle_cryptobot_event(body)
    assert await repo.access_until(db, 42) == first_until


async def test_cryptobot_webhook_rejects_wrong_amount(db: Database) -> None:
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
        provider="cryptobot",
    )
    await repo.set_order_external(
        db,
        order_id=order_id,
        provider="cryptobot",
        external_id="42",
        payment_url="https://t.me/CryptoBot?start=IV42",
        charge_amount="3.32",
        charge_currency="USDT",
    )
    service = PaymentService(
        config=SimpleNamespace(admin_ids=frozenset(), grace_seconds=0),
        db=db,
        bot=FakeBot(),
        access=FakeAccess(),
        cryptobot=CryptoBotProvider("123:ABC"),
    )
    with pytest.raises(WebhookRejected):
        await service.handle_cryptobot_event(
            {
                "payload": {
                    "invoice_id": 42,
                    "payload": str(order_id),
                    "amount": "1.00",
                    "asset": "USDT",
                    "status": "paid",
                }
            }
        )
    assert await repo.access_until(db, 42) == 0


async def test_xrocket_signature_and_event_parsing() -> None:
    from bot.providers import XRocketProvider

    secret = "xrocket-webhook-secret-for-tests"
    provider = XRocketProvider("synthetic-jwt", secret)
    raw = b'{"type":"invoice","data":{}}'
    import time

    now = str(int(time.time() * 1000))
    good = hmac.new(secret.encode(), now.encode() + b"." + raw, hashlib.sha256).hexdigest()
    assert provider.verify_webhook(raw, f"v1\n{now}\n{good}")
    assert provider.verify_webhook(raw, f"v1\n{now}\n{good.upper()}")
    assert not provider.verify_webhook(raw, f"v1\n{now}\n{'0' * 64}")
    assert not provider.verify_webhook(raw, f"v2\n{now}\n{good}")
    old = str(int(time.time() * 1000) - 301_000)
    old_sig = hmac.new(secret.encode(), old.encode() + b"." + raw, hashlib.sha256).hexdigest()
    assert not provider.verify_webhook(raw, f"v1\n{old}\n{old_sig}")

    event = {
        "type": "invoice",
        "data": {
            "event": "invoice_status_changed",
            "invoice": {
                "id": "inv_1",
                "status": "paid",
                "clientInvoiceId": "105",
                "priceAmount": "1.98",
                "priceCurrency": "USDT",
            },
        },
    }
    parsed = XRocketProvider.parse_event(event)
    assert parsed is not None
    assert parsed.paid and parsed.invoice_id == "inv_1"
    assert parsed.order_id == "105"
    assert str(parsed.amount) == "1.98" and parsed.currency == "USDT"


async def test_xrocket_create_invoice_payload() -> None:
    from bot.providers import XRocketProvider

    calls: list[tuple[str, dict, dict]] = []

    async def fake_post(url, data, headers):
        calls.append((url, data, headers))
        return {
            "id": "inv_777",
            "links": {"telegramBotLink": "https://t.me/xRocket?start=inv_777"},
        }

    provider = XRocketProvider(
        "synthetic-jwt", "secret", http_post=fake_post
    )
    external_id, url = await provider.create_invoice(
        order_id=42,
        amount_usd=Decimal("1.98"),
        description="Access to the private channel",
        success_url="https://bot.example/success",
        cancel_url="https://bot.example/fail",
        callback_url="https://bot.example/xrocket/webhook",
        user_id=42,
        username="buyer",
    )
    assert external_id == "inv_777"
    assert url == "https://t.me/xRocket?start=inv_777"
    endpoint, body, headers = calls[0]
    assert endpoint == "https://pay.api.xrocket.exchange/api/v1/invoices"
    assert headers["Authorization"] == "Bearer synthetic-jwt"
    assert body["priceAmount"] == "1.98"
    assert body["priceCurrency"] == "USDT"
    assert body["clientInvoiceId"] == "42"
    assert body["callback"]["callbackUrl"] == "https://bot.example/xrocket/webhook"
    assert body["url"]["successUrl"] == "https://bot.example/success"
    assert body["customer"] == {"id": "42"}
